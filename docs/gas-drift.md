# Six-class gas replay on one CPU

Run from Lifelong in a Python 3.12 or 3.13 environment with both sibling source trees. Acquire the original [UCI 270 ZIP](https://doi.org/10.24432/C5MK6M) separately and follow the dataset's research and attribution terms. The command accepts the pinned ZIP and a fresh directory whose parent exists. It starts no listener and creates only a disposable local MLflow registry and evidence. Keep the archive and generated model files outside Git.

```bash
python -m pip install -e '.[dev,synthaml-sdk]' 'skops>=0.14,<1'
export PYTHONPATH="$PWD/src:$PWD/../temporal-mle-data-contract/src"
export GAS_UCI270_ZIP=/path/to/uci270.zip
python -m mle_platform.projects.gas_drift "$GAS_UCI270_ZIP" /tmp/gas-study
python -m mle_platform.projects.gas_drift "$GAS_UCI270_ZIP" /tmp/gas-tight --service-p95-ms 0.00001
python -m pytest tests/unit/test_gas_replay.py tests/integration/test_gas_registry.py
```

Read `report.json` in each directory. The `stages` array contains per-batch support, fit size, temperatures, diagnostic alerts, metrics on future and retained examples, and paired feature trials. MLflow stores the metrics and evidence under the reported run ID. All model versions and aliases belong to the fresh SQLite registry. Generation uses a single trusted local writer.

## What the data showed

Temporal's reader checks the archive and discards concentration. A deterministic split of batch one keeps 80 of 445 measurements permanently outside learning. Standardized multinomial logistic regression uses 128 sensors, C of 0.1 and up to 1,000 iterations. For each subsequent batch, score with the frozen model, its temperature-adjusted logits and an expanding refit on all prior permitted rows. Temperature starts at one, then minimizes cumulative frozen log loss on completed batches 2 onward over 0.5, 1, 2, 4, 8 and 16. An absolute mean shift exceeding one initial standard deviation for at least 10% of sensors requests investigation. Eight of nine batches raised that alert.

| Pooled batches 2–10, 13,465 readings | Accuracy | Log loss, nats | Brier | ECE |
| --- | ---: | ---: | ---: | ---: |
| Frozen | 0.444 | 2.439 | 0.816 | 0.343 |
| Recalibrated | 0.444 | 1.482 | 0.649 | 0.095 |
| Refit | 0.795 | 1.060 | 0.319 | 0.059 |

Brier sums squared errors across the six probabilities before averaging over rows. ECE uses ten equal-width bins of top-class confidence. The refit improved next-batch loss in eight batches and tied once. It also worsened loss on the retained readings eight times. Final retained accuracy fell from 93.75% to 90%. Only three retained readings belong to class four, limiting conclusions about per-class safety.

The separate feature comparison pairs identical stratified training samples under seeds 17, 31 and 79. Each arm uses one fit and the same 80% sample capped at 1,024 rows. The augmented arm appends the log of one plus the number of training readings in each sensor's standardized bin, split at integers from −3 through 3. Its mean next-batch loss rose **0.308 nats** and deteriorated on four of nine batches. The descriptive 95% interval spans −0.052 to +0.713. Average paired differences over seeds, then resample adjacent two-batch blocks 2,000 times with seed 2026, trimming to nine batches. This gives equal weight to batches. The small number of shifts and repeated retention set limit inference. Leave these features out of the release exercise.

## How to read the sandbox decision

The illustrative policy uses the final closed batch, with all six gases represented by at least ten labels each. A challenger must improve next-batch loss by at least 0.01 nats and limit retained loss and accuracy deterioration to 0.50 nats and 5 percentage points. Rank feasible models by loss then elapsed time. Waiting keeps the incumbent. Manual review has a declared five-minute allowance, with human review time unobserved. Rollback becomes available during a fault. The recalibrated model wins final-batch loss but misses the retention limit. The refit meets both gates.

* Three randomized pairs compare service alone and service during a real concurrent refit. Each trial records a fresh digest check, model deserialization and first score, then 128 warm single-row calls including output validation. The process and filesystem caches remain warm. The trial stops after a service p95 above 5 ms, cold time above 3 s, learner wall time above 5 s or fewer than 64 overlapping calls. A running fit drains before returning. The deliberately tight command stopped after the first trial and skipped activation.
* One Linux run with scikit-learn 1.9.0 and MLflow 3.14.0 measured warm p95 of 0.325–0.411 ms alone and 0.309–0.492 ms combined. Learner dispatch delay was 0.24–0.32 ms and fit time 601–638 ms. Peak RSS was 396,552 KiB for the process and local tracking occupied 955,598 bytes before the final report. These measurements cover local calls only.
* Both registered skops bundles have a six-probability signature. Reloaded probabilities must match the original models over the entire last batch. The refusal alias receives an incorrect expected digest. Verification leaves version 1 active before any candidate request. The separate recovery alias moves from 1 to 2, receives one deliberately corrupted prediction, verifies the prior bytes, returns to 1 and checks prediction parity. This took 24 ms from rejection on the measured run.

The injected faults are separate from naturally observed drift. The drill tests a bounded in-process rollback with a single writer. Shared production admission, multi-writer coordination and human approval remain outside its scope.
