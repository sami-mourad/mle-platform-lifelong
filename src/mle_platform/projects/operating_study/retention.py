"""A paired, fixed-size experiment with permanently reserved gas readings."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path
from time import perf_counter

import numpy as np
from sklearn.model_selection import StratifiedShuffleSplit

from mle_platform.loop.evidence import Record, digest, require
from mle_platform.projects.gas_drift.replay import (
    SEEDS,
    Batch,
    fit,
    load_archive,
    loss,
    support,
)

N_FIT = 256


def reserved(batch: Batch) -> tuple[Batch, Batch]:
    """Hash by the measurement, without class, date, concentration or row position."""
    mask = np.array([sha256(row.astype("<f8").tobytes()).digest()[0] < 51 for row in batch.x])
    require(0 < int(mask.sum()) < len(batch.y), "empty gas split")
    return batch.subset(~mask), batch.subset(mask)


def sample(batch: Batch, seed: int) -> tuple[Batch, str]:
    require(len(batch.y) >= N_FIT + 6 and len(np.unique(batch.y)) == 6, "insufficient replay")
    split = StratifiedShuffleSplit(n_splits=1, train_size=N_FIT, random_state=seed)
    rows, _ = next(split.split(batch.x, batch.y))
    chosen = batch.subset(rows)
    return chosen, sha256(chosen.x.astype("<f8").tobytes()).hexdigest()


def contrast(stages: list[Record], left: str, right: str, cohort: str) -> Record:
    """Equal weight per seed, then per shift. Resample adjacent pairs of shifts."""
    delta = np.array(
        [[trial[left][cohort] - trial[right][cohort] for trial in s["trials"]] for s in stages]
    )
    require(len(stages) >= 3 and np.isfinite(delta).all(), "insufficient shifts")
    means = delta.mean(axis=1)
    n = len(means)
    starts = np.random.default_rng(42).integers(n - 1, size=(2000, (n + 1) // 2))
    positions = np.stack([starts, starts + 1], axis=-1).reshape(2000, -1)[:, :n]
    return dict(
        mean=float(means.mean()),
        worse=int((means > 0).sum()),
        better=int((means < 0).sum()),
        per_shift=means.tolist(),
        per_seed=delta.mean(axis=0).tolist(),
        block_interval_95=np.quantile(means[positions].mean(axis=1), [0.025, 0.975]).tolist(),
    )


def run(archive: Path) -> Record:
    started = perf_counter()
    raw_sha, batches = load_archive(archive)
    # Never add retention panels to future replay populations.
    past, held = reserved(batches[0])
    fixed = past
    panels = [held]
    stages = []
    for i, future in enumerate(batches[1:], start=2):
        trials = []
        # Frozen arms reconstruct the identical first model to equalize training work.
        for seed in SEEDS:
            trial: Record = {"seed": seed}
            for schedule, population in (("fixed", fixed), ("updated", past)):
                example, identity = sample(population, seed)
                trial[schedule + "_sample"] = identity
                target = np.vstack([future.x, *[p.x for p in panels]])
                for features in ("raw", "support"):
                    t0 = perf_counter()
                    x, z = example.x, target
                    if features == "support":
                        x, z = support(x, x), support(x, z)
                    learner = fit(Batch(x, example.y))
                    logits = learner.decision_function(z)
                    elapsed = perf_counter() - t0
                    losses = []
                    start = 0
                    for segment in [future, *panels]:
                        stop = start + len(segment.y)
                        losses.append(float(loss(logits[start:stop], segment.y).mean()))
                        start = stop
                    trial[f"{schedule}_{features}"] = dict(
                        next=losses[0],
                        retained=float(np.mean(losses[1:])),
                        by_panel=losses[1:],
                        fit_and_score_seconds=elapsed,
                    )
            trials.append(trial)
        stages.append(
            dict(
                next_batch=i,
                n_next=len(future.y),
                eligible_prefix=len(past.y),
                panel_sizes=[len(p.y) for p in panels],
                trials=trials,
            )
        )
        if i < len(batches):
            admitted, held = reserved(future)
            panels.append(held)
            past = Batch(np.vstack((past.x, admitted.x)), np.concatenate((past.y, admitted.y)))
    comparisons = {}
    for arm, base in [
        ("updated_support", "updated_raw"),
        ("fixed_support", "fixed_raw"),
        ("updated_raw", "fixed_raw"),
        ("updated_support", "fixed_support"),
    ]:
        comparisons[f"{arm}_minus_{base}"] = {
            k: contrast(stages, arm, base, k) for k in ("next", "retained")
        }
    return dict(
        study="gas-matched/v1",
        archive_sha256=raw_sha,
        stages=stages,
        seeds=list(SEEDS),
        replay_rows=N_FIT,
        n_fits=len(stages) * len(SEEDS) * 4,
        shifts=len(stages),
        comparisons=comparisons,
        measure="mean multiclass log loss in nats",
        design_digest=digest([N_FIT, SEEDS, 51, 42, 2000]),
        seconds=perf_counter() - started,
    )
