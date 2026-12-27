"""Locust with one persistent HTTP session per greenlet and a fixed request count."""

from __future__ import annotations

import json
import os
import sys
import time
from importlib import import_module
from importlib.metadata import version
from pathlib import Path
from typing import Any


def run(port: int, count: int, reference: dict[str, Any]) -> dict[str, Any]:
    env = import_module("locust.env").Environment()
    sessions = import_module("locust.clients")
    gevent = import_module("gevent")
    rows: list[dict[str, Any]] = []
    start = 0

    def record(
        response_time: float, context: dict[str, Any], response: Any, exception: Any, **_: Any
    ) -> None:
        rows.append(
            dict(
                **context,
                http_ms=response_time,
                status=response.status_code,
                error=exception is not None,
            )
        )

    env.events.request.add_listener(record)
    base = f"http://127.0.0.1:{port}"
    expected = reference["probabilities"]

    def user(index: int, users: int) -> None:
        with sessions.HttpSession(base, env.events.request, user=None) as client:
            client.trust_env = False
            for i in range(index, count, users):
                entity = i % len(expected)
                context = dict(user=index, i=i, start_ns=time.perf_counter_ns() - start)
                with client.post(
                    "/predict",
                    json={"entity_id": entity},
                    catch_response=True,
                    context=context,
                    allow_redirects=False,
                    timeout=12,
                ) as response:
                    try:
                        result = response.json()
                        if not (
                            response.status_code == 200
                            and result["status"] == "scored"
                            and result["release"] == reference["release"]
                            and result["entity"] == entity
                            and abs(result["p"] - expected[entity]) <= 1e-12
                            and result["decision"] is (expected[entity] >= 0.5)
                            and result["redis_ns"] > 0
                        ):
                            raise ValueError("unexpected prediction")
                        context.update(id=result["id"], redis_ns=result["redis_ns"])
                    except (KeyError, ValueError, TypeError):
                        response.failure("invalid response or reference mismatch")

    rounds = []
    for users in (1, 8, 24, 24, 8, 1):
        rows = []
        start = time.perf_counter_ns()
        gevent.joinall([gevent.spawn(user, i, users) for i in range(users)], raise_error=True)
        elapsed = time.perf_counter_ns() - start
        rounds.append(dict(users=users, ns=elapsed, rows=rows))
    return {"locust": version("locust"), "gevent": version("gevent"), "rounds": rounds}


if __name__ == "__main__":
    # Each greenlet owns its HTTP session. Leave logging's shutdown locks native.
    import_module("gevent.monkey").patch_all(thread=False)
    os.environ["LOCUST_SKIP_MONKEY_PATCH"] = "1"
    import_module("locust")
    _, port, count = sys.argv
    n = int(count)
    if not 120 <= n <= 12000 or n % 24:
        raise SystemExit("Expected a multiple of 24 in [120,12000]")
    report = run(int(port), n, json.loads(Path("reference.json").read_bytes()))
    Path("events.json").write_text(json.dumps(report, allow_nan=False))
