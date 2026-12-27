# Purchase retrieval with two targets

This local research exercise uses the H&M Personalized Fashion Recommendations transaction archive. The dataset records purchase dates. Co-purchase on a day does not establish order within the day or imply a session. OTTO clicks, carts and orders require separate event data and evaluation.

Run in the shared Temporal and Lifelong SDK environment with Feast, pandas, PyArrow and scikit-learn. Supply a local copy of the original compressed transaction file. Its ZIP member is named `transactions_train.csv` and the outer filename may also end in `.csv`. The output must be a new path.

```bash
export PYTHONPATH="$PWD/src:$PWD/../temporal-mle-data-contract/src"
export HM_TRANSACTION_ZIP=/path/to/transactions_train.csv
python -m mle_platform.projects.purchase_days "$HM_TRANSACTION_ZIP" /tmp/purchases.json
python -m pytest tests/unit/test_purchase_days.py tests/integration/test_purchase_days_feast.py
```

The command saves aggregate evidence only. Temporal verifies the archive digest and reads 21 complete calendar days plus the next day boundary. Keep the data local. Feast uses an automatically removed temporary directory with opaque row numbers, feature times and five numeric features. The report omits customer keys, article keys, individual recommendations and trained parameters.

## Reproduce the question

* The first three weeks beginning 20 September 2018 contain 303,872, 407,900 and 271,819 transactions. The first week supplies training features. Week two supplies training outcomes and, after it closes, fresh evaluation features. Week three supplies evaluation outcomes. Whole days stay together.
* At each cutoff, build a catalog from the preceding seven days. Retrieve the 24 most popular items, up to 12 distinct recent purchases and up to 12 items with high co-purchase counts. Deduplicate candidates. Count co-purchases in same-buyer, same-day sets capped at 12 distinct articles by key. Break ties deterministically. Buyers absent from the prior week receive popularity candidates. The two catalogs contain 22,147 and 23,339 articles.
* Evaluate **conditional on buying** in the following week. Use the first 512 buyers by sorted customer key in each training stratum and 256 in each evaluation stratum. Outcomes determine membership in this retrospective cohort. Features and candidates depend solely on earlier dates. A cold buyer here means no purchase in the prior week. Population conversion and lifetime novelty are outside this evaluation.
* Fit two standardized logistic regressions on the same 30,638 candidate rows. Inputs are weekly units sold, days since sale, personal units, co-purchase count and history size. The first target includes all distinct articles on the first purchase date within seven days. The second includes all distinct articles during those seven days. Every retrieved training candidate contributes to the binary loss. The evaluation denominator includes every distinct buyer–target pair, even when retrieval misses the item.

## Measured results

| Target | Buyer history | Relevant pairs | Missing from catalog | In catalog but missed | Candidate recall | Popularity recall@12 | Model recall@12 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| First purchase day | Returning | 698 | 33 | 577 | 12.61% | 1.72% | 9.74% |
| First purchase day | Cold | 794 | 23 | 750 | 2.64% | 1.26% | 1.39% |
| All week | Returning | 794 | 39 | 654 | 12.72% | 1.64% | 9.32% |
| All week | Cold | 831 | 25 | 785 | 2.53% | 1.20% | 1.32% |

The largest failure was retrieval. Only 21 of the 831 cold buyer–item pairs from the all-week target reached the ranker. The illustrative policy requires a one-percentage-point gain over popularity in each group, at most 512 evaluation queries and concurrent read p95 at most 50 ms. The result was **hold** because the cold group gained only 0.12 percentage points. The exercise permits zero external exposure.

The model contract binds the day-resolution feature schema, prediction unit, target, horizon, catalog and co-purchase index digest, trained state digest, output and loss. The all-week policy refused the first-day model and a stale catalog. An independent application check denied a gas-domain read before contacting Feast. The check exercises program behavior. Provider IAM and production authorization remain separate work.

With Feast 0.64.0, pandas 2.3.3 and scikit-learn 1.9.0, point-in-time retrieval matched all 46,140 feature rows. Both models reproduced historical scores over the 15,502 evaluation rows fetched from SQLite. The p95 over 512 sequential online lookups including both model scores was 7.34 ms. Two readers replaying 128 lookups without model scoring measured 16.69 ms p95 and 20.83 ms p99. Candidate construction and network serving are outside these timings.
