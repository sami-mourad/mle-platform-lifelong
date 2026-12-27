"""Predict the entire next batch before admitting any of its labels to training."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from typing import Any
from zipfile import ZipFile

import numpy as np
from numpy.typing import NDArray
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import StratifiedShuffleSplit
from sklearn.pipeline import Pipeline, make_pipeline
from sklearn.preprocessing import StandardScaler

from mle_platform.loop.evidence import Record, require

Matrix = NDArray[np.float64]
Labels = NDArray[np.int64]
TEMPERATURES = (0.5, 1.0, 2.0, 4.0, 8.0, 16.0)
SEEDS = (17, 31, 79)
CLASSES = np.arange(1, 7)


@dataclass(frozen=True)
class Batch:
    x: Matrix
    y: Labels

    def counts(self) -> list[int]:
        return [int(n) for n in np.bincount(self.y, minlength=7)[1:]]

    def subset(self, index: NDArray[Any]) -> Batch:
        return Batch(self.x[index], self.y[index])


def load_archive(path: Path) -> tuple[str, list[Batch]]:
    """Use Temporal's parser without fetching, extracting or copying the source data."""
    from temporal_reference.gas import ARCHIVE_SHA256, read_batch

    batches = []
    with path.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
        require(digest == ARCHIVE_SHA256, "expected original UCI 270 archive")
        source.seek(0)
        with ZipFile(source) as archive:
            for i in range(1, 11):
                with archive.open(f"batch{i}.dat") as stream:
                    rows = list(read_batch(line.decode("ascii") for line in stream))
                batches.append(
                    Batch(np.array([r.features for r in rows]), np.array([r.gas for r in rows]))
                )
    return digest, batches


def split(first: Batch) -> tuple[Batch, Batch]:
    mask = np.array(
        [
            hashlib.sha256(f"retained-v1|{i}".encode()).digest()[0] % 5 == 0
            for i in range(len(first.y))
        ]
    )
    return first.subset(~mask), first.subset(mask)


def fit(train: Batch) -> Pipeline:
    require(np.array_equal(np.unique(train.y), CLASSES), "need all six gases for training")
    model = make_pipeline(StandardScaler(), LogisticRegression(C=0.1, max_iter=1000))
    model.fit(train.x, train.y)
    return model


def loss(logits: Matrix, y: Labels) -> Matrix:
    return np.asarray(
        np.logaddexp.reduce(logits, axis=1) - logits[np.arange(len(y)), y - 1], dtype=np.float64
    )


def metrics(logits: Matrix, y: Labels) -> Record:
    require(logits.shape == (len(y), 6) and len(y) and np.isfinite(logits).all(), "bad scores")
    require(np.isin(y, CLASSES).all(), "missing gas labels")
    p = np.exp(logits - np.logaddexp.reduce(logits, axis=1, keepdims=True))
    hit = p.argmax(axis=1) + 1 == y
    confidence = p.max(axis=1)
    gaps = np.bincount(np.minimum((confidence * 10).astype(int), 9), weights=confidence - hit)
    return dict(
        n=len(y),
        accuracy=float(hit.mean()),
        log_loss=float(loss(logits, y).mean()),
        brier_sum=float(np.square(p - (y[:, None] == CLASSES)).sum(axis=1).mean()),
        ece_10=float(np.abs(gaps).sum() / len(y)),
    )


def temperature(history: list[Matrix], labels: list[Labels]) -> float:
    if not history:
        return 1.0
    logits, y = np.vstack(history), np.concatenate(labels)
    return min(TEMPERATURES, key=lambda t: float(loss(logits / t, y).sum()))


def support(train: Matrix, values: Matrix) -> Matrix:
    """Append per-sensor log frequency of the reading's bin in the fit sample."""
    scale = StandardScaler().fit(train)
    edges = [-3.0, -2.0, -1.0, 0.0, 1.0, 2.0, 3.0]
    bins = np.searchsorted(edges, scale.transform(train))
    hist = np.array([np.bincount(col, minlength=8) for col in bins.T])
    selected = hist[np.arange(train.shape[1]), np.searchsorted(edges, scale.transform(values))]
    return np.column_stack((values, np.log1p(selected)))


