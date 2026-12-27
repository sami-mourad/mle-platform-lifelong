"""Join the independent outcome stream to actual scores at each reporting cutoff."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

from mle_platform.loop.evidence import Record, require


def population(
    rows: list[Record], predictions: list[float], names: list[str], at: int, threshold: float
) -> pd.DataFrame:
    from temporal_mle.platform_integration import DelayedSupervisionMonitoringBuilder as Monitor

    frame = pd.DataFrame([r["vector"] for r in rows], columns=names)
    frame["sample_id"] = [r["case_id"] for r in rows]
    frame["evaluation_timestamp"] = [r["prediction_time"] for r in rows]
    # Map to the legacy adapter only at this boundary.
    frame["fraud_probability"] = predictions
    frame["decision"] = frame.fraud_probability >= threshold
    outcomes = pd.DataFrame(
        [
            dict(
                sample_id=r["case_id"],
                label_value=r["label"],
                label_available_timestamp=r["label_time"],
            )
            for r in rows
            if r["label"] is not None
        ]
    )
    return Monitor.prepare_population(
        predictions=frame, labels=outcomes, monitoring_cutoff=datetime.fromtimestamp(at, UTC)
    )


def monitor(
    out: Path, names: list[str], ref: pd.DataFrame, current: pd.DataFrame, tag: str
) -> Record:
    from temporal_mle.platform_integration import DelayedSupervisionMonitoringBuilder as Monitor

    files = Monitor.run_reports(
        reference_population=ref,
        current_population=current,
        feature_columns=names,
        model_id=tag,
        reference_id="frozen-promotion-review",
        output_directory=out,
    )
    require("performance_json" in files, "unsupported performance report")
    summary: Record = json.loads(files["summary"].read_bytes())
    metrics = json.loads(files["drift_json"].read_bytes())["metrics"]
    summary["drift"] = next(
        m["value"] for m in metrics if m["metric_name"].startswith("DriftedColumnsCount")
    )
    summary["investigate_drift"] = summary["drift"]["share"] >= 0.5
    for key in ("current", "reference"):
        section = summary[key]
        section["mean_negative_probability"] = section.pop("mean_fraud_probability")
    files["summary"].write_text(json.dumps(summary, indent=2, allow_nan=False))
    return summary
