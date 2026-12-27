"""Seed a local Feast registry from the Temporal fixture and re-read every vector."""

from __future__ import annotations

import json
import os
import sys
from datetime import timedelta
from importlib.metadata import version
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.path[:0] = [os.environ["STACK_SRC"], os.environ["STACK_TEMPORAL"]]

from mle_platform.feature_store.feast import FeastFeatureStoreAdapter
from mle_platform.feature_store.interface import HistoricalFeatureRequest, OnlineFeatureRequest
from mle_platform.loop.evidence import Record, digest, encode, require, validate

SERVICE = "local_alert_signals"
COLUMNS = ["signal_rate", "event_count"]


def frame_for(data: Record) -> Any:
    import pandas as pd

    validate(data)
    require(data["feature_names"] == COLUMNS, "unapproved feature order")
    rows = data["train"] + data["evaluation"]
    frame = pd.DataFrame([row["vector"] for row in rows], columns=COLUMNS, dtype="float64")
    frame["row_id"] = frame.index.astype("int64")
    frame["ts"] = pd.to_datetime([row["prediction_time"] for row in rows], utc=True).astype(
        "datetime64[ns, UTC]"
    )
    return frame


def materialize(root: Path, frame: Any) -> None:
    from feast import Entity, FeatureService, FeatureView, Field, FileSource, ValueType
    from feast.types import Float64

    root.mkdir()
    (root / "feature_store.yaml").write_text(
        "project: local_alerts\nregistry: registry.db\nprovider: local\n"
        "offline_store:\n  type: file\nonline_store:\n  type: sqlite\n"
        "  path: online.db\nentity_key_serialization_version: 3\n"
    )
    table = root / "fixture.parquet"
    frame.to_parquet(table, index=False)
    entity = Entity(name="observation", join_keys=["row_id"], value_type=ValueType.INT64)
    source = FileSource(path=str(table), timestamp_field="ts")
    view = FeatureView(
        name="signals",
        entities=[entity],
        schema=[Field(name=c, dtype=Float64) for c in COLUMNS],
        source=source,
        online=True,
        ttl=timedelta(days=7),
    )
    service = FeatureService(name=SERVICE, features=[view])
    store = FeastFeatureStoreAdapter(str(root))
    store.apply([entity, source, view, service])
    store.materialize(
        start=frame["ts"].min().to_pydatetime() - timedelta(seconds=1),
        end=frame["ts"].max().to_pydatetime() + timedelta(seconds=1),
    )


def compare(root: Path, frame: Any) -> Record:
    import pandas as pd

    store = FeastFeatureStoreAdapter(str(root))
    times = frame[["row_id", "ts"]].rename(columns={"ts": "event_timestamp"})
    previous = store.historical_features(
        HistoricalFeatureRequest(times, SERVICE, False)
    ).to_pandas()
    online = pd.DataFrame(
        store.online_features(
            OnlineFeatureRequest(tuple({"row_id": i} for i in range(len(frame))), SERVICE, False)
        )
    )

    def values(table: Any) -> list[list[float]]:
        ordered = table.set_index("row_id", verify_integrity=True).sort_index()
        require(ordered.index.tolist() == list(range(len(frame))), "unexpected entity set")
        result: list[list[float]] = ordered[COLUMNS].values.tolist()
        return result

    expected = values(frame)
    require(values(previous) == expected == values(online), "offline/online disagreement")
    return dict(
        rows=len(frame),
        columns=COLUMNS,
        comparisons=len(frame) * len(COLUMNS),
        feast=version("feast"),
        vectors=digest(expected),
        parity=True,
    )


if __name__ == "__main__":
    root = Path.cwd() / "feast"
    fixture = json.loads(Path("approved.json").read_bytes())
    frame = frame_for(fixture)
    require(sys.argv[1:] in (["seed"], ["verify"]), "unknown operation")
    if sys.argv[1] == "seed":
        materialize(root, frame)
    Path("parity.json" if sys.argv[1] == "seed" else "rechecked.json").write_bytes(
        encode(compare(root, frame))
    )
