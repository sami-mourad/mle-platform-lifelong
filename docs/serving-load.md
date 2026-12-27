# Measure a single SynthAML scoring service

A real BentoML HTTP worker scores synthetic alerts using Redis. Each request follows the platform's [serving application](../src/mle_platform/projects/synthaml/serving.py). The experiment keeps private model, feature and receipt stores. The installed scheduler and release decisions are outside its scope.

## Run from the Lifelong checkout

Use a trusted local Linux or WSL2 host with Docker on `/var/run/docker.sock`, Python 3.12 or 3.13, the companion Temporal checkout, and the Python SDK environment. With a fresh SDK environment, install `python -m pip install -e '.[dev,synthaml-sdk]' redis==6.4.0`. Keep the load client in a separate virtual environment. The server training adapter imports Temporal from the adjacent repository. Supply `--temporal PATH` for a different layout.

```bash
set -eu
scratch=$(mktemp -d)
python -m venv "$scratch/client"
"$scratch/client/bin/python" -m pip install --only-binary=:all: locust==2.42.6
image=redis@sha256:6ab0b6e7381779332f97b8ca76193e45b0756f38d4c0dcda72dbb3c32061ab99
docker --host unix:///var/run/docker.sock image inspect "$image" >/dev/null 2>&1 ||
  docker --host unix:///var/run/docker.sock pull "$image"
out="$scratch/result"
PYTHONPATH=src python -B tools/serving_load.py "$out" --client "$scratch/client/bin/python"
cat "$out/summary.json"
echo "$out"
```

Always choose a new output directory. The driver requires the cached image by digest and rejects an existing output directory. It starts an unprivileged disposable Redis container and binds both services to loopback on ephemeral ports. The Redis seed account can write alert keys. The HTTP worker's Redis account can only read alert keys. An attempted write with that identity must fail. The driver tears down the services on normal exit and handled exceptions. No cloud identity is needed.

## What the numbers include

1. Temporal fits the project classifier on the existing 80-row synthetic training fixture using its chronological split and label maturity rules. The driver creates a private MLflow version and release manifest. The worker imports that exact version into BentoML. A direct sklearn call on the MLflow model supplies the reference probabilities for 240 separate synthetic feature vectors. This exercises real software with generated values. It makes no estimate of classifier quality.
2. Each request names one alert. The service reads the current manifest and performs one Redis GET. It validates the entity, service, schema, feature values and timestamps. The benchmark fixes the evaluation and admission clocks to the same historical instant and enforces a five-minute age bound. It applies the release threshold and requires a durable prediction log append before returning a score.
3. Before timing, 24 scores warm the worker. Five other requests must produce a durable manual referral without a score. These cover an absent key, a missing feature, an older snapshot, a future snapshot and an obsolete schema.
4. Locust's HTTP sessions run in separate greenlets with no think time. Six rounds use 1, 8, 24, 24, 8 and 1 sessions in that order. Each round starts fresh sessions and submits 1,200 calls by default, five per entity. A session waits for each response before sending its next request. Ramp and drain are included. Use `--per-round 120` for a wiring check only.
5. Any HTTP error, unexpected referral, decision mismatch, prediction differing from the reference by more than 1e-12, missing request, lost or duplicated receipt, or wrong Redis GET count fails the run. Peak overlap must reach the requested session count. The driver emits the summary only after checking these conditions.

**HTTP latency** uses Locust's unrounded client response time. It includes local transport, server waiting, manifest lookup, Redis, validation, the model, durable evidence and response transfer. **Redis GET latency** is measured separately at the Python worker around the client's read. It includes scheduling and client connection handling. Percentiles use nearest rank within each round. Throughput is successful requests divided by monotonic elapsed time for that entire round. Overlap counts client request intervals, including queued work. The single BentoML worker uses eight threads.

Load generation, serving and Docker share one machine. The closed-loop workload slows down when responses get slower. A growing independent arrival queue, production network, cross-host latency, cold startup, Feast materialization and sustained service objectives remain unmeasured.

