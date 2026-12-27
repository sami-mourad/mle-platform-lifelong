"""One short-lived, serial loopback service to exercise exposure bounds on historical requests."""

from __future__ import annotations

import json
import math
import secrets
import time
from collections import defaultdict
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from typing import Any

import pandas as pd

from mle_platform.loop.evidence import Record, digest, encode, require
from mle_platform.loop.exposure import Allocation, Trial

from .authority import Authority
from .lab_handoff import CAP, TENANT
from .policy import END, REVIEW, finish, keyed, period
from .registry import load, scores

CANARY = "sign-canary-v1"
EXPERIMENT = "sign-ab-v1"
DOMAIN = "edge_sign_v1"
TARGET = "negative_rating"
RATE = 1000
MAX_REVERT_MS = 5000


def assigned(name: str, unit: str, basis_points: int) -> bool:
    return int(digest([TENANT, name, unit])[:16], 16) * 10000 // (1 << 64) < basis_points


def diagnostics(cases: list[str], name: str, basis_points: int) -> Record:
    assignments: dict[str, bool] = {}
    targets: dict[str, set[bool]] = defaultdict(set)
    for case in cases:
        unit, target = case.split("/")
        arm = assigned(name, unit, basis_points)
        require(assignments.setdefault(unit, arm) == arm, "unstable assignment")
        targets[target].add(arm)
    p = basis_points / 10000
    n = len(assignments)
    require(n > 0 and 0 < p < 1, "invalid assignment test")
    treated = sum(assignments.values())
    z = (treated - n * p) / math.sqrt(n * p * (1 - p))
    shared = sum(len(arms) > 1 for arms in targets.values())
    return dict(
        units=n,
        treated_units=treated,
        z=z,
        ratio_alarm=abs(z) > 3,
        shared_targets=shared,
        assignment_digest=digest(assignments),
    )


def preflight(state: Record, rows: list[Record], model: str) -> Record:
    cases = [r["case_id"] for r in rows]
    plan = diagnostics(cases, CANARY, RATE)
    require(
        plan == diagnostics(list(reversed(cases)), CANARY, RATE) and not plan["ratio_alarm"],
        "unstable or imbalanced canary",
    )
    trial = randomized(model, len(cases))
    ab = diagnostics(cases, trial.name, trial.basis_points)
    stop = (
        "shared targets"
        if ab["shared_targets"]
        else "ratio alarm"
        if ab["ratio_alarm"]
        else "manual review"
    )
    cohort = period(state["evaluation"], REVIEW, END)
    require(
        len(set(cases)) == len(cases)
        and set(cases) == {r["case_id"] for r in cohort}
        and len(cohort) == len(cases),
        "cohort mismatch",
    )
    roster = {r["case_id"]: r for r in cohort}
    for observation in rows:
        frozen = roster[observation["case_id"]]
        require(
            observation["feature_time"] == frozen["prediction_time"]
            and observation["vector"] == frozen["vector"],
            "changed case vector or clock",
        )
    final = finish(cohort, state["outcomes"])
    require(
        all(r["label"] in (0, 1) for r in final) and finish(final, state["outcomes"]) == final,
        "late feedback incomplete",
    )
    return dict(
        canary=plan,
        randomized_protocol=digest(vars(trial)),
        randomized_assignment=ab,
        randomized_status=stop,
        randomized_exposures=0,
        observations=len(cases),
        pending_at_horizon=sum(r["label"] is None for r in cohort),
        known_at_followup=len(final),
        outcomes_digest=digest(final),
    )


def randomized(model: str, count: int) -> Trial:
    return Trial(
        EXPERIMENT,
        TENANT,
        model,
        "ab",
        5000,
        count,
        "2017-01-01T00:00:00Z",
        "veto shared targets or absolute source z over 3",
        "source-allocation-v1",
    )


def verify_paused(allocation: Allocation, row: Record) -> None:
    try:
        allocation.record(
            tenant=TENANT,
            unit=row["case_id"].split("/")[0],
            request="after-stop",
            now=row["feature_time"],
            observed=None,
        )
    except ValueError as error:
        if str(error) != "allocation paused":
            raise
    else:
        raise RuntimeError("new assignment accepted after stop")


