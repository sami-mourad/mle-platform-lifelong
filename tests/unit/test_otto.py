"""Session-level retrieval controls. The paired Temporal package is optional for core CI."""

from __future__ import annotations

import os
from collections import Counter
from dataclasses import replace
from pathlib import Path

import pytest

pytest.importorskip("temporal_reference.otto")

from temporal_reference.otto import (
    PREFIX,
    TEST_START,
    TRAIN_CATALOG_END,
    Event,
    Prefix,
    Session,
    question,
)

from mle_platform.projects.otto import Index, K, Query, Versions, run, select, summarize


def catalog() -> Index:
    return Index(
        Counter(range(26)),
        Counter(),
        Counter(),
        {23: [(21, 2)]},
        list(range(K)),
        Versions("v", "e", "i", "b"),
        TRAIN_CATALOG_END - 1,
    )


def test_training_only_sampling() -> None:
    past = Prefix(1, TRAIN_CATALOG_END + PREFIX, (Event(TRAIN_CATALOG_END, 23, "clicks"),))
    items = list(range(30))
    truth = {"clicks": {23}, "carts": set(), "orders": {29}}
    subset = select(items, truth, past, "train")
    assert subset == select(items, truth, past, "train")
    assert {23, 29} <= set(subset) and len(subset) == 12
    with pytest.raises(ValueError, match="training-only"):
        select(items, truth, past, "test")
    later = Prefix(1, TEST_START + PREFIX, (Event(TEST_START, 23, "clicks"),))
    with pytest.raises(ValueError, match="training-only"):
        select(items, truth, later, "train")


def test_prefix_retrieval_independent_of_suffix() -> None:
    index = catalog()
    before = Event(TEST_START, 23, "clicks")
    row = question(Session(2, (before, Event(TEST_START + PREFIX, 21, "orders"))), "test")
    other = question(Session(2, (before, Event(TEST_START + PREFIX, 22, "clicks"))), "test")
    assert row and other
    items, features = index.retrieve(row[0])
    assert items[:2] == [23, 21]
    assert (items, features) == index.retrieve(other[0])
    with pytest.raises(ValueError, match="future"):
        replace(index, last_event=TEST_START).retrieve(row[0])


def test_missing_catalog_and_missed_candidates_count() -> None:
    index = catalog()
    prefix = Prefix(2, TEST_START + PREFIX, (Event(TEST_START, 45, "clicks"),))
    items, x = index.retrieve(prefix)
    q = Query(prefix, True, items, x, {"orders": {1, 21, 99}})
    r = summarize(index, [q], [items], "orders")["cold_prefix"]
    assert r["hits"] == r["out_of_catalog"] == r["in_catalog_missed"] == 1
    assert r["recall_at_20"] == 1 / 3
    with pytest.raises(ValueError, match="ranking"):
        summarize(index, [q], [[*items[:-1], 99]], "orders")


def test_version_mismatch() -> None:
    index = catalog()
    bundle = index.measure("backbone")
    bundle.check(index.measure("backbone"))
    for field in ("index", "backbone", "sparse_embeddings", "vocabulary"):
        with pytest.raises(ValueError, match="incompatible ranking"):
            bundle.check(replace(bundle, **{field: "old"}))
    index.neighbors[23].append((7, 4))
    with pytest.raises(ValueError, match="incompatible ranking"):
        bundle.check(index.measure("backbone"))


@pytest.mark.skipif(not os.getenv("OTTO_SDK_SOURCE"), reason="optional licensed data and Feast")
def test_real_replay() -> None:
    result = run(Path(os.environ["OTTO_SDK_SOURCE"]))
    report = result["evaluation"]
    assert report["parity"] and report["online_queries"] == 3072
    assert report["historical_rows"] == 139969 and report["online_rows"] == 78250
    assert result["catalog_last_ms"] < TRAIN_CATALOG_END
    assert result["decision"] == "shadow only" and result["cold_gate"] == "hold"
    assert result["exposure"] == 0
    for action, metrics in report["per_action"].items():
        assert metrics["all"]["targets"] == result["source"]["splits"]["test"]["targets"][action]
        assert metrics["cold_prefix"]["candidate_hits"] == 0
