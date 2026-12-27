"""A third task beside alerts and gas. No download, training, export or publication."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from contextlib import closing
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from mle_platform.loop.evidence import Record, digest, encode, require
from mle_platform.loop.storage import LocalStore, Storage

type Ranker = Callable[[Record], list[int]]


def recent(prefix: Record) -> list[int]:
    return list(dict.fromkeys(event[1] for event in reversed(prefix["events"])))


def compare(store: Storage, rank: Ranker, revision: str) -> Record:
    """Only the prefix crosses the compute boundary. Leave the targets with the evaluator."""
    from temporal_reference.domains import SESSION, Catalog, split_session

    cutoff = 100
    row = dict(
        session=1,
        events=[
            dict(ts=60, aid=1, type="clicks"),
            dict(ts=90, aid=2, type="clicks"),
            dict(ts=100, aid=2, type="carts"),
            dict(ts=100, aid=3, type="clicks"),
            dict(ts=110, aid=4, type="orders"),
        ],
    )
    catalog = Catalog(frozenset({1, 2, 3}), 50, "vocab-v1", "none", revision, "fixed-v1")
    prefix, targets = split_session(row, cutoff)
    require(prefix["schema"] == SESSION.schema and len(prefix["events"]) == 2, "incorrect cutoff")
    ranking = rank(json.loads(encode(prefix)))
    scores = catalog.score(prefix, targets, ranking, 1, observed=catalog)
    bundle = dict(asdict(catalog), items=sorted(catalog.items))
    body = dict(
        schema=SESSION.schema,
        prefix=digest(prefix),
        catalog=digest(bundle),
        ranking=ranking,
        scores=scores,
    )
    receipt = encode(body)
    pin = store.put("session-review", receipt)
    require(store.read("session-review", pin) == receipt, "damaged storage round trip")
    return dict(domain=SESSION.schema, digest=digest(body), scores=scores, exposure=0)


def standalone() -> Record:
    with (
        TemporaryDirectory() as tmp,
        closing(LocalStore(Path(tmp) / "local.db", domain="session")) as store,
    ):
        return compare(store, recent, "recent-v1")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--temporal",
        type=Path,
        default=Path(__file__).resolve().parents[2] / "temporal-mle-data-contract",
    )
    sys.path.insert(0, str(parser.parse_args().temporal.resolve() / "src"))
    print(json.dumps(standalone(), indent=2))
