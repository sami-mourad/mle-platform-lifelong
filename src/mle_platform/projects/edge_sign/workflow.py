"""A local operator can review each proposed change before it is committed."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from importlib.metadata import version
from pathlib import Path

from mle_platform.loop.evidence import Record, digest, encode, require, validate

from .authority import Authority
from .brief import render
from .experiments import audit_shadow, review_controls
from .features import Parity
from .monitoring import monitor, population
from .policy import BOOT, DAY, END, FIT, REVIEW, assess, eligible, finish, period
from .registry import alias, client, load, register, scores
from .serving import Handle, load_state, verify


def save(path: Path, payload: object) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(encode(payload))
    tmp.replace(path)


def prepare(path: Path, out: Path, scripted: bool, *, baseline_only: bool = False) -> None:
    import mlflow
    from temporal_reference.edges import load_edges

    data = load_edges(path, train_cutoff=FIT)
    validate(data)
    train, ev, names = data["train"], data["evaluation"], data["feature_names"]
    print("SNAP", data["audit"], flush=True)
    port, x = Parity.publish(out / "feast", train + ev, names)
    port.online(ev)
    print("FEAST parity", len(x), "historical,", len(ev), "online", flush=True)
    reg = client(out)
    eid = mlflow.create_experiment("edge_sign", artifact_location=(out / "models").as_uri())
    mlflow.set_experiment(experiment_id=eid)
    train_hash = digest(dict(features=names, train=train, as_of=FIT))
    bundles = []
    require(not baseline_only or not scripted, "baseline must have an operator")
    for role in ("baseline",) if baseline_only else ("baseline", "challenger"):
        model = register(role, x.iloc[: len(train)], [r["label"] for r in train], train_hash)
        bundles.append(model)
        require(alias(reg) is None, "training mutated champion")
    print("STAGED", [b["uri"] for b in bundles], "alias unset", flush=True)
    state = {k: v for k, v in data.items() if k != "train"}
    state.update(
        bundles=bundles,
        owner="scripted-local-review" if scripted else "operator",
        versions={
            name: version(name)
            for name in ("feast", "mlflow", "bentoml", "evidently", "scikit-learn", "pandas")
        },
    )
    if baseline_only:
        state["track"] = "watch/v1"
    save(out / "state.json", state)
    marker = out / "state.sha256.tmp"
    marker.write_text(digest(state))
    marker.replace(out / "state.sha256")


def proposal(out: Path, db: Authority, state: Record) -> Record:
    rows = state["evaluation"]
    names = state["feature_names"]
    port = Parity(out / "feast", names)
    a = state["bundles"][0]
    n = len(db.history())
    if n == 0:
        group = period(rows, FIT, BOOT - 7 * DAY)
        initial = scores(load(a), port.online(group))
        evidence = eligible(group, initial, BOOT)
        evidence.update(kind="bootstrap", bundle=digest(a))
        bundle = a
    elif n == 1:
        b = state["bundles"][1]
        group = period(rows, BOOT, REVIEW - 7 * DAY)
        frame = port.online(group)
        left, right = scores(load(a), frame), scores(load(b), frame)
        early = assess(group, left, right, REVIEW - 7 * DAY)
        evidence = assess(group, left, right, REVIEW)
        reverse = assess(group, right, left, REVIEW)
        require(
            early["decision"] == "HOLD" and reverse["decision"] == "REJECT", "unexpected controls"
        )
        evidence.update(
            kind="promotion", bundle=digest(b), incumbent=digest(a), early=early, reverse=reverse
        )
        save(
            out / "comparison.json",
            dict(left=left, right=right, cases=[r["case_id"] for r in group], evidence=evidence),
        )
        bundle = b
    elif n == 2:
        later = finish(period(rows, REVIEW, END), state["outcomes"])
        baseline = scores(load(a), port.online(later))
        evidence = eligible(later, baseline, END + 7 * DAY)
        require((out / "monitor.json").is_file(), "missing monitoring")
        evidence.update(
            kind="recovery",
            bundle=digest(a),
            incident="injected challenger withdrawal",
            monitor=digest(json.loads((out / "monitor.json").read_bytes())),
        )
        bundle = a
    else:
        raise ValueError("already complete")
    event = db.proposal(bundle, evidence, state["owner"])
    if state["owner"] == "operator":
        return bind_window(out / f"proposal-{n + 1}.json", event, datetime.now(UTC))
    return event


def bind_window(path: Path, event: Record, now: datetime) -> Record:
    """Replay a previously viewed proposal for at most one hour."""
    if path.is_file():
        old: Record = json.loads(path.read_bytes())
        issued = datetime.fromisoformat(old.pop("issued"))
        if old == event and issued <= now < issued + timedelta(hours=1):
            return dict(event, issued=issued.isoformat())
    return dict(event, issued=now.isoformat())


def lost_ack() -> None:
    raise TimeoutError("injected after MLflow accepted the alias")


def advance(out: Path, approval: str | None, *, scripted: bool = False) -> Record:
    state = load_state(out)
    require(scripted == (state["owner"] == "scripted-local-review"), "review mode mismatch")
    db = Authority(out)
    reg = client(out)
    port = Parity(out / "feast", state["feature_names"])
    try:
        require(
            not any(e["evidence"].get("handoff") for e in db.history()),
            "continuing history requires handoff",
        )
        db.reconcile(reg)
        while True:
            events = db.history()
            n = len(events)
            if approval is not None:
                for previous in events:
                    if approval == previous["approval"]:
                        return dict(status="already committed", epoch=previous["epoch"], head=n)
                require(n < 3, "unknown approval on completed replay")
            if state.get("track") == "watch/v1" and n:
                require(approval is None, "unknown approval after initialization")
                return dict(status="bootstrap confirmed", epoch=n, approval=events[-1]["approval"])
            if n == 2:
                observe(out, db, state, port)
            if n == 3:
                return conclude(out, db, state, port)
            event = proposal(out, db, state)
            key = digest(event)
            evidence = event["evidence"]
            save(out / f"proposal-{n + 1}.json", event)
            if n == 1:
                print(
                    "HOLD",
                    evidence["early"]["pending"],
                    "pending, then paired delta",
                    round(evidence["upper"], 6),
                    "reverse",
                    evidence["reverse"]["decision"],
                    flush=True,
                )
            print(evidence["kind"], evidence["decision"], key, flush=True)
            if not scripted and approval is None:
                return dict(
                    status="awaiting review", approval=key, proposal=f"proposal-{n + 1}.json"
                )
            old = Handle.pin(db) if n == 1 else None
            if old:
                save(out / "admission.json", dict(epoch=old.epoch, bundle=digest(old.bundle)))
            epoch = db.commit(event, key if scripted else str(approval), reg, load)
            approval = None
            if epoch == 2 and scripted:
                try:
                    db.reconcile(reg, after_write=lost_ack)
                except TimeoutError:
                    require(alias(reg) == event["bundle"]["version"], "lost acknowledgement")
                    print("RECONCILE observed MLflow write after injected timeout", flush=True)
            db.reconcile(reg)
            print("COMMIT generation", epoch, "MLflow version", alias(reg), flush=True)
            if old:
                record_old(out, db, state, port, old)
            if not scripted and epoch == 3:
                return conclude(out, db, state, port)
    finally:
        db.close()


def record_old(out: Path, db: Authority, state: Record, port: Parity, handle: Handle) -> None:
    row = period(state["evaluation"], BOOT, REVIEW - 7 * DAY)[-1]
    save(out / "old.json", handle.predict(db, port, [row], "admitted-before-promotion"))


def observe(out: Path, db: Authority, state: Record, port: Parity) -> None:
    names = state["feature_names"]
    rows = state["evaluation"]
    if not (out / "old.json").exists():
        pending = json.loads((out / "admission.json").read_bytes())
        old = state["bundles"][0]
        require(pending == dict(epoch=1, bundle=digest(old)), "missing prior admission")
        record_old(
            out,
            db,
            state,
            port,
            Handle(1, old, load(old), db.history()[0]["evidence"]["policy"]["threshold"]),
        )
    current = period(rows, REVIEW, END)
    handle = Handle.pin(db)
    observed = handle.predict(db, port, current, "monitor")
    save(out / "live.json", observed)
    observed_scores = [r["score"] for r in observed]
    comparison = json.loads((out / "comparison.json").read_bytes())
    require(comparison["evidence"] == db.history()[1]["evidence"], "changed review")
    ref_rows = period(rows, BOOT, REVIEW - 7 * DAY)
    require(
        assess(ref_rows, comparison["left"], comparison["right"], REVIEW)["score_digest"]
        == comparison["evidence"]["score_digest"],
        "changed scores",
    )
    controls = review_controls(ref_rows, comparison["left"], comparison["right"])
    shadow = audit_shadow(out / "shadow.json", ref_rows, handle.bundle["artifact"])
    save(out / "reviews.json", controls)
    threshold = db.history()[1]["evidence"]["policy"]["threshold"]
    report = monitor(
        out / "reports",
        names,
        population(ref_rows, comparison["right"], names, REVIEW, threshold),
        population(current, observed_scores, names, END, threshold),
        handle.bundle["tag"],
    )
    report["shadow"] = shadow
    report["review_widths"] = controls["mean_remaining_width"]
    final = finish(current, state["outcomes"])
    require(finish(final, state["outcomes"]) == final, "non-idempotent outcome")
    report["completed"] = assess(
        final, scores(load(state["bundles"][0]), port.online(final)), observed_scores, END + 7 * DAY
    )
    save(out / "monitor.json", report)
    print(
        "EVIDENTLY",
        report["current"]["matured_prediction_count"],
        "mature,",
        len(state["outcomes"]),
        "late outcomes joined",
        flush=True,
    )


def conclude(out: Path, db: Authority, state: Record, port: Parity) -> Record:
    row = state["evaluation"][-1]
    recovered = Handle.pin(db).predict(db, port, [row], "recovered")
    observed = recovered
    for name in ("old", "live"):
        observed += json.loads((out / f"{name}.json").read_bytes())
    save(out / "observed.json", sorted(observed, key=lambda r: r["attempt"]))
    report = verify(out)
    report.update(
        audit=state["audit"],
        input_digest=state["input_digest"],
        versions=state["versions"],
        releases=[
            dict(
                epoch=e["epoch"],
                version=e["bundle"]["version"],
                approval=e["approval"],
                artifact=e["bundle"]["artifact"],
                owner=e["owner"],
                evidence=e["evidence"],
            )
            for e in db.history()
        ],
        monitor=json.loads((out / "monitor.json").read_bytes()),
    )
    (out / "brief.html").write_text(render(report), encoding="utf-8")
    save(out / "report.json", report)
    return dict(
        status=report["status"],
        receipts=report["receipts"],
        remedies=report["remedies"],
        out=str(out),
    )
