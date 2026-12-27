"""A scripted historical replay. No production approval or provider access."""

from __future__ import annotations

import json
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from . import worker
from .evidence import Record, digest, encode, instant, require
from .journal import OWNER, Approval, Journal
from .planner import Intent, Ledger
from .storage import LocalStore


def _publish(j: Journal, directory: Path, review: Record, now: str) -> int:
    expiry = (instant(now) + timedelta(minutes=5)).isoformat()
    approval = Approval(digest(review), OWNER, expiry)
    epoch = j.commit(digest(review), review, approval, now)
    alias = directory / "local-alias"
    j.reconcile(
        lambda: alias.read_text() if alias.exists() else None, lambda key: alias.write_text(key)
    )
    return epoch


def simulate(directory: Path, data: Record) -> Record:
    """Run in a new directory. Every time below is from a recorded simulation clock."""
    directory.mkdir(parents=True, exist_ok=False)
    path = directory / "journal.sqlite"
    now = data["train_cutoff"]
    train = data["train"]
    intent = Intent(data["input_digest"], 0, len(train), now, 1, 2)
    with closing(Journal(path, data)) as j, closing(Ledger(directory / "jobs.sqlite", 2)) as ledger:
        a = j.stage(j.baseline)
        _publish(j, directory, j.review(a, "bootstrap"), now)
        state, ticket = ledger.wake(intent, now, head=j.epoch)
        require(state == "reserve", "unexpected wake")
        ledger.transition(intent, ticket, now, phase="submitting")
        ledger.transition(intent, ticket, now, phase="submitted", provider="local-fit")
        # Exercise the same bounded File channels as an external worker, entirely on disk.
        params: Record = dict(
            trial=intent.key, attempt=ticket, job_id="local-fit", ceiling=intent.ceiling
        )
        channel = directory / "ml"
        manifest = worker.prepare(channel, data, **params, export_authorized=True)
        receipt = worker.run(channel, manifest)
        candidate = worker.collect(
            channel, directory / "accepted", data, **params, cost=1, trusted_receipt_digest=receipt
        )
        b = j.stage(candidate)
        ledger.transition(
            intent, ticket, now, phase="settled", provider="local-fit", cost=1, result=b
        )
        require(ledger.wake(intent, now, head=j.epoch)[0] == "settled", "duplicate job")
        budget = [list(row) for row in ledger.db.execute("SELECT * FROM events ORDER BY rowid")]
        return _exercise(directory, j, data, a, b, receipt, budget, "release-drill/v1")


def replay_return(directory: Path, data: Record, model: Record, receipt: str) -> Record:
    """Use returned model bytes in a new local simulation. No worker dispatch or live vote."""
    directory.mkdir(parents=True, exist_ok=False)
    with closing(Journal(directory / "journal.sqlite", data)) as j:
        a = j.stage(j.baseline)
        _publish(j, directory, j.review(a, "bootstrap"), data["train_cutoff"])
        b = j.stage(model)
        return _exercise(directory, j, data, a, b, receipt, [], "returned-candidate/v1")


def _exercise(
    directory: Path,
    j: Journal,
    data: Record,
    a: str,
    b: str,
    receipt: str,
    budget: list[list[object]],
    kind: str,
) -> Record:
    path = directory / "journal.sqlite"
    key = data["outcomes"][-1]["case_id"]
    vector = j.cases[key]["vector"]
    j.serve(j.admit(), key, "original", vector)
    j.serve(j.admit(), key, "missing-feature", None)
    hold = j.review(b)
    require(hold["decision"] == "HOLD", "expected delayed labels")
    for event in data["outcomes"]:
        now = event["label_time"]
        seq = j.observe(event, now)
        require(j.observe(event, now) == seq, "duplicate changed revision")
    frozen = j.review(b)
    # Keep an admission through a release change.
    earlier = j.admit()
    _publish(j, directory, frozen, now)

    # Reopen the journal without carrying over a connection or in-memory state.
    j.close()
    with closing(Journal(path)) as restart:
        require(restart.epoch == 2, "failed cold restart")
        restart.serve(restart.admit(), key, "challenger-replay", vector)
        restart.serve(earlier, key, "in-flight", vector)
        refusal = restart.review(a)
        require(refusal["decision"] == "REJECT", "expected inferior candidate")
        try:
            _publish(restart, directory, refusal, now)
        except ValueError as exc:
            require(str(exc) == "not recommended" and restart.epoch == 2, "unexpected refusal")
        else:
            raise ValueError("refused model moved head")
        now = (instant(now) + timedelta(minutes=10)).isoformat()
        last = data["outcomes"][-1]
        restart.observe(
            dict(
                case_id=key, label=1 - last["label"], revision=last["revision"] + 1, label_time=now
            ),
            now,
        )
        restart.revoke(b, "injected incident after corrected adjudication")
        _publish(restart, directory, restart.review(a, "recover"), now)
        restart.serve(restart.admit(), key, "recovered-replay", vector)
        require(restart.epoch == 3 and restart.admit().model_id == a, "recovery failed")
        return dict(
            format=kind,
            simulated=True,
            worker_receipt=receipt,
            budget=budget,
            hold=hold,
            reject=refusal,
            journal=restart.export(),
            outcomes=data["outcomes"],
        )


def verify(report: Record) -> Record:
    """Cold rebuild plus a second scoring calculation from the actual serialized bytes."""
    state = report["journal"]
    data = {**state["input"][0][0], "outcomes": report["outcomes"]}
    with TemporaryDirectory() as tmp:
        expected = simulate(Path(tmp) / "cold", data)
    require(encode(expected) == encode(report), "evidence mismatch on cold replay")
    return verify_predictions(report)


def verify_predictions(report: Record) -> Record:
    """Independently check scoring receipts after the caller has verified cold replay."""
    state = report["journal"]
    releases = {epoch: key for epoch, key, *_ in state["releases"]}
    models = dict(state["models"])
    for _, epoch, receipt in state["attempts"]:
        model = models[releases[epoch]]
        require(digest(model) == receipt["model"], "unexpected model bytes")
        vector = receipt["vector"]
        if vector is None:
            require(receipt["action"] == "refer", "fallback missing")
        else:
            idx = model["index"]
            rate = model["rates"][int(idx is not None and vector[idx] > model["cut"])]
            require(
                rate == receipt["probability"]
                and receipt["action"] == ("review" if rate >= 0.6 else "pass"),
                "wrong decision",
            )
    return dict(
        verified=True,
        digest=digest(report),
        epochs=list(releases),
        attempts=len(state["attempts"]),
        remedies=len(state["remedies"]),
        case_id=state["attempts"][0][2]["case_id"],
    )


def save(directory: Path, data: Record) -> Record:
    report = simulate(directory, data)
    trace = directory / "trace.json"
    with closing(LocalStore(directory / "evidence.sqlite", domain="release-drill")) as store:
        version = store.put(trace.name, encode(report))
        trace.write_bytes(store.read(trace.name, version))
    return verify(json.loads(trace.read_bytes()))