def ablation(train: Batch, test: Batch, retained: Batch) -> list[Record]:
    """Three paired, capped replay samples with one fit per arm and no tuning."""
    trials = []
    for seed in SEEDS:
        sampler = StratifiedShuffleSplit(
            n_splits=1, train_size=min(1024, int(len(train.y) * 0.8)), random_state=seed
        )
        rows, _ = next(sampler.split(train.x, train.y))
        sample = train.subset(rows)
        trial: Record = {"seed": seed, "n_fit": len(rows)}
        for name, use_support in (("raw", False), ("support", True)):
            begin = perf_counter()
            x, z, r = (sample.x, test.x, retained.x)
            if use_support:
                x, z, r = (support(sample.x, v) for v in (x, z, r))
            model = fit(Batch(x, sample.y))
            predictions, previous = model.decision_function(z), model.decision_function(r)
            trial[name] = dict(
                seconds=perf_counter() - begin,
                next=metrics(predictions, test.y),
                retained=metrics(previous, retained.y),
            )
        trials.append(trial)
    return trials


def uncertainty(stages: list[Record], arm: str) -> Record:
    """Average paired loss differences over seeds, then resample adjacent batch pairs."""
    result = {}
    for cohort in ("next", "retained"):
        delta = np.array(
            [
                [
                    t["support"][cohort]["log_loss"] - t["raw"][cohort]["log_loss"]
                    for t in stage["ablation"]
                ]
                if arm == "support"
                else [stage[cohort][arm]["log_loss"] - stage[cohort]["unchanged"]["log_loss"]]
                for stage in stages
            ]
        )
        means = delta.mean(axis=1)
        starts = np.random.default_rng(2026).integers(
            len(stages) - 1, size=(2000, (len(stages) + 1) // 2)
        )
        indices = np.stack([starts, starts + 1], axis=-1).reshape(2000, -1)[:, : len(stages)]
        interval = np.quantile(means[indices].mean(axis=1), [0.025, 0.975])
        result[cohort] = dict(
            mean_nats=float(means.mean()),
            block_interval=interval.tolist(),
            per_batch=means.tolist(),
            per_seed=delta.mean(axis=0).tolist(),
            worse_batches=int((means > 0).sum()),
        )
    return result


@dataclass(frozen=True)
class Result:
    report: Record
    incumbent: Pipeline
    challenger: Pipeline
    train: Batch
    test: Batch


def replay(batches: list[Batch]) -> Result:
    require(len(batches) >= 3, "need a fit batch and at least two future batches")
    train, retained = split(batches[0])
    baseline = fit(train)
    scale = baseline[0]
    initial = train.counts()
    history: dict[str, list[Matrix]] = {k: [] for k in ("unchanged", "recalibrate", "refit")}
    labels: list[Labels] = []
    stages = []
    for i, test in enumerate(batches[1:], 2):
        start = perf_counter()
        refit = fit(train)
        fit_time = perf_counter() - start
        start = perf_counter()
        t = temperature(history["unchanged"], labels)
        recalibrate_time = perf_counter() - start
        changed = int((np.abs(scale.transform(test.x).mean(axis=0)) > 1).sum())
        frozen = baseline.decision_function(test.x)
        predictions = dict(
            unchanged=frozen, recalibrate=frozen / t, refit=refit.decision_function(test.x)
        )
        earlier = baseline.decision_function(retained.x)
        old = dict(
            unchanged=earlier, recalibrate=earlier / t, refit=refit.decision_function(retained.x)
        )
        stages.append(
            dict(
                batch=i,
                fit_n=len(train.y),
                fit_counts=train.counts(),
                features_over_one_sd=changed,
                investigate=changed / test.x.shape[1] >= 0.1,
                temperature=t,
                refit_seconds=fit_time,
                recalibrate_seconds=recalibrate_time,
                class_counts=test.counts(),
                next={k: metrics(v, test.y) for k, v in predictions.items()},
                retained={k: metrics(v, retained.y) for k, v in old.items()},
                ablation=ablation(train, test, retained),
            )
        )
        for k, v in predictions.items():
            history[k].append(v)
        labels.append(test.y)
        if i < len(batches):
            train = Batch(np.vstack((train.x, test.x)), np.concatenate((train.y, test.y)))
    pooled = {k: metrics(np.vstack(v), np.concatenate(labels)) for k, v in history.items()}
    report = dict(
        initial_counts=initial,
        retained_counts=retained.counts(),
        stages=stages,
        pooled=pooled,
        seeds=list(SEEDS),
        support_minus_raw=uncertainty(stages, "support"),
        refit_minus_frozen=uncertainty(stages, "refit"),
        recalibrate_minus_frozen=uncertainty(stages, "recalibrate"),
    )
    return Result(report, baseline, refit, train, test)
