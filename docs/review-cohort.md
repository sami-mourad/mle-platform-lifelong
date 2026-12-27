# Reconcile a blinded review cohort

Use this coordinator guide with the [offline trial](field_trial.md). Participants receive only the existing kit. The private plan binds the exact issued kit, cold trace, three draft policy choices, reference labels and citation rules. Each slot belongs to one person and one task. The tool cannot contact people, authenticate consent, accept a model or change a benchmark.

## Before inviting anyone

Run the kit preparation and machine check in the offline trial guide. Keep the participants blind to outcomes, answer keys, prior reports and this plan. Preserve the original replay even if a new date settles. Use the SDK Python with both source trees on its import path. The inputs below are the original coordinator variables.

```bash
export PYTHONPATH="$PWD/src:$PWD/../temporal-mle-data-contract/src"
cohort="$work/private-cohort"
python -B tools/review_cohort.py "$cohort" "$work/machine.json" "$replay" "$PLOS_HOME" \
  prepare 6 3 2 --origin field
```

These example slot counts are for first use, release decisions and paper review, in that order. Choose the sizes before recruitment. Keep the printed digest in an independent record, outside the editable folder. Call it `pin` below. A change to the plan, policy, source packet or cold trace invalidates the comparison. A digest alone proves neither the date of registration nor the identity of a participant.

For machine rehearsal, use a separate folder and omit `--origin field`. The default exercise mode never counts an attested person. Keep all simulated answers in exercise mode. Do not send example responses, machine reports, private slot IDs or draft proposals inside a participant kit.

## Account for every slot

Maintain a separate private log linking an invitation to a slot. Confirm that each participant is distinct, independent and has agreed to the intended use. Collect no files after withdrawal. Use `outcomes.json` without changing the slot keys. Assign each key one of the following strings.

| Value | Meaning |
| --- | --- |
| `planned` | Invitation has not been made. |
| `pre-launch` | The participant could not start the command. Record the first failing step privately if permitted. |
| `withdrawn` | The participant withdrew. Exclude their file. |
| `no-return` | The invitation closed without a response. |
| `excluded` | An ineligible or invalid response. Retain the exclusion reason privately. |
| The original response filename | The participant voluntarily returned a file from the assigned task. Copy only permitted files into `returns/`. |

For example, a release assignment might read `"release-001": "release-c72bbfa82615.json"`. Files outside this register are ignored. The importer refuses duplicate keys, missing slots, copied answers with rearranged question order, symlinks, extra release fields and responses from a different task. The coordinator still needs to guard against multiple responses from one person or edited measurements.

## Read the results

Set `pin` to the independently retained digest. Only use the attestation option after checking every field return. It is unnecessary for exercise mode.

```bash
python -B tools/review_cohort.py "$cohort" "$work/machine.json" "$replay" "$PLOS_HOME" \
  evaluate "$pin" --attest-independent
```

- **First use.** Count pre-launch failures, technical failures, unaided first completions and correct explanations of all three decisions separately. Resource and timing medians include only successful unaided first-time attempts. The completion time includes the questions. Self-reported adaptations require a separately inspected example before they can support an adoption claim.
- **Delegation.** Compare votes per view and report how many people agreed with the draft on all three. The timing statistic is the median across respondents of each person's total time. Three related views from one person count as one response. The active policy remains manual regardless of agreement.
- **Papers.** Each item reports exact position or absence agreement among pairs of decisive readers, excluding unsure votes. Two identical strings at different offsets remain different votes. Review items with fewer than two decisive votes, different offsets, disagreement with the authored key or any uncertainty. An empty cohort sets `awaiting_first_review`. Agreement does not establish correctness. Revisit the original XML, retain the rationale, issue a separate benchmark revision if needed, then rerun both readers. No original label is overwritten.

The summary excludes names, response filenames, selected text and individual timings. Small cohorts still permit inference. Keep the result private unless disclosure was agreed in advance. Each run describes the supplied register at that moment. Retain dated records externally if changes need auditing.