## WSL2 observations on 27 December 2026

Python 3.13.14, BentoML 1.4.39, Redis 7.4.9, MLflow 3.14.0 and Locust 2.42.6 ran on the same x86-64 host. The process could schedule on 16 logical CPUs. The training cutoff admitted 58 rows. Each recorded round had 1,200 requests. All 7,200 scores matched the reference. The Redis server counted 7,200 measured GETs. The driver matched all 7,229 durable receipts, including warmup and referrals.

| Round | Sessions | Requests/s | HTTP p50 ms | p95 | p99 | Redis GET p50 ms | p95 | p99 |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 1 | 116.4 | 7.98 | 11.80 | 15.50 | 0.49 | 0.77 | 0.98 |
| 2 | 8 | 192.6 | 39.34 | 62.24 | 75.14 | 4.45 | 11.52 | 17.13 |
| 3 | 24 | 189.6 | 117.83 | 180.65 | 303.00 | 4.67 | 12.14 | 15.10 |
| 4 | 24 | 209.1 | 108.60 | 163.56 | 213.77 | 4.18 | 10.31 | 13.36 |
| 5 | 8 | 216.0 | 35.54 | 52.25 | 67.88 | 3.86 | 10.14 | 13.70 |
| 6 | 1 | 147.4 | 6.36 | 9.43 | 11.12 | 0.39 | 0.61 | 0.82 |

At 24 sessions, HTTP p95 exceeded 160 ms in both rounds. Throughput stayed in the same range as eight sessions, where both p95 values stayed below 63 ms. This suggests starting a capacity investigation at eight sessions on this host. Two short rounds per level cannot establish a stable limit or identify the bottleneck. Timing includes any competing work on the machine.

## Rerun after adding the release read lock

A second 7,200-request run used the same six rounds and validated 7,229 durable records again. The service checks for a pending alias update while holding a shared lock during manifest admission. Host activity differed between runs. Differences in timings cannot be attributed to the lock alone.

| Round | Sessions | Requests/s | HTTP p50 ms | p95 | p99 | Redis GET p50 ms | p95 | p99 |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 1 | 123.1 | 7.29 | 13.27 | 18.64 | 0.44 | 0.91 | 1.34 |
| 2 | 8 | 171.2 | 45.19 | 65.66 | 76.94 | 4.26 | 11.72 | 15.46 |
| 3 | 24 | 171.2 | 133.29 | 165.58 | 393.78 | 4.95 | 11.94 | 15.57 |
| 4 | 24 | 172.9 | 134.67 | 180.36 | 211.81 | 4.97 | 12.45 | 17.22 |
| 5 | 8 | 200.9 | 38.10 | 55.88 | 66.14 | 3.88 | 9.83 | 13.54 |
| 6 | 1 | 122.5 | 7.54 | 11.22 | 15.79 | 0.47 | 0.76 | 1.03 |

## Recheck a saved result

From Lifelong with the project development dependencies installed, set `out` to the result directory. This check recomputes every round from the recorded samples. The checksum detects edits relative to a trusted summary. Replaying the entire benchmark is necessary to check new application code or fresh server logs.

```bash
PYTHONPATH=src:tools python -B - "$out" <<'PY'
import hashlib, json, sys
from pathlib import Path
from serving_load import summarize
root = Path(sys.argv[1])
raw = (root / "samples.json").read_bytes()
report = json.loads((root / "summary.json").read_bytes())
if hashlib.sha256(raw).hexdigest() != report["raw_sha256"]:
    raise SystemExit("sample digest mismatch")
rounds = json.loads(raw)["rounds"]
if [r["users"] for r in rounds] != [1, 8, 24, 24, 8, 1]:
    raise SystemExit("unexpected schedule")
if [summarize(r, len(r["rows"])) for r in rounds] != report["rounds"]:
    raise SystemExit("measurement mismatch")
print("Reproduced all six rounds")
PY
PYTHONPATH=src python -B -m pytest tests/unit/test_serving_load.py
```
