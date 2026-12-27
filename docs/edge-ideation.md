# A research idea must survive every later cohort

The Temporal data project retrieves three arXiv passages and four fields from a training-only schema. A pinned local Qwen model selects one bounded feature recipe. Temporal checks each window against an independent count. Lifelong then trains and scores the candidate and two controls without registering a model. See Temporal's `docs/edge-ideation.md` for the source ledger, mathematical contract and provenance limits.

## Replay the recorded proposal

Use the [signed-rating environment and archive](signed-rating-loop.md), the companion Temporal checkout, and Python 3.12 or 3.13 with scikit-learn. The recorded run used scikit-learn 1.9.0. From Lifelong run

```bash
export PYTHONPATH="$PWD/src:$PWD/../temporal-mle-data-contract/src"
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
export EDGE_SNAP_GZ="$PWD/.data/soc-sign-bitcoinalpha.csv.gz"
work=$(mktemp -d)
python -B -m mle_platform.projects.edge_sign.ideation "$EDGE_SNAP_GZ" \
  --proposal examples/edge-ideation.json \
  --pin 45e5d1343544e7e3774fe58386f44a6f4cbefd8e14c8b1db5ee42d91edc2ea36 \
  > "$work/shadow.json"
python -m pytest tests/edge_sign/test_ideation.py -q
echo "$work"
```

The [recorded proposal](../examples/edge-ideation.json) contains the model identity, prompt and context digests, token counts and selected recipe. Keep its digest separate. The replay regenerates the context and verifies the cached choices. A matching local digest alone cannot authenticate an inference.

To run the entire path with the pinned model already on local Ollama, use a separate output.

```bash
python -B -m mle_platform.projects.edge_sign.ideation "$EDGE_SNAP_GZ" --port 11434 > "$work/fresh.json"
```

Model generation can vary across runtimes. Keep every attempt, including refusals. A repeat on the same outcomes cannot become independent confirmation.

## Protocol

At four fixed origins, compare the negative proportions from the preceding two adjacent 90-day disclosure intervals. Each needs 50 released labels. A gap of at least four percentage points shortens the fit from 730 to 180 event days. If evidence is sparse the longer window applies and manual advancement is blocked. This heuristic detects a change in the observed prevalence and cannot identify its cause. The thresholds are local experimental choices.

Only training examples whose signs are available by the origin can enter a fit. Three logistic regressions use the same solver settings. The expanding control uses all eligible rows and seven base features. The adaptive control uses the selected rows with the same features. The candidate adds the audited features to the adaptive control. Coefficients stay fixed during the following cohort. Released history continues to update each vector.

[The shadow evaluator](../src/mle_platform/projects/edge_sign/ideation.py) uses the existing paired Brier policy at the end of each cohort and again seven days later. It checks that forecasts are unchanged and final loss differences fall within the pending-label bounds. Every mature cohort must beat both controls, have 20 outcomes per class and stay within 360 referrals at threshold 0.5. One rejection rejects the proposal. Missing support or a tie prevents advancement. The strongest possible outcome requests human review. No automatic approval, activation, live refit or scheduler change can occur.

## Historical result

The generator selected outgoing negative rates over 28 and 112 days. Temporal checked 48,372 windows across 24,186 ratings. The table shows candidate minus control Brier loss. Negative differences favor the candidate.

| Cohort | Fit days | Selected | Tested | Initially pending | Expanding | Adaptive |
|---|---:|---:|---:|---:|---:|---:|
| 1 | 730 | 13,122 | 1,847 | 38 | −0.007012 | −0.006639 |
| 2 | 180 | 2,048 | 1,441 | 28 | +0.005429 | −0.005305 |
| 3 | 180 | 1,505 | 1,070 | 6 | +0.003007 | +0.002744 |
| 4 | 180 | 1,006 | 350 | 3 | −0.011858 | −0.002001 |

**REJECT.** The case-weighted differences were −0.001287 and −0.003753 across 4,708 later ratings. The candidate lost to expanding history on cohorts two and three and to the adaptive control on cohort three. This result demonstrates a functioning rejection path. Shared accounts, simulated delays, reused historical blocks and one proposal limit generalization. These measurements provide no estimate of the causal benefit of retrieval or adaptation.
