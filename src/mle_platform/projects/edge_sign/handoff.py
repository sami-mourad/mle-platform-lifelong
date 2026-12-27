"""Compare a watch candidate with the serving head. Only an explicit local vote publishes."""

from __future__ import annotations

import re
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from mle_platform.loop.evidence import Record, digest, instant, require, validate
from mle_platform.orchestration import release_watch as watch
from mle_platform.orchestration.cycles import SOURCE, now, read, write

from .authority import Authority, validate_operator_transition
from .features import Parity
from .policy import DAY, assess, eligible, period
from .registry import alias, client, load, scores
from .serving import load_state
from .transfer import local, registry_copy, transfer
from .workflow import bind_window

PROTOCOL = "edge-release/v1"


def _admit(home: Path, row: Record, at: str) -> None:
    require(not (home / "paused").exists() and row["mode"] != "off", "watch is paused or disabled")
    require(instant(at) >= instant(row["high_water"]), "clock regressed")


def admission(row: Record, head: Record, at: str, *, vote: str | None = None) -> Record:
    status = watch.describe(row, at)
    require(
        (
            status["action"] == "awaiting-review"
            or (
                status["action"] == "failed-review"
                and status["comparison"]
                and status["comparison"]["status"] == "comparison failed"
            )
        )
        and status["review_requested"],
        "no current candidate due for review",
    )
    selected = row["available"]
    entry = row["candidates"][selected["content"]]
    require(
        row["trained"] == selected and entry["review"] == status["review"],
        "changed training revision",
    )
    if vote is not None:
        comparison = entry.get("comparison") or {}
        require(
            comparison.get("status") == "awaiting operator" and comparison.get("approval") == vote,
            "vote belongs to a different candidate",
        )
    # Allow an initially unbound candidate only against the first confirmed bootstrap.
    allowed = [status["intent"]]
    if head["epoch"] == 1 and head["evidence"]["kind"] == "bootstrap":
        allowed.append(digest([status["review"], None, selected]))
    require(entry["intent"] in allowed, "stale candidate parent")
    origin = next(r for r in row["revisions"] if r["training"] == head["bundle"]["training"])
    require(
        selected["epoch"] > origin["epoch"] and selected["content"] != origin["content"],
        "training population did not advance",
    )
    return dict(entry)


class InsufficientWindow(ValueError):
    """The archive has no fresh comparison interval."""


def bounds(start: int, cuts: tuple[int, ...]) -> tuple[int, int]:
    """One predeclared next boundary. Never search subsequent windows for a win."""
    stop = next((c for c in cuts if c > start), None)
    if stop is None or stop - 7 * DAY <= start:
        raise InsufficientWindow("insufficient future data for a fresh comparison")
    return stop - 7 * DAY, stop


def reserve_window(out: Path, key: str, start: int, cuts: tuple[int, ...]) -> int:
    """After a decline or a veto, later proposals cannot re-use those evaluation rows."""
    path = local(out, out / "reviews" / "windows.json")
    record = read(path) if path.is_file() else dict(windows=[])
    windows = record["windows"]
    if windows:
        latest = windows[-1]
        if latest["key"] == key:
            require(
                latest["start"] >= start and bounds(latest["start"], cuts)[1] == latest["stop"],
                "changed evaluation plan",
            )
            return int(latest["start"])
        require(not any(item["key"] == key for item in windows), "superseded comparison")
        start = max(start, latest["stop"])
    _, stop = bounds(start, cuts)
    windows.append(dict(key=key, start=start, stop=stop))
    write(path, record)
    return start


