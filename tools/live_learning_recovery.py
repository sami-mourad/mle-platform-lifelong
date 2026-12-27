"""Recover synchronous two-process momentum SGD on historical signed ratings."""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import sqlite3
from contextlib import closing, suppress
from multiprocessing import get_context
from multiprocessing.connection import Connection
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from mle_platform.loop.evidence import Record, binary, digest, encode, instant, require
from mle_platform.loop.rating_recovery import CUTOFF
from mle_platform.projects.edge_sign.policy import BOOT

Example = tuple[int, list[float], int]
COPIES = ("primary.db", "mirror.db")
FAULTS = {"staging": 91, "durable": 92, "restoring": 93}
POLICY = dict(threshold=0.1, exploration=0.25, size=128, draw=16, max_age=8)
RANKS = (0, 1)


def prepare(rows: list[Record]) -> list[list[Example]]:
    """Never split equal label arrivals across training steps."""
    arrivals = []
    seen = set()
    for row in rows:
        when = instant(row["label_time"]).timestamp()
        binary(row["label"])
        key = row["case_id"]
        require(
            key not in seen and instant(row["prediction_time"]).timestamp() <= when <= CUTOFF,
            "invalid training history",
        )
        require(
            len(row["vector"]) == 7 and all(math.isfinite(x) for x in row["vector"]),
            "invalid features",
        )
        arrivals.append((when, key, [1.0, *row["vector"]], row["label"]))
        seen.add(key)
    clock = {t: i // 14 for i, t in enumerate(sorted({a[0] for a in arrivals}))}
    shards: list[list[Example]] = [[], []]
    for t, key, x, y in sorted(arrivals):
        shards[int(key.split("/")[0]) % 2].append((clock[t], x, y))
    require(all(shards) and max(clock.values()) >= 5, "short history")
    return shards


def prob(weights: list[float], x: list[float]) -> float:
    z = sum(a * b for a, b in zip(weights, x, strict=True))
    return 1 / (1 + math.exp(-max(-40, min(40, z))))


def initial(rank: int) -> Record:
    return dict(
        rank=rank,
        step=0,
        offset=0,
        rng=random.Random(137 + rank).getstate(),
        replay=[],
        policy=POLICY,
        seen=0,
        draws=0,
        expired=0,
        max_age=0,
    )


def gradient(state: Record, rows: list[Example], step: int, weights: list[float]) -> Record:
    """Policy scores govern admission to a bounded reservoir with expiry."""
    require(step == state["step"], "wrong sampler step")
    rng = random.Random()
    seed = state["rng"]
    rng.setstate((seed[0], tuple(seed[1]), seed[2]))
    policy = state["policy"]
    replay = state["replay"]
    keep = []
    for i, born, propensity in replay:
        require(
            0 <= i < state["offset"] and rows[i][0] == born < step and 0 < propensity <= 1,
            "stale replay state",
        )
        if step - born <= policy["max_age"]:
            keep.append([i, born, propensity])
        else:
            state["expired"] += 1
    state["replay"] = keep
    if len(keep) < len(replay):
        state["seen"] = len(keep)
    sample = rng.sample(keep, min(len(keep), policy["draw"]))
    indices = []
    for i, born, _ in sample:
        state["draws"] += 1
        state["max_age"] = max(state["max_age"], step - born)
        indices.append(i)
    i = state["offset"]
    require(i == len(rows) or rows[i][0] >= step, "skipped arrival")
    while i < len(rows) and rows[i][0] == step:
        indices.append(i)
        chance = 1.0 if prob(weights, rows[i][1]) >= policy["threshold"] else policy["exploration"]
        if rng.random() < chance:
            state["seen"] += 1
            slot = len(keep) if len(keep) < policy["size"] else rng.randrange(state["seen"])
            if slot < policy["size"]:
                item = [i, step, chance]
                if slot == len(keep):
                    keep.append(item)
                else:
                    keep[slot] = item
        i += 1
    state.update(offset=i, step=step + 1, rng=rng.getstate())
    grad = [0.0] * len(weights)
    for j in indices:
        _, x, y = rows[j]
        error = prob(weights, x) - y
        for k, value in enumerate(x):
            grad[k] += error * value
    return dict(rank=state["rank"], step=step, grad=grad, n=len(indices), offset=i)


def lease(root: Path) -> int:
    with closing(sqlite3.connect(root / "ledger.db")) as db, db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS fence(id INTEGER PRIMARY KEY, token INTEGER);
        INSERT OR IGNORE INTO fence VALUES(1,0);
        CREATE TABLE IF NOT EXISTS cuts(epoch INTEGER PRIMARY KEY,token INTEGER,inventory TEXT);
        """)
        db.execute("UPDATE fence SET token=token+1 WHERE id=1")
        return int(db.execute("SELECT token FROM fence").fetchone()[0])


def stage(root: Path, token: int, epoch: int, model: Record, state: Record, fault: str) -> str:
    payload = dict(token=token, epoch=epoch, model=model, state=state)
    for name in COPIES:
        with closing(sqlite3.connect(root / name)) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute(
                "CREATE TABLE IF NOT EXISTS parts(token INTEGER,epoch INTEGER,rank INTEGER,payload BLOB,PRIMARY KEY(token,epoch,rank))"
            )
            db.execute(
                "INSERT INTO parts VALUES(?,?,?,?)", (token, epoch, state["rank"], encode(payload))
            )
        if fault == "staging" and state["rank"] == 1:
            os._exit(FAULTS[fault])
    return digest(payload)


def inventory(path: Path, token: int, epoch: int, expected: list[str], source: str) -> list[Record]:
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        rows = db.execute(
            "SELECT rank,payload FROM parts WHERE token=? AND epoch=? ORDER BY rank", (token, epoch)
        ).fetchall()
    require([r[0] for r in rows] == list(RANKS), "incomplete ranks")
    parts = [json.loads(row[1]) for row in rows]
    require([digest(p) for p in parts] == expected, "corrupt rank")
    model = parts[0]["model"]
    require(model["source"] == source, "changed history")
    for rank, p in enumerate(parts):
        require(
            p["token"] == token
            and p["epoch"] == epoch
            and p["model"] == model
            and p["state"]["step"] == model["step"]
            and p["state"]["offset"] == model["offsets"][rank]
            and p["state"]["rank"] == rank
            and p["state"]["policy"] == POLICY,
            "mixed cut",
        )
    return parts


def publish(root: Path, token: int, epoch: int, expected: list[str], source: str) -> None:
    with closing(sqlite3.connect(root / "ledger.db")) as db, db:
        db.execute("PRAGMA synchronous=FULL")
        db.execute("BEGIN IMMEDIATE")
        require(db.execute("SELECT token FROM fence").fetchone() == (token,), "fenced")
        require(
            db.execute("SELECT coalesce(max(epoch),0) FROM cuts").fetchone() == (epoch - 1,),
            "wrong parent",
        )
        for name in COPIES:
            inventory(root / name, token, epoch, expected, source)
        db.execute("INSERT INTO cuts VALUES(?,?,?)", (epoch, token, json.dumps(expected)))


def restore(root: Path, source: str, floor: int) -> tuple[Record, list[Record], str]:
    with closing(
        sqlite3.connect((root / "ledger.db").resolve().as_uri() + "?mode=ro", uri=True)
    ) as db:
        head = db.execute(
            "SELECT epoch,token,inventory FROM cuts ORDER BY epoch DESC LIMIT 1"
        ).fetchone()
    require(head and head[0] >= floor, "stale ledger")
    epoch, token, expected = head
    for name in COPIES:
        try:
            parts = inventory(root / name, token, epoch, json.loads(expected), source)
        except (ValueError, TypeError, KeyError, sqlite3.Error):
            continue
        return parts[0]["model"], [p["state"] for p in parts], name
    raise ValueError("no complete copy")


def worker(
    pipe: Connection, rows: list[Example], state: Record, root: Path, token: int, fault: str
) -> None:
    with pipe:
        seed = state["rng"]
        rng = random.Random()
        rng.setstate((seed[0], tuple(seed[1]), seed[2]))
        state["rng"] = rng.getstate()
        if fault == "restoring" and state["rank"] == 1:
            os._exit(FAULTS[fault])
        pipe.send(state["rank"])
        while True:
            cmd, args = pipe.recv()
            if cmd == "stop":
                return
            if cmd == "step":
                pipe.send(gradient(state, rows, *args))
            elif cmd == "stage":
                pipe.send(
                    stage(root, token, args[0], args[1], state, fault if args[0] == 2 else "")
                )
            elif cmd == "durable" and state["rank"] == 1:
                os._exit(FAULTS["durable"])
            elif cmd == "state":
                pipe.send(state)
            else:
                raise RuntimeError("unknown worker command")


def receive(pipe: Connection) -> object:
    require(pipe.poll(20), "worker timeout")
    return pipe.recv()


def attempt(
    root: Path, shards: list[list[Example]], model: Record, states: list[Record], fault: str = ""
) -> Record:
    ctx = get_context("spawn")
    token = lease(root)
    pipes = []
    children = []
    total = 1 + max(shard[-1][0] for shard in shards)
    cuts = {total // 3: 1, 2 * total // 3: 2}
    checkpoint = 0
    offsets = [s["offset"] for s in states]
    start = model["step"]
    require(
        offsets == model["offsets"] == [sum(e[0] < start for e in shard) for shard in shards],
        "wrong stream offset",
    )
    try:
        for rows, state in zip(shards, states, strict=True):
            pipe, other = ctx.Pipe()
            child = ctx.Process(target=worker, args=(other, rows, state, root, token, fault))
            child.start()
            other.close()
            pipes.append(pipe)
            children.append(child)
        require([receive(p) for p in pipes] == list(RANKS), "bad join")
        for step in range(start, total):
            for p in pipes:
                p.send(("step", (step, model["weights"])))
            replies: list[Record] = []
            for rank, p in enumerate(pipes):
                response = receive(p)
                if not isinstance(response, dict) or (response["rank"], response["step"]) != (
                    rank,
                    step,
                ):
                    raise ValueError("stale worker")
                replies.append(response)
            offsets = [r["offset"] for r in replies]
            size = sum(r["n"] for r in replies)
            require(size > 0, "empty update")
            for k, v in enumerate(model["velocity"]):
                grad = sum(r["grad"][k] for r in replies) / size
                model["velocity"][k] = model["momentum"] * v + grad
                model["weights"][k] -= model["rate"] * model["velocity"][k]
            model.update(step=step + 1, offsets=offsets)
            if step + 1 in cuts and fault in ("staging", "durable", "prepare"):
                epoch = cuts[step + 1]
                receipts = []
                for p in pipes:
                    p.send(("stage", (epoch, model)))
                    receipts.append(str(receive(p)))
                publish(root, token, epoch, receipts, model["source"])
                checkpoint = epoch
                if epoch == 2:
                    if fault == "prepare":
                        return dict(epoch=epoch)
                    pipes[1].send(("durable", ()))
                    receive(pipes[1])
        for p in pipes:
            p.send(("state", ()))
        final = [receive(p) for p in pipes]
        require(offsets == [len(s) for s in shards], "incomplete stream")
        return dict(model=model, states=final, steps=total - start)
    except EOFError:
        children[1].join(5)
        require(
            fault in FAULTS and children[1].exitcode == FAULTS[fault], "unexpected rank failure"
        )
        return dict(worker_exit=FAULTS[fault], committed=checkpoint, offsets=offsets, token=token)
    finally:
        for pipe, child in zip(pipes, children, strict=True):
            if child.is_alive():
                with suppress(OSError):
                    pipe.send(("stop", ()))
            pipe.close()
            child.join(5)
            if child.is_alive():
                child.kill()
                child.join()
            child.close()


def controls(root: Path, source: str, token: int) -> Record:
    """Damage only the disposable drill. Never combine ranks across replicas."""
    lease(root)
    try:
        publish(root, token, 3, [], source)
    except ValueError as exc:
        require(str(exc) == "fenced", "unexpected fence error")
    else:
        raise RuntimeError("stale writer accepted")
    with closing(sqlite3.connect(root / COPIES[0])) as db, db:
        db.execute(
            "UPDATE parts SET payload=(SELECT payload FROM parts WHERE epoch=1 AND rank=1) WHERE epoch=2 AND rank=1"
        )
    _, _, selected = restore(root, source, 2)
    require(selected == COPIES[1], "bad primary accepted")
    with closing(sqlite3.connect(root / COPIES[1])) as db, db:
        db.execute("DELETE FROM parts WHERE epoch=2 AND rank=0")
    try:
        restore(root, source, 2)
    except ValueError as exc:
        require(str(exc) == "no complete copy", "unexpected failure")
    else:
        raise RuntimeError("combined incomplete copies")
    return dict(stale_writer="denied", mixed_primary="mirror", complementary_damage="denied")


def run(root: Path, train: list[Record], validation: list[Record]) -> Record:
    shards = prepare(train)
    source = digest([train, POLICY, "signed-momentum/v1"])

    def fresh() -> Record:
        return dict(
            weights=[0.0] * 8,
            velocity=[0.0] * 8,
            offsets=[0, 0],
            step=0,
            source=source,
            momentum=0.8,
            rate=0.04,
        )

    def begin(folder: Path, fault: str) -> Record:
        folder.mkdir()
        return attempt(folder, shards, fresh(), [initial(r) for r in RANKS], fault)

    def score(model: Record) -> list[float]:
        return [prob(model["weights"], [1.0, *r["vector"]]) for r in validation]

    start = perf_counter()
    reference = begin(root / "reference", "")
    baseline_ms = (perf_counter() - start) * 1000
    fingerprint = digest([reference["model"], reference["states"]])
    predictions = score(reference["model"])
    require(predictions and any(p != 0.5 for p in predictions), "no learning")
    trials = {}
    for phase in FAULTS:
        folder = root / phase
        start = perf_counter()
        if phase == "restoring":
            begin(folder, "prepare")
            model, states, _ = restore(folder, source, 2)
            failed = attempt(folder, shards, model, states, phase)
        else:
            failed = begin(folder, phase)
        recovery = perf_counter()
        require(failed["worker_exit"] == FAULTS[phase], "fault not reached")
        floor = 1 if phase == "staging" else 2
        model, states, copy = restore(folder, source, floor)
        redone = sum(failed["offsets"]) - sum(s["offset"] for s in states)
        resumed = attempt(folder, shards, model, states)
        elapsed = (perf_counter() - recovery) * 1000
        require(
            digest([resumed["model"], resumed["states"]]) == fingerprint
            and score(resumed["model"]) == predictions,
            "divergent recovery",
        )
        trials[phase] = dict(
            exit_code=failed["worker_exit"],
            epoch=floor,
            copy=copy,
            to_failure_ms=1000 * (recovery - start),
            recovery_through_finish_ms=elapsed,
            remaining_updates=resumed["steps"],
            reprocessed_arrivals=redone,
            remaining_arrivals=len(train) - sum(s["offset"] for s in states),
            replay_draws=sum(s["draws"] for s in resumed["states"])
            - sum(s["draws"] for s in states),
            stale_evictions=sum(s["expired"] for s in resumed["states"])
            - sum(s["expired"] for s in states),
            exact_final_state=True,
            exact_predictions=True,
        )
    checks = controls(root / "restoring", source, failed["token"])
    return dict(
        study="signed-momentum/v1",
        scope="two CPU processes sharing one host, two database files and one ledger",
        source=source,
        training_rows=len(train),
        rank_rows=[len(s) for s in shards],
        held_out=len(validation),
        state_digest=fingerprint,
        prediction_digest=digest(predictions),
        updates=reference["steps"],
        baseline_ms=baseline_ms,
        policy=POLICY,
        replay_draws=sum(s["draws"] for s in reference["states"]),
        expired=sum(s["expired"] for s in reference["states"]),
        max_sample_age=max(s["max_age"] for s in reference["states"]),
        trials=trials,
        controls=checks,
    )


def main() -> None:
    from temporal_reference.edges import load_edges

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    snapshot = load_edges(args.archive, train_cutoff=CUTOFF, evaluation_cutoff=BOOT)
    with TemporaryDirectory() as directory:
        report = run(Path(directory), snapshot["train"], snapshot["evaluation"])
    print(json.dumps(report, sort_keys=True, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
