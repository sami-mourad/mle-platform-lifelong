"""A failed return can never count as a completed model release."""

from __future__ import annotations

import json
import os
import subprocess
from importlib import import_module
from io import BytesIO
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest

from mle_platform.loop.evidence import digest, encode


@pytest.fixture
def handoff(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "tools"))
    return import_module("file_return")


@pytest.mark.parametrize(
    "items",
    [
        [],
        [("model", "v")],
        [("receipt", "r")],
        [("model", "v"), ("receipt", "r"), ("receipt", "r2")],
        [("model", "v"), ("model", "w"), ("receipt", "r")],
    ],
)
def test_missing_or_ambiguous_result(handoff: ModuleType, items: list[tuple[str, str]]) -> None:
    store = Mock()
    store.inventory.return_value = items
    with pytest.raises(ValueError, match="missing or ambiguous"):
        handoff.inventory(store, "v")


def test_retry_before_and_after_commit(handoff: ModuleType) -> None:
    store = Mock()
    store.put.side_effect = ["r", ValueError("precondition failed")]
    store.inventory.return_value = [("model", "v"), ("receipt", "r")]
    store.read.return_value = b"expected"
    assert handoff.reconcile(store, "v", b"expected") == ("r", True)
    assert handoff.reconcile(store, "v", b"expected") == ("r", False)
    store.read.assert_called_with("receipt", "r")


def test_conflicting_retry_cannot_reuse_success(handoff: ModuleType) -> None:
    store = Mock()
    store.put.side_effect = ValueError("precondition failed")
    store.inventory.return_value = [("model", "v"), ("receipt", "r")]
    store.read.return_value = b"different"
    with pytest.raises(ValueError, match="conflicting receipt"):
        handoff.reconcile(store, "v", b"expected")
    with pytest.raises(ValueError, match="model version changed"):
        handoff.reconcile(store, "other", b"different")
    store.put.side_effect = None
    store.put.return_value = "r2"
    with pytest.raises(ValueError, match="unexpected receipt version"):
        handoff.reconcile(store, "v", b"different")


@pytest.mark.parametrize("failure", [ValueError("invalid payload"), TimeoutError("offline")])
def test_other_errors_stay_errors(handoff: ModuleType, failure: Exception) -> None:
    store = Mock()
    store.put.side_effect = failure
    with pytest.raises(type(failure), match=str(failure)):
        handoff.reconcile(store, "v", b"expected")
    store.inventory.assert_not_called()


def test_trusted_comparison_before_admission(handoff: ModuleType, tmp_path: Path) -> None:
    control = tmp_path / "ledger"
    model = {"target": "negative_rating"}
    training = dict(binding=dict(trial="id"), manifest="m1", model=digest(model))
    validation = dict(manifest="m2", model=digest(model))
    with handoff.ledger(control, new=True) as db:
        handoff.save(
            db,
            "plan",
            dict(
                snapshot="current",
                trial="id",
                train="m1",
                evaluate="m2",
                candidate=digest(model),
                training_receipt=digest(training),
                validation_receipt=digest(validation),
            ),
        )
        handoff.save(db, "train", dict(provider="a" * 64, manifest="m1"))
        handoff.save(db, "evaluate", dict(provider="b" * 64, manifest="m2"))
        handoff.save(db, "checkpoint", dict(cpu_usec=1))
        assignment = handoff.assigned(db)
    trusted = dict(
        assignment=digest(assignment),
        credits=1,
        training=training,
        validation=validation,
        format="file-return/v1",
    )
    raw = encode(model)
    proof = encode(trusted)
    for expected, candidate, received, snapshot, cause in [
        (trusted, raw, proof, "old", "stale snapshot"),
        (
            dict(trusted, validation=dict(validation, metric=1)),
            raw,
            proof,
            "current",
            "wrong File job",
        ),
        (dict(trusted, assignment="other"), raw, proof, "current", "changed assignment"),
        (trusted, b"{}", proof, "current", "incompatible model"),
        (trusted, raw, encode(dict(trusted, credits=True)), "current", "untrusted receipt"),
        (trusted, raw, encode(dict(trusted, credits=2)), "current", "untrusted receipt"),
        (trusted, raw, proof + b" ", "current", "untrusted receipt"),
    ]:
        with pytest.raises(ValueError, match=cause):
            handoff.accept(control, expected, candidate, received, snapshot)
        with pytest.raises(ValueError, match="missing controller record"):
            handoff.verify_claim(control, digest(trusted))
    handoff.accept(control, trusted, raw, proof, "current")
    handoff.check_recovery(control, trusted, raw, proof, "current")
    with pytest.raises(ValueError, match="unexpected accepted receipt"):
        handoff.verify_claim(control, "untrusted")
    with handoff.ledger(control) as db:
        db.execute(
            "UPDATE records SET payload=? WHERE name='train'",
            (encode(dict(provider="e" * 64, manifest="m1")),),
        )
    with pytest.raises(ValueError, match="changed assignment"):
        handoff.verify_claim(control, digest(trusted))


