"""Dagster recommendation only. No mutable alias or serving pointer is written."""

from __future__ import annotations

from typing import Any

from ._compat import asset_compat


@asset_compat(group_name="synthaml", compute_kind="release")
def synthaml_recommended_release(synthaml_model_candidate: tuple[Any, Any]) -> str:
    result, decision = synthaml_model_candidate
    if not decision.approved:
        raise RuntimeError(f"candidate did not pass promotion policy: {decision.reasons}")
    return result.release_manifest.release_id
