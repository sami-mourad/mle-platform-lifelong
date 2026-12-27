"""Disposable, single-writer MLflow sandbox. No external registry URI or model import."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import Any

import numpy as np
from sklearn.pipeline import Pipeline

from mle_platform.loop.evidence import Record, digest, require

from .budget import Limits, benchmark, check_output, plans
from .replay import CLASSES, Matrix, Result

NAME = "gas-research-only"


def fingerprint(path: Path) -> str:
    return digest(
        {
            str(f.relative_to(path)): hashlib.sha256(f.read_bytes()).hexdigest()
            for f in sorted(path.rglob("*"))
            if f.is_file()
        }
    )


@dataclass(frozen=True)
class Bundle:
    version: str
    path: Path
    sha256: str

    def load(self) -> Pipeline:
        import mlflow.sklearn

        require(fingerprint(self.path) == self.sha256, "model digest mismatch")
        model = mlflow.sklearn.load_model(str(self.path))
        require(
            model.n_features_in_ == 128 and np.array_equal(model.classes_, CLASSES),
            "gas task mismatch",
        )
        return model


def register(
    client: Any, run_id: str, folder: Path, role: str, model: Pipeline, probe: Matrix
) -> Bundle:
    import mlflow.sklearn
    from mlflow.models import infer_signature

    expected = model.predict_proba(probe)
    with TemporaryDirectory(dir=folder.parents[2]) as tmp:
        staging = Path(tmp) / role
        mlflow.sklearn.save_model(
            model,
            str(staging),
            serialization_format="skops",
            pyfunc_predict_fn="predict_proba",
            signature=infer_signature(probe, expected),
            pip_requirements=[
                f"{lib}=={version(lib)}" for lib in ("scikit-learn", "numpy", "skops")
            ],
        )
        sha = fingerprint(staging)
        client.log_artifacts(run_id, str(staging), artifact_path=role)
    path = folder / role
    registered = client.create_model_version(
        NAME, path.as_uri(), run_id, tags={"sha256": sha, "role": role, "task": "gas-drift/v1"}
    )
    bundle = Bundle(str(registered.version), path, sha)
    np.testing.assert_allclose(bundle.load().predict_proba(probe), expected, rtol=1e-12, atol=1e-12)
    return bundle


def drills(client: Any, previous: Bundle, candidate: Bundle, probe: Matrix) -> Record:
    """Two separate aliases. Recovery is bounded to one failed request and one retry."""

    def active(alias: str, expected: Bundle) -> Pipeline:
        actual = client.get_model_version_by_alias(NAME, alias)
        require(
            (str(actual.version), actual.source, actual.tags.get("sha256"))
            == (expected.version, expected.path.as_uri(), expected.sha256),
            "unexpected active version",
        )
        return expected.load()

    def activate(alias: str, proposed: Bundle) -> None:
        active(alias, previous)
        check_output(proposed.load().predict_proba(probe))
        client.set_registered_model_alias(NAME, alias, proposed.version)

    for alias in ("refusal", "recovery"):
        client.set_registered_model_alias(NAME, alias, previous.version)
    expected = active("refusal", previous).predict_proba(probe)
    try:
        activate("refusal", replace(candidate, sha256="0" * 64))
    except ValueError as exc:
        if str(exc) != "model digest mismatch":
            raise
        reason = str(exc)
    else:
        raise RuntimeError("bad digest was accepted")
    np.testing.assert_allclose(active("refusal", previous).predict_proba(probe), expected)
    before = dict(
        injected="incorrect expected digest",
        reason=reason,
        versions=[previous.version, previous.version],
        candidate_requests=0,
    )

    activate("recovery", candidate)
    try:
        response = active("recovery", candidate).predict_proba(probe)
        response[0, 0] = np.nan
        check_output(response)
        raise RuntimeError("bad response was accepted")
    except Exception as exc:
        started = perf_counter()
        # Recheck the approved parent before switching back and re-read the resulting alias.
        np.testing.assert_allclose(previous.load().predict_proba(probe), expected)
        client.set_registered_model_alias(NAME, "recovery", previous.version)
        restored = active("recovery", previous).predict_proba(probe)
        check_output(restored)
        np.testing.assert_allclose(restored, expected)
        if not isinstance(exc, ValueError) or str(exc) != "bad serving response":
            raise
        after = dict(
            injected="nonfinite response",
            reason=str(exc),
            candidate_requests=1,
            versions=[previous.version, candidate.version, previous.version],
            restored_parity=True,
            rollback_seconds=perf_counter() - started,
        )
    return dict(before_activation=before, after_activation=after)


def track(root: Path, data: Result, limits: Limits) -> Record:
    from mlflow import MlflowClient

    uri = "sqlite:///" + str(root / "tracking.db")
    client = MlflowClient(tracking_uri=uri, registry_uri=uri)
    folder = root / "artifacts"
    experiment = client.create_experiment(NAME, artifact_location=folder.as_uri())
    run_id = client.create_run(experiment).info.run_id
    try:
        client.create_registered_model(NAME)
        run_folder = folder / run_id / "artifacts"
        packages = {lib: version(lib) for lib in ("mlflow", "scikit-learn", "numpy", "skops")}
        for name, value in {**packages, "archive_sha256": data.report["archive_sha256"]}.items():
            client.log_param(run_id, name, value)
        for stage in data.report["stages"]:
            for arm, metrics in stage["next"].items():
                for key, metric in metrics.items():
                    client.log_metric(run_id, f"{arm}.{key}", metric, step=stage["batch"])
        old = register(client, run_id, run_folder, "unchanged", data.incumbent, data.test.x)
        new = register(client, run_id, run_folder, "refit", data.challenger, data.test.x)
        costs = benchmark(new.load, data, limits)
        start = perf_counter()
        ranked = plans(data.report["stages"][-1], costs, limits)
        result = dict(
            run_id=run_id,
            versions={b.version: b.sha256 for b in (old, new)},
            packages=packages,
            costs=costs,
            plans=ranked,
            policy_review_ms=(perf_counter() - start) * 1000,
        )
        if ranked[0]["action"] == "refit" and not ranked[0]["blocked"]:
            result["drills"] = drills(client, old, new, data.test.x[:1])
        else:
            result["drills"] = {"skipped": "candidate held"}
        client.log_dict(run_id, {**data.report, **result}, "evidence.json")
    except Exception:
        client.set_terminated(run_id, "FAILED")
        raise
    client.set_terminated(run_id)
    return result
