"""Contract-first adapter to Repository 1 without source duplication."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from .feature_contract import SynthAMLFeatureContract


def _utc(value: object) -> pd.Timestamp:
    if not isinstance(value, datetime) and not (
        isinstance(value, str)
        and re.fullmatch(
            r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d{1,9})?)?(?:Z|[+-](?:[01]\d|2[0-3]):?[0-5]\d)",
            value,
        )
    ):
        raise ValueError("expected a timestamp with explicit UTC offset")
    timestamp = pd.Timestamp(value)
    if pd.isna(timestamp) or timestamp.tzinfo is None:
        raise ValueError("expected a timestamp with explicit UTC offset")
    return timestamp.tz_convert("UTC")


def _utc_series(values: pd.Series) -> pd.Series:
    if isinstance(values.dtype, pd.DatetimeTZDtype):
        return values.dt.tz_convert("UTC")
    return pd.to_datetime(values.map(_utc, na_action="ignore"), utc=True)


class TemporalMLEProjectAdapter:
    """Validate and expose approved temporal feature snapshots to the platform."""

    def __init__(self, contract: SynthAMLFeatureContract) -> None:
        self.contract = contract

    def load_feature_snapshot(self, path: str | Path) -> pd.DataFrame:
        """Load a Repository-1 Parquet snapshot and validate the model boundary."""
        frame = pd.read_parquet(path)
        # The v3.1 fixture encodes UTC as a typed, timezone-naive Parquet timestamp.
        clock = self.contract.event_timestamp_column
        if (
            self.contract.feature_schema_version == "temporal_feature_schema_v3_1"
            and clock in frame
            and pd.api.types.is_datetime64_dtype(frame[clock])
        ):
            frame[clock] = frame[clock].dt.tz_localize("UTC")
        return self.validate_feature_snapshot(frame)

    def validate_feature_snapshot(self, frame: pd.DataFrame) -> pd.DataFrame:
        """Validate an already loaded snapshot without imposing an I/O engine."""
        frame = frame.copy()
        required = {
            self.contract.entity_join_key,
            self.contract.event_timestamp_column,
            "feature_schema_version",
            *self.contract.feature_columns,
        }
        missing = required - set(frame.columns)
        if missing:
            raise ValueError(f"feature snapshot is missing columns: {sorted(missing)}")
        grain = [
            self.contract.entity_join_key,
            self.contract.event_timestamp_column,
        ]
        if (
            frame.empty
            or not frame.columns.is_unique
            or frame[[*grain, "feature_schema_version"]].isna().any().any()
        ):
            raise ValueError(
                "feature snapshot requires rows, unique columns and non-null grain and version"
            )
        frame[self.contract.event_timestamp_column] = _utc_series(
            frame[self.contract.event_timestamp_column]
        )
        if frame[grain].duplicated().any():
            raise ValueError("feature snapshot grain is not unique")
        observed_versions = set(frame["feature_schema_version"].dropna().astype(str))
        if observed_versions != {self.contract.feature_schema_version}:
            raise ValueError(
                "feature snapshot schema version mismatch; "
                f"expected {self.contract.feature_schema_version!r}, "
                f"observed {sorted(observed_versions)!r}"
            )
        model_features = frame.loc[:, list(self.contract.feature_columns)]
        if model_features.isna().any().any():
            columns = model_features.columns[model_features.isna().any()].tolist()
            raise ValueError(f"model-facing feature columns contain nulls: {columns}")
        for column in self.contract.feature_columns:
            values = model_features[column]
            if self.contract.feature_dtypes[column] in ("BOOL", "BOOLEAN"):
                if not pd.api.types.is_bool_dtype(values):
                    raise ValueError(f"{column} must be boolean")
            elif (
                not pd.api.types.is_numeric_dtype(values)
                or pd.api.types.is_bool_dtype(values)
                or pd.api.types.is_complex_dtype(values)
                or not np.isfinite(values.to_numpy(dtype=float)).all()
            ):
                raise ValueError(f"{column} must contain only finite numeric features")
        return frame

    def training_table(
        self,
        *,
        snapshot: pd.DataFrame,
        target_column: str,
        label_available_timestamp_column: str | None = None,
        maturity_cutoff: object | None = None,
    ) -> pd.DataFrame:
        if target_column not in snapshot:
            raise ValueError(f"target column is missing: {target_column}")
        if label_available_timestamp_column is None:
            raise ValueError("label availability timestamp column is missing")
        table = self.validate_feature_snapshot(snapshot)
        if label_available_timestamp_column not in table:
            raise ValueError(
                f"label availability timestamp column is missing: {label_available_timestamp_column}"
            )
        if maturity_cutoff is None:
            raise ValueError("maturity_cutoff is required with label availability")
        timestamps = _utc_series(table[label_available_timestamp_column])
        cutoff = _utc(maturity_cutoff)
        if (timestamps < table[self.contract.event_timestamp_column]).any():
            raise ValueError("label availability precedes evaluation")
        table[label_available_timestamp_column] = timestamps
        table = table.loc[timestamps <= cutoff].copy()
        if table.empty:
            raise ValueError("no matured training rows remain")
        if table[target_column].isna().any() or table[target_column].nunique() < 2:
            raise ValueError("training target must be non-null and contain both classes")
        return table
