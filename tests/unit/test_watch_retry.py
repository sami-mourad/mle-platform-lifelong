"""Only an explicit acknowledgement of the current failure resumes a blocked candidate."""

from pathlib import Path

import pytest

from mle_platform.loop.evidence import digest
from mle_platform.orchestration import release_watch as watch


def test_retry_once_per_current_hold(tmp_path: Path) -> None:
    start = "2026-01-01T00:00:00Z"
    at = "2026-02-01T00:00:00Z"
    rev = dict(
        dataset=watch.DATASET,
        epoch=1,
        contract=digest("contract"),
        training=digest(1),
        content=digest("a"),
        rows=11,
    )
    watch.configure(tmp_path, start, days=30, mode="focused", initial=rev)
    watch.offer(tmp_path, dict(rev, epoch=2, content=digest("b"), training=digest(2)), at)
    intent = watch.tick(tmp_path, at)["intent"]
    watch.hold(tmp_path, intent, failure="failed-3")
    assert watch.tick(tmp_path, at)["failed_run"] == "failed-3"
    with pytest.raises(ValueError, match="hold changed"):
        watch.reopen(tmp_path, "failed-2", at)
    current = watch.reopen(tmp_path, "failed-3", at)
    assert current["intent"] == intent and current["retry"] == "failed-3"
    assert current["action"] == "stage-candidate"
    with pytest.raises(ValueError, match="hold changed"):
        watch.reopen(tmp_path, "failed-3", at)
    watch.hold(tmp_path, intent, failure="failed-3")
    assert watch.tick(tmp_path, at)["action"] == "stage-candidate"
    watch.hold(tmp_path, intent, failure="failed-6", retry="failed-3")
    assert watch.tick(tmp_path, at)["action"] == "failed-review"
    assert len(watch.state(tmp_path)["reviews"]) == 1