def test_incomplete_transaction_is_rolled_back(handoff: ModuleType, tmp_path: Path) -> None:
    control = tmp_path / "ledger"
    with handoff.ledger(control, new=True) as db:
        handoff.save(db, "plan", dict(train="m1", evaluate="m2"))
    with pytest.raises(RuntimeError, match="interrupted"), handoff.ledger(control) as db:
        handoff.save(db, "train", dict(provider="a" * 64, manifest="m1"))
        raise RuntimeError("interrupted")
    handoff.observe(control, "train", "m1", "created", "b" * 64)
    with pytest.raises(ValueError, match="provider reused"):
        handoff.observe(control, "evaluate", "m2", "created", "b" * 64)
    with pytest.raises(FileExistsError), handoff.ledger(control, new=True):
        pytest.fail("must not overwrite a prior ledger")


def test_immutable_image_required(handoff: ModuleType, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="immutable image"):
        handoff.run(tmp_path, tmp_path, "mutable-image:latest")


CGROUP = "usage_usec 54321\nuser_usec 52345\n15243264\n134217728\n32\n50000 100000"


@pytest.mark.parametrize(
    "counters",
    [
        "unsupported",
        CGROUP.replace("50000 100000", "100000 100000"),
        CGROUP.replace("15243264", "234217728"),
        CGROUP.replace("134217728", "268435456"),
        CGROUP.replace("\n32\n", "\n64\n"),
        CGROUP.replace("usage_usec 54321", "usage_usec 0"),
    ],
)
def test_invalid_limits_or_counters(handoff: ModuleType, counters: str) -> None:
    with pytest.raises(ValueError, match=r"missing cgroup|unexpected worker"):
        handoff.checkpoint_usage(counters)


