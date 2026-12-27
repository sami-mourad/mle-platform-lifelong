"""Local numeric MLflow versions and immutable BentoML imports."""

from __future__ import annotations

from importlib.metadata import version
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mle_platform.loop.evidence import Record, require
from mle_platform.loop.files import tree as tree

NAME = "edge_sign_replay"
ALIAS = "champion"


def client(directory: Path) -> Any:
    import mlflow

    uri = f"sqlite:///{directory}/registry.db"
    mlflow.set_tracking_uri(uri)
    mlflow.set_registry_uri(uri)
    return mlflow.MlflowClient(tracking_uri=uri, registry_uri=uri)


def alias(registry: Any) -> str | None:
    value = registry.get_registered_model(NAME).aliases.get(ALIAS)
    return None if value is None else str(value)


def register(role: str, x: pd.DataFrame, y: list[int], training: str) -> Record:
    import bentoml.mlflow
    import mlflow
    import mlflow.sklearn
    from sklearn.dummy import DummyClassifier
    from sklearn.ensemble import HistGradientBoostingClassifier

    require(role in ("baseline", "challenger") and set(y) == {0, 1}, "invalid training")
    model = (
        DummyClassifier(strategy="prior")
        if role == "baseline"
        else HistGradientBoostingClassifier(
            max_iter=60,
            max_leaf_nodes=12,
            l2_regularization=1,
            early_stopping=False,
            random_state=7,
        )
    )
    model.fit(x, y)
    require(list(model.classes_) == [0, 1], "unexpected class order")
    with mlflow.start_run(run_name=role) as run:
        mlflow.log_params(dict(rows=len(y), training=training, role=role))
        signature = mlflow.models.infer_signature(x, model.predict_proba(x))
        logged = mlflow.sklearn.log_model(
            sk_model=model,
            serialization_format="skops",
            # This is a just-fitted local object. Never infer a trust list from an archive.
            skops_trusted_types=(
                ["sklearn.ensemble._hist_gradient_boosting.predictor.TreePredictor"]
                if role == "challenger"
                else []
            ),
            name="predictor",
            signature=signature,
            registered_model_name=NAME,
            pyfunc_predict_fn="predict_proba",
            pip_requirements=[
                f"{lib}=={version(lib)}"
                for lib in ("scikit-learn", "numpy", "pandas", "cloudpickle", "skops")
            ],
        )
    v = str(logged.registered_model_version)
    require(v.isdigit(), "missing MLflow version")
    uri = f"models:/{NAME}/{v}"
    artifact = Path(mlflow.artifacts.download_artifacts(artifact_uri=uri))
    imported = bentoml.mlflow.import_model(NAME, uri, labels={"role": role, "version": v})
    store = Path(imported.path)
    files = list(store.rglob("MLmodel"))
    require(
        len(files) == 1 and tree(artifact) == tree(files[0].parent), "MLflow/BentoML bytes differ"
    )
    bundle = dict(
        role=role,
        version=v,
        uri=uri,
        run_id=run.info.run_id,
        training=training,
        contract=dict(
            target="negative_rating",
            horizon="at_disclosure",
            schema="edge_sign_v1",
            features=list(x.columns),
            loss="brier",
            class_order=[0, 1],
        ),
        tag=str(imported.tag),
        artifact=tree(artifact),
        store=tree(store),
    )
    loaded = load(bundle)
    probe = x.head(16)
    require(
        np.allclose(scores(loaded, probe), model.predict_proba(probe)[:, 1], rtol=0, atol=1e-12),
        "import score mismatch",
    )
    return bundle


def load(bundle: Record) -> Any:
    import bentoml.mlflow

    require(
        bundle["uri"] == f"models:/{NAME}/{bundle['version']}" and str(bundle["version"]).isdigit(),
        "unpinned model",
    )
    handle = bentoml.models.get(bundle["tag"])
    require(
        str(handle.tag) == bundle["tag"] and tree(Path(handle.path)) == bundle["store"],
        "BentoML digest mismatch",
    )
    payload = Path(handle.path) / "mlflow_model"
    require(
        (payload / "model.skops").is_file() and tree(payload) == bundle["artifact"],
        "unverified model payload",
    )
    return bentoml.mlflow.load_model(handle)


def scores(model: Any, x: pd.DataFrame) -> list[float]:
    from temporal_mle.platform_integration import BentoModelReleaseAdapter

    return list(map(float, BentoModelReleaseAdapter.predict_probability(model, x)))
