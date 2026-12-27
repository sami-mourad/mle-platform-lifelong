# Prepare a blinded review and first-use exercise

After validation use the [review coordinator guide](review-cohort.md) to issue separate exercises and check returns.

The participant needs a Linux or WSL2 terminal, Python 3.12 or 3.13 with SQLite, and an extracted copy of the kit. No pip install, service, browser, cloud account or network is needed on their side. The kit includes the small synthetic release drill, the two code licenses, three blinded historical comparisons and 22 paper questions with licensed excerpts. It contains no model stores, raw ratings, draft release choices, gold labels or extraction output. A machine check does not count as a person.

## Prepare the kit once

Use a trusted, completed release and the five pinned article XML files from Temporal's `docs/evidence-replay.md`. Run from Lifelong with the SDK interpreter. Choose a private location for coordinator files. The following selects the latest completed date when you issue the kit. Keep that **same** replay for every import. A later date can produce different question IDs, even if the decisions coincide.

```bash
export PYTHONPATH="$PWD/src:$PWD/../temporal-mle-data-contract/src"
work=$(mktemp -d)
day=$(python3 -c 'import json; print(json.load(open(".artifacts/automation/latest.json"))["day"])')
replay="$PWD/.artifacts/automation/cycles/$day/release"
python -B tools/field_trial_pack.py "$replay" "$PLOS_HOME" "$work/kit" > "$work/issue.json"
python3 -IS "$work/kit/field_trial.py" check > "$work/machine.json"
printf '%s\n' "$day" > "$work/issued-day.txt"
printf '%s\n' "$work"
```

The builder creates the directory exclusively. It accepts only the approved question fields, checks each snapshot binding and verifies paper checksums and licensing metadata before extracting passages. Inspect the source and archive **only the contents of the kit directory** for participants. Keep code-review materials, the comparison report, output files, machine checks and any gold labels with the coordinator. Preserve the trusted digest of `kit.json` independently. The local file checks detect changes relative to that manifest. They do not authenticate an archive or a participant.

## Agree on the protocol before reviewing responses

Assign one task per participant before showing any study results. Ask first-time users to run the first task before reading project documentation beyond `START.md`. Choose independent reviewers for the historical comparison and domain readers for the literature task. Record pre-launch failures and withdrawals in separate aggregate counts. Obtain permission for collecting responses and keep a private record of which invitation each return corresponds to. A coordinator needs to confirm that different files represent different people. No command initiates contact or transfers an answer.

The following commands run from the extracted folder. Each interactive command asks for consent before starting. It saves a new private response file in the current directory on completion. A failed first-use probe records the failed step. Ctrl+C cancels the interactive part without collecting a partially completed return. The participant should inspect the file before sharing it voluntarily.

| Assigned task | Command | Return |
| --- | --- | --- |
| First use | `python3 -IS field_trial.py first` | `first-*.json` |
| Historical comparison | `python3 -IS field_trial.py release` | `release-*.json` |
| Literature review | `python3 -IS field_trial.py papers` | `papers-*.json` |

## Check first-time use

Run from Lifelong with the coordinator's trusted machine check. Put only independent first-use files in the return folder. Use a new output for each analysis.

```bash
python3 -IS tools/field_trial_summary.py "$work/machine.json" "$returns"/first-*.json
```

The kit invokes the original `run_loop.py demo` and `verify` commands in separate isolated interpreters under a temporary directory. It checks the three release generations, five receipts and a cold trace digest. The drill prints its first HOLD after simulation. Time to HOLD measures the delay until that line is visible. Child CPU time and peak child RSS on Linux cover the two commands. The byte count covers regular output files before cleanup. These observations apply to this machine and exclude download or extraction.

The summary separates failed probes, first attempts, unaided completions, correct responses to all three questions and reported prior adaptations. It rejects repeated identical reports, machine-only probes and conflicting trace or kit IDs. A successfully verified trace is a technical completion. Understanding HOLD, REJECT and a new recovery generation is scored separately. A reported external adaptation still requires a separately verified example. No count establishes independence, licensing approval or external adoption by itself.

## Compare a release review

The choices are advisory. The client times from the presentation of each historical view to a valid choice. Those intervals include reading, interruptions and retries. All three views are related. Do not treat them as three independent reviewers.

```bash
python -m mle_platform.projects.operating_study advice "$replay" "$work/comparison.json" \
  --responses "$release_return"
```

The importer checks the exact three question IDs and the submitted choices. A foreign release or duplicate response fails closed. Run once per reviewer with distinct outputs. Discuss disagreements before any policy change. The [manual default and vetoes](operating-study.md) remain in effect regardless of agreement. There is no approval or traffic interface in the participant kit.

## Reconcile paper answers

```bash
python -m temporal_reference.paper_reviewer "$PLOS_HOME" "$paper_return"
```

The host reconstructs the issued paragraphs and verifies offsets. The participant receives no expected answer. Review disagreements and uncertainty against the original article, including any flattened math, before proposing a new gold revision. Retain historical predictions separately. The importer never changes the benchmark. See Temporal's `docs/paper_reviewer.md`.

## Test the preparation

Set `FIELD_REVIEW_KIT="$work/kit"` to enable the full machine probe in `python -m pytest tests/unit/test_field_trial.py`. The tests generate fixture choices only. None count as human evidence.
