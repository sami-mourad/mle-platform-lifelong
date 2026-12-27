# Recover the median-split candidate after a correction

An old model can still load after a label correction. The fitted rates can now be wrong. To reproduce the original decision, keep the original release and its admission record. To recompute the candidate, start from a training prefix that still agrees with the corrected history.

## Try the single-node drill

Run from Lifelong with both source checkouts side by side. This example needs only Python and writes to a temporary SQLite file.

```bash
PYTHONPATH=src:../temporal-mle-data-contract/src python - <<'PY'
from pathlib import Path
from tempfile import TemporaryDirectory
from temporal_reference import demo_snapshot
from mle_platform.loop.checkpoints import save_cut, recover
from mle_platform.loop.evidence import fit

with TemporaryDirectory() as folder:
    path = Path(folder) / "cuts.sqlite"
    data = demo_snapshot()
    save_cut(path, data, stop=12, ranks=3, expected_generation=0)
    result = recover(path, data)
    assert result.model == fit(data["train"], data["feature_names"], split_feature="signal_rate")
    print(result.offset, result.replayed, result.model["rates"])
PY
```

The fixture restores 12 rows and incorporates 20 more. The comparison calls the existing row-wise fit independently. A recovered candidate still needs review and approval.

## What survives a failure

The learner stores positive and negative counts per distinct signal value. A later suffix can move the median. Recalculating the median and rates from the counts handles that change. Storing only two rates and the old cut loses the information needed to do this.

Rows before the exclusive offset are assigned round-robin to up to 64 logical ranks. One SQLite transaction checks the expected generation, writes every rank and commits a digest of the ordered shard inventory. Each shard binds its generation, rank and training prefix. An old writer fails after another writer advances the generation.

Restore checks the caller's validated snapshot, then considers cuts from longest to shortest. It checks the retained prefix digest, including label revisions, feature names and schema, and verifies every shard and row count. A damaged inventory or a changed prefix falls back to the next eligible cut. Generation zero means a full rebuild. The result records rejection reasons, the selected generation, the number of rows replayed and the current head generation for fencing the next write.

With the development dependencies installed, run `PYTHONPATH=src python -m pytest tests/loop/test_checkpoints.py`. Controls include a six-label correction that changes the review decision, withdrawal of the first row, a staging failure, a retry after commit, missing and mixed shards, racing writers and an older SQLite backup. Tests compare model bytes, scores and threshold decisions to a cold fit.

## Limits

This is a deterministic supervised learner on an already assembled, mature training set. There is no graph, optimizer, stochastic sampler or pending-label queue inside the learner. The source history and local database are trusted. Digests detect accidental changes. The database and backup share a host. No distributed barrier or independent storage failure domain is tested. The replay count measures learner updates only. Validation and lineage checks still read the retained history, so this count cannot establish a wall-time speedup. The utility neither changes the active release nor erases historical records.
