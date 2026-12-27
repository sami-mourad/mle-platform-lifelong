"""Stage one signed-rating candidate in an isolated registry, with no publication capability."""

from __future__ import annotations

import sys
from pathlib import Path

from mle_platform.loop.evidence import Record, require, validate
from mle_platform.orchestration.cycles import read, write


def train(source: Path, folder: Path) -> Record:
    import mlflow
    from temporal_reference.edges import load_edges
    from temporal_reference.training import training_revision

    from .features import Parity
    from .registry import alias, client, register

    requested = read(folder / "requested.json")
    data = load_edges(source, train_cutoff=requested["epoch"])
    validate(data)
    revision = training_revision(data, "bitcoin-alpha", "negative_rating")
    require(revision == requested, "training projection changed")
    rows = data["train"]
    _, x = Parity.publish(folder / "feast", rows, data["feature_names"])
    registry = client(folder)
    experiment = mlflow.create_experiment("refit", artifact_location=(folder / "models").as_uri())
    mlflow.set_experiment(experiment_id=experiment)
    bundle = register("challenger", x, [r["label"] for r in rows], revision["training"])
    require(alias(registry) is None, "refit moved an alias")
    return dict(revision=revision, bundle=bundle, alias=None, release="manual review required")


if __name__ == "__main__":
    root = Path(sys.argv[2])
    write(root / "candidate.json", train(Path(sys.argv[1]), root))
