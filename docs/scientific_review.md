# Should an older model be replaced?

**The age of a model is a reason to review it.** On the same 1,420 directed ratings, every refit schedule measured here increased the mean Brier loss relative to a fixed logistic model. The size and even the direction of that difference depend on the evaluation population. No result from this diagnostic changes a serving pointer.

## Reproduce the diagnostic

From Lifelong, use Python 3.12 or 3.13 with the [SDK replay environment](signed-rating-loop.md), the companion Temporal sources and the pinned SNAP Bitcoin Alpha archive. Set the optional OTTO directory using the [retrieval instructions](otto.md). All source files stay local.

```bash
export PYTHONPATH="$PWD/src:$PWD/../temporal-mle-data-contract/src"
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
export EDGE_SNAP_GZ="$PWD/.data/soc-sign-bitcoinalpha.csv.gz"
python -B tools/scientific_review.py "$EDGE_SNAP_GZ"
python -B tools/scientific_review.py "$EDGE_SNAP_GZ" --otto "$OTTO_SOURCE"
OTTO_SDK_SOURCE="$OTTO_SOURCE" python -m pytest tests/unit/test_scientific_review.py
```

For an exact comparison, pass `--compare` and the path to an archived JSON list of all 18 chronological outputs from [forward.compare](../src/mle_platform/projects/edge_sign/forward.py) followed by its source-exhausted marker. The tool checks the training content, score and label digests, training and evaluation counts, pending count, decisions and mature mean loss difference. Match the original solver and numeric environment for exact score hashes.

## What changes when time advances?

Two legitimate Temporal snapshots with the same training cutoff contained identical 19,413 eligible training rows. Advancing only the evaluation horizon by seven days resolved three labels and produced a different overall snapshot digest. A policy checking only for a changed overall digest would authorize redundant work. Require evidence of a newer eligible training view for a new fit. Evaluate a change in code or hyperparameters as a separately authorized experiment.

The fixed historical regression exercises packaging and restoration. This experiment separately compares logistic models at 18 origins separated by 31 days, with a shorter last window. It uses simulated disclosure delays of one to seven days. Each scheduled refit starts at the first origin and uses all labels disclosed by that origin. Its coefficients remain fixed until its next scheduled refit. For every model, features evolve at the prediction timestamp. No model receives access to a pending label. No feature statistics are fitted on the evaluation cohort.

| Frequency | New fits after initial training | Paired observations | Mean Brier loss | Difference from fixed |
| --- | ---: | ---: | ---: | ---: |
| Fixed origin | 0 | 1,420 | 0.104881 | 0 |
| Every window | 18 | 1,420 | 0.105788 | +0.000907 |
| Every second window | 9 | 1,420 | 0.105890 | +0.001009 |
| Every third window | 6 | 1,420 | 0.105779 | +0.000898 |
| Every sixth window | 3 | 1,420 | 0.105965 | +0.001083 |

The comparison fixes the candidate class, feature generation and test observations. It does not evaluate an approval chain that changes the incumbent, intervention effects, the cost of missing a negative rating or deployment economics. The frequencies are exploratory. Selecting the strongest schedule here and reporting its performance on the same cases would bias a new comparison.

### Delayed feedback and group dependence

For a fixed pair of probabilities, the loss difference is `(b-y)² − (a-y)²` with the refit denoted by `b`. When a sign is pending, the smaller and larger of the two possible values at `y=0` and `y=1` bound that case's contribution. Averaging those contributions gives the range over all binary completions for distinct cases. The early bounds covered the final loss difference in all 18 windows. Ten decisions changed after pending labels became available. The final decisions comprised two recommendations, 14 rejections and two holds. These ranges quantify missing outcomes. They cannot establish statistical confidence or future performance.

The 18 windows have very different sizes. Weighting every window equally gives +0.003839, while weighting every rating equally gives +0.000907. For the latter estimand, remove one entire window at a time from evaluation and the result ranges from +0.000397 to +0.002937. Remove every evaluation edge touching one account at a time and the range becomes −0.000171 to +0.001786. Exactly one of 432 account deletions reverses the sign. Training data and predictions stay fixed under each deletion. Accounts overlap across edges and windows, so the deletions are dependent sensitivity checks. They provide no confidence level. Before transferring the policy, repeat on untouched later periods and a second network with an explicit dependence model.

### Historical computation and future knowledge

The offline analysis reads a fixed-origin view for scoring and a final-origin view from which it selects training rows by disclosure time. A third read supplies the unchanged-training counterexample. This avoids rebuilding the full input and refitting the fixed comparator at every window. Reconstructing old windows from a later view is appropriate here only because the adapter enforces one immutable sign per directed pair, deterministic delays and as-known features. A correction-capable source requires retaining historical revisions and their availability clocks. The automatic service should keep its isolated per-date verification.

## OTTO cold-start control

Under the [first-minute protocol](otto.md), all 818 cold prefixes among 3,072 sessions produced exactly the same 20 candidate items, with zero hits on all three actions. Permuting 20 items cannot improve recall at 20. This identifies a candidate-generation failure before any ranker comparison.

As an exploratory control, retain up to six distinct items most recently visible in the prefix, including previously unknown items, then fill to 20 with the frozen popularity list. The hit counts are 111 of 516 click targets, 53 of 515 cart targets and 53 of 300 order targets. The denominator is the number of action targets across cold sessions. Distinct items from the same session can each contribute. Repeated actions on already visible items account for the gains. The diagnostic has no authoritative eligibility or availability data for the new items. Keep the hold. A prospective test needs an as-known catalog, disjoint later sessions and separate reporting for repeats versus discovery.