def test_assignment_precedes_checkpoint(
    handoff: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docker = Mock(return_value=CGROUP)
    monkeypatch.setattr(handoff, "docker", docker)
    tmp_path = tmp_path / "controller"
    with handoff.ledger(tmp_path, new=True) as db:
        handoff.save(db, "plan", dict(train="plan"))
    provider = "a" * 64
    handoff.observe(tmp_path, "train", "plan", "created", provider)
    with pytest.raises(ValueError, match="changed provider"):
        handoff.observe(tmp_path, "train", "plan", "checkpoint", "b" * 64)
    with pytest.raises(ValueError, match="changed provider"):
        handoff.observe(tmp_path, "train", "different", "checkpoint", provider)
    docker.assert_not_called()
    handoff.observe(tmp_path, "train", "plan", "checkpoint", provider)
    assert docker.call_args.args[:2] == ("exec", provider)
    with handoff.ledger(tmp_path) as db:
        usage = handoff.record(db, "checkpoint")
    assert usage["cpu_usec"] == 54321 and usage["peak_memory_bytes"] == 15243264


def test_partial_body_must_follow_a_continue_response(
    handoff: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = b"local-receipt" * 5
    envelope = b"x" * handoff.PREFIX_BYTES + payload
    bucket = "lifelong-" + "a" * 20
    port = 43212
    request = SimpleNamespace(
        method="PUT",
        url=f"http://127.0.0.1:{port}/{bucket}/ratings/receipt",
        headers={
            "If-None-Match": b"*",
            "Content-Length": str(len(envelope)),
            "Expect": b"100-continue",
        },
    )
    http = Mock()
    monkeypatch.setattr(handoff, "HTTPConnection", http)
    sock = http.return_value.sock

    def send(raw: bytes, response: bytes) -> None:
        request.body = BytesIO(raw)
        sock.makefile.return_value = BytesIO(response)
        handoff.partial_put(request, port=port, bucket=bucket, payload=payload)

    proceed = b"HTTP/1.1 100 Continue\r\n\r\n"
    with pytest.raises(ValueError, match="envelope"):
        send(envelope[:-1], proceed)
    with pytest.raises(ValueError, match="envelope"):
        send(envelope[:-1] + b"?", proceed)
    for header in ("Transfer-Encoding", "Host", "If-None-Match", "Content-Length", "Expect"):
        with monkeypatch.context() as patch, pytest.raises(ValueError, match="receipt upload"):
            patch.setitem(request.headers, header, b"unexpected")
            send(envelope, proceed)
    http.assert_not_called()
    for response in (b"", b"HTTP/1.1 403 Forbidden\r\n\r\n", b"HTTP/1.1 100 Continue\r\n"):
        with pytest.raises(ValueError, match="did not invite"):
            send(envelope, response)
    sock.sendall.assert_not_called()
    sock.sendall.side_effect = TimeoutError
    with pytest.raises(TimeoutError):
        send(envelope, proceed)
    sock.shutdown.assert_not_called()
    sock.reset_mock(side_effect=True)
    with pytest.raises(SystemExit) as stop:
        send(envelope, proceed)
    assert stop.value.code == handoff.INTERRUPTED_BODY
    sock.sendall.assert_called_once_with(envelope[: len(envelope) // 2])
    sock.shutdown.assert_called_once_with(handoff.socket.SHUT_WR)


@pytest.mark.skipif(
    os.getenv("FILE_RETURN_REHEARSAL") != "1",
    reason="requires pinned local File image, File report, SNAP, Docker and boto3",
)
def test_local_file_return(handoff: ModuleType, tmp_path: Path) -> None:
    control = tmp_path / "controller"
    report = json.loads(
        subprocess.check_output(
            [
                os.environ["STAGED_EDGE_PYTHON"],
                "-B",
                str(handoff.__file__),
                os.environ["STAGED_EDGE_SOURCE"],
                os.environ["STAGED_EDGE_REFERENCE"],
                "--image",
                os.environ["FILE_IMAGE_ID"],
                "--allow-local-stage",
                "--control",
                str(control),
            ],
            timeout=180,
        )
    )
    assert report["activated"] is report["cloud"] is False
    assert report["rows"] == 19413 and report["resumed_from"] == 9706
    assert report["evaluation"]["resolved"] == 4705
    assert report["evaluation"]["pending"] == 3
    assert report["trainer"] != report["evaluator"]
    usage = report["checkpoint_usage"]
    assert 0 < usage["peak_memory_bytes"] <= usage["memory_limit_bytes"] == 134217728
    assert 0 < usage["cpu_quota_usec"] * 2 == usage["cpu_period_usec"]
    assert usage["cpu_usec"] > 0 and usage["pids_limit"] == 32
    resources = report["resources"]
    phases = resources["phases"]
    assert phases["checkpoint"] == usage
    assert set(phases) == {"resume", "checkpoint", "evaluate"}
    assert len({v["cgroup"] for v in phases.values()}) == 3
    assert resources["cpu_usec"] == sum(v["cpu_usec"] for v in phases.values())
    assert resources["peak_memory_bytes"] == max(v["peak_memory_bytes"] for v in phases.values())
    assert report["meter"] == digest(handoff.file_image.METER)
    result = report["result"]
    assert result["upload_denied"] == "403 AccessDenied"
    assert result["incomplete_collection"] == "refused"
    interrupted = result["interrupted_put"]
    assert interrupted["interim_status"] == 100
    assert interrupted["child_exit"] == handoff.INTERRUPTED_BODY
    assert interrupted["receipt_versions"] == 0 and interrupted["collection"] == "refused"
    assert interrupted["sent_bytes"] == interrupted["declared_bytes"] // 2 > handoff.PREFIX_BYTES
    assert result["injected_child_exit"] == handoff.COMMITTED_WITHOUT_ACK
    assert result["conditional_retry"] == "precondition failed"
    assert result["model_versions"] == result["receipt_versions"] == result["collected"] == 1
    assert "conflicting retry" in result["refused"] and "duplicate" in result["refused"]
    assert report["persistent_control"]
    assert result["collector_exit"] == handoff.COLLECTED_WITHOUT_ACK
    assert result["verified_after_restart"] and "wrong job after restart" in result["refused"]
    stored = json.loads(
        subprocess.check_output(
            [
                os.environ["STAGED_EDGE_PYTHON"],
                "-B",
                str(handoff.__file__),
                "--control",
                str(control),
                "--verify",
                result["receipt"],
            ],
            timeout=15,
        )
    )
    assert stored == dict(
        receipt=result["receipt"],
        candidate=report["candidate"],
        assignment=report["assignment"],
        status="candidate",
    )

    # A plausible measurement edit still invalidates the independently retained digest.
    with handoff.ledger(control) as db:
        resume = handoff.record(db, "resume")
        db.execute(
            "UPDATE records SET payload=? WHERE name='resume'",
            (encode(dict(resume, cpu_usec=resume["cpu_usec"] + 1)),),
        )
    with pytest.raises(ValueError, match="changed assignment"):
        handoff.verify_claim(control, result["receipt"])


def test_one_cgroup_per_disjoint_worker_start(handoff: ModuleType) -> None:
    usage = handoff.checkpoint_usage(CGROUP)
    phases = {k: dict(usage, cgroup=digest(k)) for k in ("checkpoint", "resume", "evaluate")}
    summary = handoff.resource_summary(phases)
    assert summary["peak_memory_bytes"] == usage["peak_memory_bytes"]
    assert summary["cpu_usec"] == 3 * usage["cpu_usec"]
    with pytest.raises(ValueError, match="incomplete accounting"):
        handoff.resource_summary(dict(checkpoint=phases["checkpoint"]))
    with pytest.raises(ValueError, match="reused cgroup"):
        handoff.resource_summary(dict(phases, resume=phases["checkpoint"]))
    for bad in (
        dict(cpu_usec=True),
        dict(cpu_quota_usec=100000),
        dict(peak_memory_bytes=134217729),
    ):
        with pytest.raises(ValueError, match="unexpected worker resources"):
            handoff.resource_summary(dict(phases, evaluate=dict(phases["evaluate"], **bad)))


def test_readback_requires_bound_counter_records(handoff: ModuleType, tmp_path: Path) -> None:
    control = tmp_path / "db"
    plan = dict(
        accounting=handoff.ACCOUNTING,
        meter=digest(handoff.file_image.METER),
        train="train",
        evaluate="eval",
        cpu=0.5,
        memory_mib=128,
        pids=32,
        network="none",
    )
    usage = handoff.checkpoint_usage(CGROUP)
    with handoff.ledger(control, new=True) as db:
        handoff.save(db, "plan", plan)
        handoff.save(db, "train", dict(provider="a" * 64, manifest="train"))
        handoff.save(db, "evaluate", dict(provider="b" * 64, manifest="eval"))
        handoff.save(db, "checkpoint", dict(usage, cgroup=digest(1)))
        handoff.save(db, "resume", dict(usage, cgroup=digest(2)))
        with pytest.raises(ValueError, match="missing controller record"):
            handoff.assigned(db)
        handoff.save(db, "validation", dict(usage, cgroup=digest(3)))
        assert handoff.assigned(db)["resources"]["cpu_usec"] == 3 * usage["cpu_usec"]
        for change in [
            dict(cpu=1),
            dict(network="host"),
            dict(meter=digest("replacement")),
            dict(accounting="wrong"),
        ]:
            db.execute(
                "UPDATE records SET payload=? WHERE name='plan'", (encode(dict(plan, **change)),)
            )
            with pytest.raises(ValueError, match="unexpected resource plan"):
                handoff.assigned(db)
