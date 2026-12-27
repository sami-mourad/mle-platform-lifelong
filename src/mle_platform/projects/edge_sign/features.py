"""One immutable entity per ordered pair at disclosure. No rating in Feast."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mle_platform.loop.evidence import Record, instant, require

SERVICE = "edge_sign_v1"


def aligned(frame: pd.DataFrame, rows: list[Record], names: list[str]) -> pd.DataFrame:
    ids = [r["case_id"] for r in rows]
    indexed = frame.set_index("case_id", verify_integrity=True)
    require(len(ids) == len(set(ids)) and set(indexed.index) == set(ids), "Feast case mismatch")
    ordered = indexed.loc[ids]
    ticks = [int(instant(r["prediction_time"]).timestamp()) for r in rows]
    require(ordered["feature_epoch"].tolist() == ticks, "Feast clock mismatch")
    result = ordered[names]
    values = result.to_numpy(dtype=float)
    require(
        np.isfinite(values).all() and np.array_equal(values, [r["vector"] for r in rows]),
        "Feast feature mismatch",
    )
    return result


class Parity:
    def __init__(self, directory: Path, names: list[str]) -> None:
        from temporal_mle import FeastPointInTimeMaterializer

        self.directory = directory
        self.names = names
        self.lifecycle = FeastPointInTimeMaterializer(str(directory))

    @classmethod
    def publish(
        cls, directory: Path, rows: list[Record], names: list[str]
    ) -> tuple[Parity, pd.DataFrame]:
        from feast import Entity, FeatureService, FeatureView, Field, FileSource, ValueType
        from feast.types import Float64, Int64

        directory.mkdir()
        (directory / "feature_store.yaml").write_text(
            "project: edge_sign\nregistry: registry.db\nprovider: local\n"
            "offline_store:\n  type: file\nonline_store:\n  type: sqlite\n"
            "  path: online.db\nentity_key_serialization_version: 3\n"
        )
        data = pd.DataFrame([r["vector"] for r in rows], columns=names)
        data["case_id"] = [r["case_id"] for r in rows]
        data["feature_epoch"] = [int(instant(r["prediction_time"]).timestamp()) for r in rows]
        data["ts"] = pd.to_datetime(data["feature_epoch"], unit="s", utc=True).astype(
            "datetime64[ns, UTC]"
        )
        path = directory / "features.parquet"
        data.to_parquet(path, index=False)
        port = cls(directory, names)
        entity = Entity(name="directed_pair", join_keys=["case_id"], value_type=ValueType.STRING)
        source = FileSource(path=str(path), timestamp_field="ts")
        view = FeatureView(
            name="known_signs",
            entities=[entity],
            ttl=timedelta(days=1),
            schema=[Field(name=n, dtype=Float64) for n in names]
            + [Field(name="feature_epoch", dtype=Int64)],
            source=source,
            online=True,
        )
        port.lifecycle.apply([entity, source, view, FeatureService(name=SERVICE, features=[view])])
        query = data[["case_id", "ts"]].rename(columns={"ts": "event_timestamp"})
        table = port.lifecycle.build_training_set(
            entity_dataframe=query, feature_service_name=SERVICE, full_feature_names=False
        )
        frame = aligned(table.to_pandas(), rows, names)
        port.lifecycle.materialize(
            start=data.ts.min().to_pydatetime() - timedelta(seconds=1),
            end=data.ts.max().to_pydatetime() + timedelta(seconds=1),
        )
        return port, frame

    def online(self, rows: list[Record]) -> pd.DataFrame:
        batches: list[Any] = []
        for offset in range(0, len(rows), 256):
            result = self.lifecycle.online_features(
                feature_service_name=SERVICE,
                full_feature_names=False,
                include_event_timestamps=True,
                entity_rows=[{"case_id": r["case_id"]} for r in rows[offset : offset + 256]],
            )
            for name in self.names:
                require(
                    result[name + "__ts"] == result["feature_epoch"], "Feast event time mismatch"
                )
            batches.append(pd.DataFrame(result))
        return aligned(pd.concat(batches, ignore_index=True), rows, self.names)
