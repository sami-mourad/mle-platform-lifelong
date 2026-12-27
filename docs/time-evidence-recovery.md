# When is a model update safe?

*Engineering note • local reference • proposed release protocol*

A model version is enough to identify one set of parameters. To reconstruct a decision, an operator also needs the vector read at admission, its feature definition, the threshold and the release generation. A later correction creates two valid questions. What did the system know when it acted? What should it do now?

## The unit of evidence

Use a case ID for the real decision and a different ID for each attempt. At prediction time, resolve revisions by observation time before applying the feature window. Otherwise a corrected transaction moved out of the window can leave its old value behind. The reference uses a pre-event interval. The SynthAML segment adapter instead includes the terminal event that completes its segment.

The source cursor answers which messages have been consumed. It cannot show whether all events have arrived, whether a label has matured or which release served the case. Hold those facts separately. For training, reject labels not known at the fit cutoff. For evaluation, freeze the roster and retain the missing labels.

## A decision with incomplete feedback

For a binary outcome y, let a be the incumbent probability and b the candidate probability. For each case compute the change in squared error

```text
d(y) = (b − y)² − (a − y)²
```

Use the observed difference twice for a known label. For a missing label add the smaller of the two possible values to the lower sum and the larger to the upper sum. Divide each sum by the original case count. If several cases share a single outcome, first aggregate their differences for each possible outcome. Choosing the endpoint independently for each group then attains both bounds. A shared customer ID alone does not establish this constraint.

For [the three-case example](../examples/paired.json) the change lies between −0.2300 and +0.0367. The last observation can reverse the ranking. In the [two-repository drill](release-drill.md), four pending cases yield a wholly negative interval, approximately [−0.2469, −0.0247]. The conservative policy still waits for complete adjudication. That choice costs time even when missing labels cannot reverse the sign. The interval is a sensitivity calculation over a fixed set. It does not estimate sampling error or future generalization.

