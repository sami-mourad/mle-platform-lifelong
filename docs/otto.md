# OTTO retrieval on a real session slice

**Cold-start decision is HOLD.** The study reproduced candidate lists, features and rankings locally. The three rankers received zero exposure. The cold-prefix group retrieved no relevant item in any action cohort. Changing the ranker alone cannot recover an item absent from its inputs.

## Run

Use the paired Temporal checkout and its `docs/otto.md` to fetch the two public byte ranges. Keep the same `OTTO_SOURCE` environment variable. In this checkout use the [signed replay environment](signed-rating-loop.md). The model exercise uses only a temporary local Feast file and SQLite store. Choose a fresh aggregate report path.

```bash
export PYTHONPATH="$PWD/src:$PWD/../temporal-mle-data-contract/src"
export FEAST_USAGE=False
report="$(mktemp -d)/otto.json"
python -B -m mle_platform.projects.otto "$OTTO_SOURCE" "$report"
python -m json.tool "$report"
OTTO_SDK_SOURCE="$OTTO_SOURCE" python -m pytest tests/unit/test_otto.py
```

The [original dataset](https://doi.org/10.34740/KAGGLE/DSV/4991874) is by Philipp Normann, Sophie Baumeister and Timo Wilm, 2023, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). This diagnostic uses first-file slices, new query origins and action horizons. The [publisher](https://github.com/otto-de/recsys-dataset) specifies whole test sequences for formal benchmarking. These results cannot be compared with official scores or used to estimate live uplift.

## Fit and serve

* Build a 214,304-item vocabulary from events strictly before the last week of training. Freeze popularity counts and sparse transition rows. Count consecutive transitions across distinct articles with positive delays of at most one hour. Keep ten neighbors per source. Break ties by article ID.
* For each first-minute prefix take up to six recent in-vocabulary items, ten neighbors by summed transition count and 20 popular items. Deduplicate. Unknown articles never enter the frozen index. Counterexamples vary the unseen suffix and confirm unchanged prefix features.
* Train on 6,073 queries from the later training week, keeping all retrieved positives across actions and up to ten uniformly sampled remaining candidates per query. The deterministic sampler refuses test calls. Fit a separate standardized logistic regression for each action. Negative sampling changes class frequencies, so use scores for ordering only.
* At test time rank the full retrieved set for every one of the 3,072 included sessions. The popularity baseline uses the same catalog. Unknown items and missed candidates remain in the recall denominator. Micro recall counts unique session and item targets per action. Session recall averages over sessions with that action. Report sessions without positives as part of the cohort count.
* Use independent version digests for vocabulary, sparse transition embeddings, retrieval index and fitted backbone. Reject a stale component, verify the full bundle before prediction and leave the serving incumbent untouched.

## Local evidence

| Target after the prefix | Unique targets | Out of catalog | Retrieved | Top 20 hits | Recall@20 | Mean session recall@20 | Popularity recall@20 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Next click within 1 h | 1,991 | 662 | 372 | 368 | 18.48% | 18.48% | 0.75% |
| Cart within 24 h | 1,848 | 764 | 197 | 193 | 10.44% | 19.18% | 0.65% |
| Order within 72 h | 1,072 | 467 | 129 | 127 | 11.85% | 22.12% | 0.37% |

A cold prefix contains no article in the catalog. Across 818 such queries, the 516 click, 515 cart and 300 order targets yielded zero hits, including those that were in the catalog. The catalog was a little over seven days old. Test a more recent catalog and a separate retrieval method on a fresh period before considering promotion.

The WSL2 run used Feast 0.64.0, scikit-learn 1.9.0 and pandas 2.3.3. All 139,969 historical row vectors and all 78,250 online rows matched, including their millisecond cutoff feature. The immutable entity is an opaque candidate-row ordinal. Vector equality is exact, score parity uses relative tolerance 1e-10 and absolute tolerance 1e-12, and top-20 ordering is exact. Two concurrent readers performed all 3,072 test queries. Observed p50, p95 and p99 were 28.44, 45.79 and 57.33 ms for rebuilding candidates, online reads and three ranked lists. This excludes store initialization, network transport, external queueing and evidence comparison. A second fetch and replay yielded the same three ranking digests.
