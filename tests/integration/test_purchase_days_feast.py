from __future__ import annotations

import os
from pathlib import Path

import pytest

from mle_platform.projects.purchase_days.__main__ import run


@pytest.mark.integration
@pytest.mark.skipif(
    not os.getenv("HM_TRANSACTION_ZIP"), reason="requires local H&M transaction ZIP and Feast"
)
def test_purchase_days_feast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FEAST_USAGE", "False")
    report = run(Path(os.environ["HM_TRANSACTION_ZIP"]))
    assert report["parity"]
    assert report["online_queries"] == 512
    assert report["concurrent_online"]["n"] == 128
    assert report["historical_rows"] == report["online_rows"] + report["fit_rows"]
    assert (
        report["contracts"]["first_purchase_day"]["state"]
        != report["contracts"]["all_week"]["state"]
    )
    assert report["targets"]["all_week"]["cold"]["targets"] == 831
    assert report["review"]["decision"] == "hold"
    assert report["exposure"] == 0