def _evidence(
    out: Path,
    state: Record,
    head: Record,
    bundle: Record,
    revision: Record,
    incident: str | None,
    *,
    frozen_start: int | None = None,
) -> Record:
    from temporal_reference.edges import CUTS, load_edges
    from temporal_reference.training import training_revision

    cuts = (*CUTS[:-1], CUTS[-1] - 7 * DAY)
    current = head["bundle"]
    start = max(head["evidence"]["as_of"], revision["epoch"])
    if frozen_start is None:
        # The recovery reason may be edited. Changing it cannot buy a different holdout.
        key = digest(
            [head["approval"], bundle["training"], bundle["artifact"], incident is not None]
        )
        start = reserve_window(out, key, start, cuts)
    else:
        require(frozen_start >= start, "overlapping historical cohort")
        start = frozen_start
    end, as_of = bounds(start, cuts)
    data = load_edges(SOURCE, train_cutoff=revision["epoch"])
    validate(data)
    require(
        training_revision(data, watch.DATASET, "negative_rating") == revision,
        "training descriptor does not match source",
    )
    cohort = period(data["evaluation"], start, end)
    require(
        cohort and cohort == period(state["evaluation"], start, end), "missing or changed cohort"
    )
    frame = Parity(out / "feast", state["feature_names"]).online(cohort)
    right = scores(load(bundle), frame)
    if incident is not None:
        ev = eligible(cohort, right, as_of)
        ev.update(kind="recovery", incident=incident, n=len(cohort))
    else:
        left = scores(load(current), frame)
        ev = assess(cohort, left, right, as_of)
        ev.update(
            kind="promotion",
            early=assess(cohort, left, right, end),
            incumbent_brier=eligible(cohort, left, as_of)["brier"],
            candidate_brier=eligible(cohort, right, as_of)["brier"],
        )
    ev.update(
        incumbent=digest(current),
        bundle=digest(bundle),
        cohort=digest(cohort),
        after=start,
        through=end,
        revision=revision,
    )
    return ev


def _ticket(
    out: Path, event: Record, *, approve: str | None, decline: str | None
) -> tuple[Record, bool]:
    """Votes name one complete, unexpired proposal. A decline survives ticket expiry."""
    base = local(out, out / "reviews" / digest(event))
    path = local(out, base / "proposal.json")
    closed = local(out, base / "declined.json")
    if closed.exists():
        require(
            approve is None and (decline is None or read(closed)["approval"] == decline),
            "already declined",
        )
        return dict(status="declined", decision=event["evidence"]["decision"]), False
    if approve is not None or decline is not None:
        require(path.is_file(), "review the proposal before voting")
    proposal = bind_window(path, event, datetime.now(UTC))
    key = digest(proposal)
    ev = event["evidence"]
    passed = ev["decision"] == "RECOMMEND"
    if approve is not None or decline is not None:
        require(
            (approve if approve is not None else decline) == key and digest(read(path)) == key,
            "expired or changed proposal",
        )
        require(passed, "policy did not recommend this change")
    else:
        write(path, proposal)
    if decline is not None:
        write(closed, dict(approval=key, at=now()))
        return dict(status="declined", decision=ev["decision"]), False
    if approve is not None:
        return proposal, True
    return dict(
        status="awaiting operator" if passed else "policy blocked",
        approval=key if passed else None,
        proposal=str(path.relative_to(out)),
        issued=proposal["issued"],
        decision=ev["decision"],
        evidence=ev,
    ), False


def preflight_vote(out: Path, key: str, head: Record, incident: str | None, at: str) -> None:
    """An invalid vote must not allocate a window, import a version or alter the proposal."""
    for path in (out / "reviews").glob("*/proposal.json"):
        event = read(local(out, path))
        if digest(event) != key:
            continue
        issued = instant(event.pop("issued"))
        require(
            path.parent.name == digest(event)
            and event["previous"] == head["approval"]
            and event["parent"] == head["epoch"]
            and event["evidence"].get("incident") == incident
            and event["evidence"]["decision"] == "RECOMMEND"
            and issued <= instant(at) < issued + timedelta(hours=1),
            "expired or changed proposal",
        )
        require(not (path.parent / "declined.json").exists(), "already declined")
        return
    raise ValueError("review the proposal before voting")


def _complete(
    home: Path, db: Authority, registry: Any, after_write: Callable[[], None] | None, approval: str
) -> Record:
    db.reconcile(registry, after_write=after_write, expected=approval)
    observation = watch._evaluate(home, now())
    head = db.history()[-1]
    return dict(
        status="confirmed",
        epoch=head["epoch"],
        kind=head["evidence"]["kind"],
        version=head["bundle"]["version"],
        approval=head["approval"],
        artifact=head["bundle"]["artifact"],
        last_upgrade=observation["last_upgrade"],
        next_due=observation["due"],
    )


