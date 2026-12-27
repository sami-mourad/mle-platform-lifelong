"""One loopback HTTP admission, including a negative control, then a cold verifier."""

from __future__ import annotations

import json
import socket
import threading
from http.client import HTTPConnection
from pathlib import Path
from time import monotonic, sleep

import uvicorn

from mle_platform.loop.evidence import Record, require

from .serving import application, load_state, verify


def probe(directory: Path) -> Record:
    state = load_state(directory)
    case = state["evaluation"][-1]["case_id"]
    continuing = state.get("track") == "watch/v1"
    app = application(directory, probe_id=None if continuing else "recovery-probe")
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False, workers=1))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        worker = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        worker.start()
        try:
            deadline = monotonic() + 20
            while not server.started and worker.is_alive() and monotonic() < deadline:
                sleep(0.05)
            require(server.started, "HTTP service unavailable")

            def call(method: str, path: str, status: int) -> Record:
                conn = HTTPConnection("127.0.0.1", port, timeout=60)
                try:
                    conn.request(method, path)
                    response = conn.getresponse()
                    require(response.status == status, f"unexpected HTTP {response.status}")
                    payload: Record = json.loads(response.read())
                    return payload
                finally:
                    conn.close()

            health = call("GET", "/health", 200)
            require(
                (continuing or health["epoch"] == 3) and health["alias_confirmed"], "wrong release"
            )
            if continuing:
                call("POST", "/predict/" + state["evaluation"][0]["case_id"], 409)
            call("POST", "/predict/9999999/9999999", 404)
            live = call("POST", "/predict/" + case, 200)
            require(live["epoch"] == health["epoch"] and live["case_id"] == case, "wrong response")
        finally:
            server.should_exit = True
            worker.join(15)
        require(not worker.is_alive(), "HTTP did not stop")
    report = dict(health=health, model=live["artifact"], unknown=404, verified=verify(directory))
    if continuing:
        require(report["verified"]["active"] == live["artifact"], "wrong active bytes")
        report["historical_case"] = 409
    return report
