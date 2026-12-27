# Operating the historical comparison

Use a trusted, finished [signed rating replay](signed-rating-loop.md) including its local SDK stores, the original Bitcoin Alpha archive and the [UCI sensor archive](gas-drift.md). Leave the replay quiescent. The service experiment loads historical models locally and validates the release history, artifact digests and logged scores. It never selects an alias or exposes the withdrawn challenger to traffic.

From the repository root in the signed replay environment, with both source trees importable, run the following. Choose a fresh output directory on each run. The commands fetch nothing.

```bash
export PYTHONPATH="$PWD/src:$PWD/../temporal-mle-data-contract/src"
replay="$PWD/.artifacts/signed-ratings-wsl"
ratings=.data/soc-sign-bitcoinalpha.csv.gz
out=$(mktemp -d)
study=mle_platform.projects.operating_study
python -m "$study" service "$ratings" "$out/service.json" --replay "$replay"
python -m "$study" groups "$ratings" "$out/groups.json"
python -m "$study" retention .data/uci270.zip "$out/gas.json"
python -m "$study" packet "$replay" "$out/packet.json"
python -m "$study" advice "$replay" "$out/dry.json"
echo "$out"
```

## Queue and plans

A fresh process initializes the SDKs and records time to its first checked score. Each trial then reloads the BentoML model and Feast handle for a cold request with a warm process cache. Six trials use three paired draws of 65 historical observations in randomized order. A FIFO worker handles 16 warm bursts of four requests. End-to-end latency includes time waiting in the queue, online feature lookup, scoring, parity checks and a durable SQLite receipt. Queue, model and receipt timings are separate. The experiment uses private copies and omits HTTP and live authority overhead. RSS is the process high-water mark on Linux. Disk counts regular file bytes in the temporary tree.

Combined trials refit with 22,738 ratings disclosed by the training cutoff, repeating at most six times on a second worker. A cold request over three seconds, warm p95 over 100 ms, any fit over three seconds or inadequate overlap ends the exercise and blocks learning plans. Require overlap at the cold request and at least half the warm requests. Inspect `back_off` even when the command succeeds. These limits govern the local exercise only.

Ranked plans are retrospective. Each uses 1,420 later examples graded after feedback. The cost is (5 × missed negatives + false alarms) / cases + 0.00001 × seconds. Machine time covers plan preparation, including rebuilding the paired comparison for review. Assume 300 seconds of human time per non-wait action, adjustable via `--review-seconds`. Review preserves existing predictions. Recalibration fits logistic regression on earlier scores. Withdrawal is a separate injected scenario where only the verified fallback is eligible. Ranking issues no approval.

In one WSL run service-only p95 reached 102.31 ms, forcing wait. A separate `--warm-p95-ms 200` run measured service-only p95 of 66.77–69.66 ms and combined p95 of 79.17–83.62 ms. All 192 combined warm requests overlapped training. Refit ranked first. Machine review took 33.49 ms. These short, variable trials establish neither a latency guarantee nor measured human effort.

## Independent review exercise

The default stays manual. The draft allows only the fixture issuer, edge research domain, matching incumbent and evidence, one replay hour, up to 300 assumed seconds and the policy referral cap. The pause switch and revocation veto proposals. The three related views cover pending labels, mature labels and reversed roles. The draft requires strict improvement and mature, supported outcomes. Enabling delegation would need a separate accepted decision record.

Give a reviewer only the packet. Collect a JSON array with exactly one entry per question. Each entry needs the question's `id`, `choice` equal to `manual` or `would-delegate` and positive elapsed `seconds`. Run once per reviewer after recording decisions.

```bash
python -m "$study" advice "$replay" "$out/comparison.json" --responses "$out/responses.json"
```

A missing response file argument leaves comparison null. Supplied timings and decisions are self-reported. The importer cannot authenticate a reviewer or verify independence. For an internal comparison, keep the original output without responses and compare the imported results by question ID. Record the reviewer's role, whether the answers were blind, and the source of timing separately. One owner considering three related views provides one owner's judgment. Keep that result separate from the [independent cohort](review-cohort.md). Agreement cannot change the default or authorize a publication.

## Shared labels

Eleven complete 28-day development blocks use disjoint source cohorts. Three seeded pairs of classifiers share each actual sign. One reveal covers all three comparisons. The exploratory gate requires one example per class, uses a 0.5 threshold and caps referrals at 30% of forecasts rounded up. Label delays of one to seven days, costs of one to three units and early reveals are simulated. Each policy spends up to half the pending cost, rounded down. Harm means a non-hold decision different from the complete seven-day audit. Dropping unresolved signs gives a separate naive comparison.

Across 1,088 labels and 3,264 paired forecasts, exact allocation left mean Brier interval width 0.000435 at 116 units, ratio 0.000442 at 115, oldest 0.000842 at 118 and seeded uniform 0.000901 at 117. Each had seven holds and zero observed harmful actions. Targets recur across blocks and models share training history. This sensitivity study shows no measured decision benefit or independent human adjudication.

## Matched sensor replay

Nine consecutive shifts use three seeds and four arms, each with 256 fit rows, no tuning and the same standardized logistic classifier. Fixed draws come from batch one. Updated draws come from the eligible prefix. Each raw/support pair shares one draw. Support appends log bin counts computed on that draw. A hash of sensor readings permanently reserves about 20% per earlier batch. Evaluate the whole next batch before admitting its labels and score earlier reserved panels equally. Report paired log-loss differences in nats, averaging seeds within each shift. The 95% intervals resample adjacent two-shift blocks 2,000 times. Nine shifts warrant caution.

Updated raw reduced next loss by 1.500 nats on average versus fixed raw and reduced earlier-panel loss by 0.871. Adding support to updated raw increased next loss by 0.117 (interval −0.104 to 0.402) with four deteriorations and five gains, while earlier-panel loss fell 0.042. Fixed support hurt next loss on all nine shifts. Keep updated raw as the simpler candidate. Leave support as a research ablation.