def review(
    out: Path,
    home: Path,
    *,
    approve: str | None = None,
    decline: str | None = None,
    incident: str | None = None,
    after_write: Callable[[], None] | None = None,
    expected: str | None = None,
) -> Record:
    """Hold the same local lock as offers through the final head check and publication."""
    require(approve is None or decline is None, "choose one vote")
    require(
        expected is None or (approve is None and decline is None and incident is None),
        "background comparison cannot vote or request recovery",
    )
    for value in (approve, decline, expected):
        require(value is None or re.fullmatch("[a-f0-9]{64}", value), "bad digest")
    if incident is not None:
        require(
            incident.strip() == incident and 1 <= len(incident) <= 200 and incident.isprintable(),
            "provide a short incident reference",
        )
    state = load_state(out)
    require(state["owner"] == "operator", "scripted releases cannot enter the operator path")
    require(state.get("track") == "watch/v1", "use a continuing baseline-only operator history")
    with watch.locked(home):
        row = watch.state(home)
        require(
            row["authority"] == str(out)
            and local(out, out / "authority.db").is_file()
            and local(out, out / "registry.db").is_file(),
            "unbound operator history",
        )
        _admit(home, row, now())
        watch.bind_owner(home, row)
        with closing(Authority(out)) as db:
            registry = client(out)
            history = db.history()
            require(
                history and all(e["owner"] == "operator" for e in history), "no operator history"
            )
            head = history[-1]
            active = head["bundle"]
            registry_copy(out, registry, active)
            if approve == head["approval"] and head["evidence"].get("handoff"):
                require(
                    head["evidence"]["handoff"]["enrollment"] == row["enrolled"], "different watch"
                )
                # An exact retry after a committed write need not re-import or refit anything.
                load(active)
                if head["mirror"]:
                    watch._refresh(row, now())
                else:
                    watch._refresh(row, now(), pending=approve)
                    require(
                        head["previous"] == row["approval"]
                        and head["epoch"] == row["generation"] + 1,
                        "stale publication",
                    )
                return _complete(home, db, registry, after_write, str(approve))
            watch._refresh(row, now())
            require(
                row["approval"] == head["approval"] and alias(registry) == active["version"],
                "registry divergence",
            )
            if approve or decline:
                preflight_vote(out, str(approve or decline), head, incident, now())
            binding = dict(
                protocol=PROTOCOL,
                enrollment=row["enrolled"],
                model=watch.MODEL,
                dataset=watch.DATASET,
            )
            if incident is None:
                entry = admission(row, head, now(), vote=approve or decline)
                require(entry.get("comparison", {}).get("status") != "declined", "already declined")
                require(expected is None or not entry.get("comparison"), "already compared")
                require(expected is None or entry["intent"] == expected, "superseded comparison")
                revision = row["available"]
                binding.update({k: entry[k] for k in ("intent", "review", "receipt")})
                bundle = transfer(out, home, registry, entry, revision, active)
            else:
                require(
                    len(history) >= 2 and head["evidence"]["kind"] == "promotion",
                    "no preceding release for recovery",
                )
                bundle = history[-2]["bundle"]
                registry_copy(out, registry, bundle)
                revision = next(r for r in row["revisions"] if r["training"] == bundle["training"])
            require(
                not db.db.execute(
                    "select 1 from denied where version=?", (bundle["version"],)
                ).fetchone(),
                "withdrawn target",
            )
            try:
                ev = _evidence(out, state, head, bundle, revision, incident)
            except InsufficientWindow as exc:
                require(approve is None and decline is None, "hold requires more data")
                hold = dict(
                    status="policy blocked", approval=None, decision="HOLD", reason=str(exc)
                )
                if incident is None:
                    row["candidates"][revision["content"]]["comparison"] = hold
                    write(home / watch.FILE, row)
                    watch._evaluate(home, now())
                return hold
            ev["handoff"] = binding
            event = db.proposal(bundle, ev, "operator")
            require(event["previous"] == head["approval"], "incumbent changed")
            validate_operator_transition(event, active)
            _admit(home, row, now())
            result, commit = _ticket(out, event, approve=approve, decline=decline)
            if not commit:
                if incident is None:
                    candidate = row["candidates"][revision["content"]]
                    candidate["comparison"] = {k: v for k, v in result.items() if k != "evidence"}
                    write(home / watch.FILE, row)
                    watch._evaluate(home, now())
                return result
            require(digest(load_state(out)) == digest(state), "operator state changed")
            require(not (home / "paused").exists(), "paused")
            if incident is None:
                # Publication retries must remain addressable even after a lost acknowledgement.
                require(row["approval"] == event["previous"], "head changed before approval")
                write(home / watch.FILE, row)
            registry_copy(out, registry, bundle)
            _admit(home, row, now())
            db.commit(result, str(approve), registry, load)
            return _complete(home, db, registry, after_write, str(approve))