The gas drift replay asks a different question. With earlier batches available for updating, a refit can improve the fraction of correct top predictions while making confidence less reliable. Choose the operational loss and review capacity before seeing the answers. A drift alarm requests investigation. The [Temporal experiment](https://github.com/sami-mourad/temporal-mle-data-contract/blob/main/docs/reference.md) reports separate accuracy, Brier score, log loss and calibration error on [UCI 270](https://doi.org/10.24432/C5MK6M).

## A decision that survives recovery

1. A worker receives only the training partition. The controller verifies its output and stages the candidate. No worker receives an activation method.
2. A recommendation binds a snapshot, paired scores, feedback revision, policy and incumbent generation. A reviewer authorizes that evidence for a limited interval. The reference uses a simulated identity and recorded clock.
3. In one SQLite transaction the writer rechecks eligibility and the parent, then inserts a release, retry result and pending alias operation. A crash can leave a pending projection. Read it back before issuing another write.
4. Each admission pins actual model bytes. A reload during scoring affects later admissions. The ledger retains unanswered referrals as well as scores.
5. A correction invalidates uncommitted reviews. For an exposed case, identify every attempt and assign follow-up. Revocation stops new admissions. An eligible fallback needs a fresh review and a new epoch. A human must still resolve downstream effects.

A training correction is different. When a median moves, two stored rates cannot reconstruct the new partition. The [checkpoint experiment](checkpoints.md) retains per-value counts and rejects inconsistent prefixes. A deliberately corrupted incumbent can block comparative evaluation. Recovery therefore checks the fallback against an independently declared absolute floor without having to deserialize the damaged incumbent.

## Claims and counterexamples

The paths are relative to this source revision. Preserve the two source revisions and the digest from `verify` alongside any run report.

| Claim | Evidence and negative control | Owner role and limit |
| --- | --- | --- |
| Retraining leaves the live alias alone | [Real MLflow retry](../tests/synthaml_overlay/test_mlflow_training_integration.py) records alias mutation attempts | Registry maintainer. Credentials are still a deployment concern. |
| A missing label cannot disappear from the comparison | [Exhaustive completions](../tests/loop/test_release_drill.py) include opposing shared effects and malformed scores | Evaluation owner. Binary outcomes only. |
| A committed release has one logical result | [Exit and race tests](../tests/loop/test_release_drill.py) end a process just before and just after commit | Platform maintainer. Same local disk. |
| One request keeps its admitted model | [Overlapping Bento reload](../tests/synthaml_overlay/test_serving_application.py) forces eviction before the old request completes | Serving owner. Controlled adapter, separate live SDK smoke. |
| A correction can invalidate a checkpoint | [Cold comparison](../tests/loop/test_checkpoints.py) changes six outcomes, corrupts shards and injects staging faults | Learning owner. Deterministic single-node state only. |

Open hypotheses include whether a full-state checkpoint changes materially more decisions than pinning alone, whether review priority shortens time to a correct release, and whether support flags help beyond simpler baselines. Test these on independent time blocks, record negative findings and distinguish injected corruption from natural drift. The examples above do not establish novelty, fleet-wide availability, erasure or the causal effect of a deployed policy.

## What changed on the first public-data replay

The [rating review](signed-rating-loop.md) joins Temporal’s earlier-sign history to Feast feature clocks, MLflow versions and a separately verified BentoML tree. The recovery journal uses release generations 1, 2 and 3 while MLflow versions run 1, 2 and 1. Reusing the earlier model bytes does not erase 1,420 exposures. The [SDK test](../tests/integration/test_edge_sdk.py) disconnects the registry and then changes one file to test the verifier. The [lab handoff](lab-handoff.md) checks another consumer’s receipt chain.

| Owner role | Measured finding | What could change the decision |
| --- | --- | --- |
| Release reviewer | On 1,390 cases, all completions of the last 25 signs favored the challenger on Brier loss. Complete feedback remained mandatory. | Preregister a loss tolerance, support and review-cost policy. Measure missed interventions and delays on independently adjudicated periods. |
| Learning owner | On [gas batches](gas-drift.md), expanding refits improved next-batch accuracy but final retained accuracy fell from 93.75% to 90%. | A retained-class floor or additional shifts could reverse the preferred action. |
| Retrieval owner | In the [purchase exercise](purchase-days.md), 21 of 831 cold buyer and target pairs entered the candidate set. Even perfect ranking could recover at most those 21. | Compare catalog retrieval improvements at the same top-12 limit and report cold and returning buyers separately. |
| Platform owner | A real child exit left no partial PostgreSQL batch. The S3 emulator accepted stale If-Match. | Test storage and identity behavior under independent failure domains before relying on native remote conditional writes. |

### Decision on delegated approval

Keep real release decisions manual. The local simulation may issue scripted approvals inside a fresh isolated registry. A [read-only policy](../src/mle_platform/loop/exposure.py) can record what would be delegated, with a pause switch and vetoes for an expired issuer, changed parent, new evidence, revocation or excessive exposure. That advice has no commit port. Simulated reviewer choices cannot validate delegation. An accountable owner would need blinded independent decisions, a costed disagreement analysis, identity separation and a tested emergency stop before reconsidering this boundary.

## What changes when the whole rehearsal runs without an operator?

The [daily service](automatic-replay.md) tests two separate ideas. Holding the original split fixed lets an operator detect drift in the software, features or serving behavior. Advancing the other comparison by one historical interval asks whether refitting still helps. Repeating the fixed regression does not increase its statistical sample size.

Across 18 consecutive intervals covering the 1,420 later signed pairs, 207 labels were unavailable at their respective first reviews. The fixed policy held 12 windows and rejected six. At the seven-day follow-up, the rolling refit earned two recommendations, 14 rejections and two holds. The counts sum over windows. They do not estimate the value of deploying a policy. The models share histories, each follow-up can overlap the next window, and the lag is simulated. A valid next test would freeze the loss and capacity policy, use newly collected labels with real disclosure times, and keep all later labels out of earlier fits.

In a [matched gas comparison](operating-study.md) refitting on raw inputs improved average next-batch log loss. Additional support features worsened it. In the label study, exact allocation narrowed the interval, yet every compared policy had zero observed harmful decisions. A narrower interval is useful diagnostic information. It cannot establish a reduction in harm on this sample.

| Accountable role | Reproduction and negative control | Limit |
| --- | --- | --- |
| Platform maintainer | [Daily ledger](../tests/unit/test_automatic_replay.py) and [ADR 0003](architecture/ADRs/0003-local-daily-reconciliation.md). Interrupt after reservation and after settlement. Reject a modified receipt. | One trusted host and immutable historical inputs. |
| Serving owner | [HTTP cutover](cutover.md). Verify a pinned artifact across eight admitted exposures. Reject the ninth, cross-tenant traffic and a modified lab receipt. | Local traffic only. Interference prevented randomized exposure. |
| Evaluation owner | [Operating study](operating-study.md). Include fixed baselines, retained batches, shared labels and adverse load. | Three seeds and synthetic delay, costs and human effort. |
| Infrastructure owner | [Identity probe](local-identity.md) and [mount test](domain-mounts.md). Check permitted reads alongside explicit negative controls. | The cached S3 emulator failed its policy test. Read-only mounts protect only the scoped local workers. |
| Learning owner | [Two-rank comparison](learning-recovery.md). End a worker during staging, after durability and during restore. Refuse to splice corrupted replicas. | Two database files still share a machine. |

Record source and test hashes, the two base commits, the patch digests, the evidence file digests, owner roles and remaining checks with each research bundle. Keep a failed control even if a different adapter passes. Repeatability on this host cannot settle an independent replication or release decision.