class Rehearsal:
    """Only the foreground server thread calls score. All unknown routes fail closed."""

    def __init__(self, active: Path, rows: list[Record], bundles: list[Record]) -> None:
        self.active = active
        self.rows = rows
        self.secret = secrets.token_urlsafe()
        self.bundles = bundles
        self.models: list[Any] = []
        self.stop: Record | None = None
        self.stopped_at = 0.0
        self.count = 0
        self.responses: dict[int, Record] = {}
        self.fallback = False
        self.allocation = active / "assignment.db"

    def register(self, checks: Record) -> None:
        trial = randomized(self.bundles[1]["artifact"], len(self.rows))
        require(digest(vars(trial)) == checks["randomized_protocol"], "changed protocol")
        with closing(Allocation(self.allocation, trial)) as allocation:
            allocation.stop(checks["randomized_status"])
            verify_paused(allocation, self.rows[0])

    def trial(self) -> Trial:
        if self.fallback:
            return Trial(
                "sign-revert-v1",
                TENANT,
                self.bundles[0]["artifact"],
                "blue-green",
                10000,
                len(self.rows),
                "2017-01-01T00:00:00Z",
                "end of rehearsal",
            )
        return Trial(
            CANARY,
            TENANT,
            self.bundles[1]["artifact"],
            "canary",
            RATE,
            CAP,
            "2017-01-01T00:00:00Z",
            "exposure cap",
        )

    def prepare(self) -> None:
        with closing(Authority(self.active)) as journal:
            history = journal.history()
        require(
            [e["bundle"] for e in history] == self.bundles and all(e["mirror"] for e in history),
            "unexpected canary head",
        )
        for bundle in self.bundles:
            contract = bundle["contract"]
            require(
                contract["schema"] == DOMAIN and contract["target"] == TARGET, "incompatible model"
            )
            self.models.append(load(bundle))

    def shadow(self, expected: str) -> Record:
        """Both pinned handles score the full roster, with no treatment requests."""
        self.prepare()
        data = pd.DataFrame(
            [r["vector"] for r in self.rows], columns=self.bundles[0]["contract"]["features"]
        )
        a, b = (scores(model, data) for model in self.models)
        matched = digest([keyed(self.rows, a), keyed(self.rows, b)])
        require(
            matched == expected
            and all(
                math.isclose(p, r["score"], abs_tol=1e-12, rel_tol=0)
                for p, r in zip(b, self.rows, strict=True)
            ),
            "shadow score mismatch",
        )
        return dict(pairs=len(b), score_digest=matched, treatment_requests=self.count)

    def score(self, i: int) -> tuple[int, Record]:
        if i < 0 or i >= len(self.rows):
            return 404, {}
        if self.stop and not self.fallback:
            return 409, {}
        if not self.fallback and i in self.responses:
            return 200, self.responses[i]
        row = self.rows[i]
        unit = row["case_id"].split("/")[0]
        challenger = not self.fallback and assigned(CANARY, unit, RATE)
        epoch = 3 if self.fallback else 2 if challenger else 1
        index = int(challenger)
        bundle = self.bundles[index]
        with closing(Authority(self.active)) as db:
            history = db.history()
            require(
                len(history) == (3 if self.fallback else 2)
                and history[-1]["mirror"]
                and history[epoch - 1]["bundle"] == bundle,
                "head changed",
            )
            values = pd.DataFrame([row["vector"]], columns=bundle["contract"]["features"])
            p = scores(self.models[index], values)[0]
            threshold = history[epoch - 1]["evidence"]["policy"]["threshold"]
            receipt = dict(
                attempt=f"loopback-{epoch}-{i}",
                epoch=epoch,
                bundle=digest(bundle),
                case_id=row["case_id"],
                vector=row["vector"],
                feature_time=row["feature_time"],
                score=p,
                refer=p >= threshold,
                artifact=bundle["artifact"],
            )
            # Independently enforce the cap and the exact observed treatment model.
            # A failure aborts this disposable run without releasing the HTTP response.
            with closing(Allocation(self.allocation, self.trial())) as allocation:
                arm = allocation.record(
                    tenant=TENANT,
                    unit=unit,
                    request=receipt["attempt"],
                    now=row["feature_time"],
                    observed=bundle["artifact"] if challenger or self.fallback else None,
                )
                require(
                    arm == ("treatment" if challenger or self.fallback else "control"), "wrong arm"
                )
            db.record([receipt])
        response = dict(epoch=epoch, artifact=bundle["artifact"], score=p, receipt=digest(receipt))
        if not self.fallback:
            self.responses[i] = response
        if challenger:
            self.count += 1
            if self.count == CAP:
                self.stopped_at = time.perf_counter()
                with closing(Allocation(self.allocation, self.trial())) as allocation:
                    allocation.stop("exposure cap")
                self.stop = dict(
                    reason="exposure cap", exposures=self.count, trigger=response["receipt"]
                )
        return 200, response

    def route(self, headers: Any, path: str) -> tuple[int, Record]:
        for name in ("Authorization", "X-Tenant", "X-Domain", "X-Target"):
            if hasattr(headers, "get_all") and len(headers.get_all(name, [])) != 1:
                return 403, {}
        if (
            headers.get("Authorization") != "Bearer " + self.secret
            or headers.get("X-Tenant") != TENANT
            or headers.get("X-Domain") != DOMAIN
            or headers.get("X-Target") != TARGET
        ):
            return 403, {}
        value = path.removeprefix("/score/")
        if (
            not path.startswith("/score/")
            or len(value) > 8
            or not value.isascii()
            or not value.isdigit()
        ):
            return 404, {}
        return self.score(int(value))


