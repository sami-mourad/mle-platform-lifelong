"""Fast bootstrap guard tests. Core CI needs no services or optional SDKs."""

from __future__ import annotations

from contextlib import closing
from importlib import import_module
from io import BytesIO
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from mle_platform.loop.storage import LocalStore
from mle_platform.loop.versioned_s3 import session_policy

ROOT = Path(__file__).resolve().parents[2]
TEMPORAL = ROOT.parent / "temporal-mle-data-contract/src"


@pytest.fixture(autouse=True)
def tools(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(ROOT / "tools"))


def test_offline_does_not_fetch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bootstrap = import_module("local_stack")
    monkeypatch.setattr(bootstrap, "OFFLINE", True)
    monkeypatch.setattr(bootstrap, "CACHE", tmp_path)
    for operation in (bootstrap.terraform, bootstrap.minio):
        with pytest.raises(RuntimeError, match="Offline"):
            operation()
    with pytest.raises(RuntimeError, match="Offline"):
        bootstrap.environment("features")


def test_cached_terraform_and_minio_must_match(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bootstrap = import_module("local_stack")
    monkeypatch.setattr(bootstrap, "CACHE", tmp_path)
    (tmp_path / "terraform").write_bytes(b"untrusted")
    fake = tmp_path / "minio-9e49d5e7a648/bin"
    fake.mkdir(parents=True)
    (fake / "minio").write_bytes(b"untrusted")
    with pytest.raises(RuntimeError, match="Terraform cache"):
        bootstrap.terraform()
    with pytest.raises(RuntimeError, match="MinIO build"):
        bootstrap.minio()


def test_terraform_scope() -> None:
    runtime = import_module("local_stack_runtime")
    item = dict(address="terraform_data.evidence", change=dict(actions=["create"]))
    runtime.check_plan(dict(resource_changes=[item]), "create")
    for changes in (
        [],
        [item, item],
        [dict(item, address="aws_s3_bucket.other")],
        [dict(item, change=dict(actions=["delete", "create"]))],
    ):
        with pytest.raises(ValueError, match="plan"):
            runtime.check_plan(dict(resource_changes=changes), "create")
    with pytest.raises(ValueError, match="plan"):
        runtime.check_plan(dict(resource_changes=[item]), "delete")


def test_minio_read_contract_is_exact_and_separate() -> None:
    m = import_module("local_stack_controls")
    bucket = "lifelong-" + "a" * 20
    policy = m.minio_policy(bucket, "day/fixture", "abc4321")
    allowed = [i for i in policy["Statement"] if i["Effect"] == "Allow"]
    assert allowed == [
        dict(
            Effect="Allow",
            Action=["s3:GetObject"],
            Resource=[f"arn:aws:s3:::{bucket}/day/fixture"],
            Condition={"StringEquals": {"s3:versionid": "abc4321"}},
        )
    ]
    assert session_policy(bucket, "day/fixture", "abc4321")["Statement"][0]["Action"] == [
        "s3:GetObjectVersion"
    ]
    for name, value in (("day/*", "abc4321"), ("day/fixture", "*"), ("other/x", "abc4321")):
        with pytest.raises(ValueError):
            m.minio_policy(bucket, name, value)


class ResponseError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        self.response = dict(
            ResponseMetadata=dict(HTTPStatusCode=status), Error=dict(Code=code, Message=message)
        )


def test_controls_distinguish_policy_retention_and_infrastructure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    m = import_module("local_stack_controls")
    monkeypatch.setattr(
        m, "import_module", lambda _name: SimpleNamespace(ClientError=ResponseError)
    )

    def reject(status: int = 403, code: str = "AccessDenied", message: str = "") -> None:
        raise ResponseError(status, code, message)

    assert m.refusal(reject) == "403 AccessDenied"
    assert (
        m.refusal(
            reject,
            status=400,
            code="InvalidRequest",
            message="Object is WORM protected",
            retention=True,
        )
        == "400 InvalidRequest"
    )
    for status, code, retention in (
        (404, "NoSuchVersion", False),
        (503, "Unavailable", False),
        (403, "AccessDenied", True),
        (400, "InvalidRequest", True),
    ):
        with pytest.raises(ValueError, match="refusal"):
            m.refusal(reject, status=status, code=code, retention=retention)
    body = BytesIO(b"unauthorized data")
    with pytest.raises(ValueError, match="allowed"):
        m.refusal(lambda: dict(Body=body))
    assert body.closed


@pytest.fixture
def extension(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    if not (TEMPORAL / "temporal_reference/domains.py").is_file():
        pytest.skip("companion checkout required only for the ranking example")
    monkeypatch.syspath_prepend(str(TEMPORAL))
    return import_module("local_stack_extension")


def test_swap_ranker_without_exposing_future(extension: ModuleType, tmp_path: Path) -> None:
    def first(history: dict) -> list[int]:
        assert history["events"] == [[60, 1, "clicks"], [90, 2, "clicks"]]
        assert set(history) == {"session", "cutoff", "schema", "events"}
        return [1]

    with closing(LocalStore(tmp_path / "order.db", domain="session")) as store:
        alt = extension.compare(store, first, "first-v1")
    default = extension.standalone()
    assert alt["scores"]["carts"]["recall"] == 0
    assert default["scores"]["carts"]["recall"] == 1
    assert default["scores"]["orders"]["cold"] == 1
    assert default["digest"] != alt["digest"] and alt["exposure"] == 0


def test_incompatible_result_is_not_recorded(extension: ModuleType, tmp_path: Path) -> None:
    with closing(LocalStore(tmp_path / "order.db", domain="session")) as store:
        with pytest.raises(ValueError, match="incompatible"):
            extension.compare(store, lambda _: [8], "invalid-v1")
        assert not store.inventory()


def test_read_disconnect_never_counts_as_an_iam_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    m = import_module("local_stack_controls")
    monkeypatch.setattr(
        m,
        "import_module",
        lambda _name: SimpleNamespace(
            ClientError=ResponseError, ConnectionClosedError=ConnectionResetError
        ),
    )
    responses = [ConnectionResetError(), ResponseError(403, "AccessDenied", "")]

    def fetch() -> None:
        raise responses.pop(0)

    worker = SimpleNamespace(get_object=fetch)
    assert m.read_refusal(worker) == "403 AccessDenied"
    responses.extend([ConnectionResetError(), ConnectionResetError()])
    with pytest.raises(ConnectionResetError):
        m.read_refusal(worker)
    responses.extend([ConnectionResetError(), ResponseError(403, "AccessDenied", "")])
    with pytest.raises(ConnectionResetError):
        m.refusal(fetch)
    assert len(responses) == 1


def test_startup_waits_only_for_transient_initialization(monkeypatch: pytest.MonkeyPatch) -> None:
    m = import_module("local_stack_runtime")
    errors = SimpleNamespace(
        ClientError=ResponseError,
        ConnectionClosedError=ConnectionResetError,
        EndpointConnectionError=ConnectionRefusedError,
    )
    monkeypatch.setattr(m, "import_module", lambda _: errors)
    monkeypatch.setattr(m, "time", SimpleNamespace(sleep=lambda _: None))
    queue = [
        ResponseError(503, "XMinioServerNotInitialized", ""),
        ResponseError(503, "XMinioIAMNotInitialized", ""),
        None,
        ResponseError(403, "AccessDenied", ""),
    ]

    def probe() -> None:
        reply = queue.pop(0)
        if reply:
            raise reply

    proc = SimpleNamespace(poll=lambda: None)
    s3 = SimpleNamespace(list_buckets=probe)
    m.wait_store(proc, s3)
    with pytest.raises(ResponseError):
        m.wait_store(proc, s3)
    assert not queue