@contextmanager
def endpoint(deployment: Rehearsal) -> Iterator[Callable[..., tuple[int, Record]]]:
    class Handler(BaseHTTPRequestHandler):
        def setup(self) -> None:
            super().setup()
            self.connection.settimeout(3)

        def log_message(self, format: str, *args: Any) -> None:
            pass

        def do_POST(self) -> None:
            try:
                status, response = deployment.route(self.headers, self.path)
            except Exception:
                status, response = 503, {}
            data = encode(response)
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    def call(index: int, **override: str) -> tuple[int, Record]:
        headers = {
            "Authorization": "Bearer " + deployment.secret,
            "X-Tenant": TENANT,
            "X-Domain": DOMAIN,
            "X-Target": TARGET,
        }
        with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=10)) as conn:
            conn.request("POST", f"/score/{index}", headers=headers | override)
            result = conn.getresponse()
            return result.status, json.loads(result.read())

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            yield call
        finally:
            server.shutdown()
            thread.join(timeout=5)
            require(not thread.is_alive(), "server failed to close")


def traffic(service: Rehearsal, call: Callable[..., tuple[int, Record]], protocol: str) -> Record:
    for name in ("Authorization", "X-Tenant", "X-Domain", "X-Target"):
        require(call(0, **{name: "wrong"}) == (403, {}), "unexpected access")
    require(call(len(service.rows)) == (404, {}), "unknown case")
    a, b = service.bundles
    actions = []
    for i, row in enumerate(service.rows):
        status, answer = call(i)
        require(status == 200, "request failed")
        if i == 0:
            require(call(i) == (status, answer), "changed retry")
        candidate = assigned(CANARY, row["case_id"].split("/")[0], RATE)
        require(
            answer["artifact"] == (b if candidate else a)["artifact"]
            and answer["epoch"] == (2 if candidate else 1),
            "wrong model",
        )
        if candidate:
            require(
                math.isclose(answer["score"], row["score"], rel_tol=0, abs_tol=1e-12),
                "historical challenger mismatch",
            )
        actions.append(answer)
        if service.stop:
            break
    require(
        service.stop is not None and sum(r["epoch"] == 2 for r in actions) == CAP, "cap not reached"
    )
    next_treated = next(
        i
        for i in range(len(actions), len(service.rows))
        if assigned(CANARY, service.rows[i]["case_id"].split("/")[0], RATE)
    )
    require(call(next_treated) == (409, {}) and call(0) == (409, {}), "admission after stop")
    with closing(Allocation(service.allocation, service.trial())) as allocation:
        verify_paused(allocation, service.rows[next_treated])
        mapping = allocation.db.execute(
            "SELECT request,unit,arm,observed FROM receipt WHERE name=? ORDER BY request",
            (CANARY,),
        ).fetchall()
    with closing(Authority(service.active)) as journal:
        recorded = journal.receipts()
    require(
        len(recorded) == len(actions)
        and {digest(r) for r in recorded} == {r["receipt"] for r in actions},
        "HTTP receipts mismatch",
    )
    require(
        mapping
        == sorted(
            (
                r["attempt"],
                r["case_id"].split("/")[0],
                "treatment" if r["epoch"] == 2 else "control",
                r["artifact"] if r["epoch"] == 2 else None,
            )
            for r in recorded
        ),
        "assignment receipts mismatch",
    )
    return dict(
        allocation_digest=digest(mapping),
        protocol=protocol,
        requests=len(actions),
        exposures=CAP,
        tenant=TENANT,
        observed=b["artifact"],
        control=a["artifact"],
        stop=service.stop,
        trace=digest(actions),
        wrong_tenant=403,
        wrong_target=403,
        wrong_domain=403,
        wrong_token=403,
        ninth=409,
        post_stop=409,
        retry="idempotent",
    )
