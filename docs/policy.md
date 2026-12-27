# Candidate and release boundaries

A successful training run returns a registered version and a metric recommendation. It leaves the active release and every MLflow alias unchanged. The SDK integration test records alias calls against SQLite, deliberately activates an initial candidate through a separate test operator, then repeats training. The second attempt must preserve the active pointer bytes and the first candidate's evidence.

## Try it

For the standalone, dependency-free release and recovery replay, start with the [README](../README.md). The following exercise uses the optional SDK environment and a sibling Temporal checkout with the same candidate API.

```bash
make synthaml-mlflow-demo
python -m json.tool .artifacts/synthaml/mlflow-release/overlay_demo_manifest.json
python -m pytest tests/synthaml_overlay/test_mlflow_training_integration.py
```

Look for `activation_attempted: false`, the version number, a path to the candidate manifest and separate input, fit and pending row counts. The fixture's permissive metric thresholds only exercise the adapter. Approval for deployment requires independent review. The SDK proof, the deterministic hosting smoke and the SQLite replay use separate local state.

To supply a snapshot, specify both variables. Choose the review instant for your cohort. This example assumes a Parquet table with the declared feature columns, `final_outcome` as Reported or Dismissed, and timezone-aware `label_available_timestamp`.

```bash
make synthaml-mlflow-demo SYNTHAML_SNAPSHOT=/path/to/supervised.parquet \
  SYNTHAML_MATURITY_CUTOFF=2025-02-01T00:00:00Z
```

A raw feature-only snapshot is sufficient for the bridge test. Training needs separate availability evidence. The historical v3.1 Parquet adapter interprets a **typed naive evaluation timestamp** from that format as UTC. Strings require an explicit offset. Convert local wall clocks upstream.

## Changed callers

| Caller | New behavior |
| --- | --- |
| `SynthAMLTrainingService` | Remove `release_controller`. Pass `label_maturity_cutoff` to `train_candidate`. For regression gates, provide comparable `incumbent_metrics`. Each attempt gets its own directory and MLflow tag. |
| `MLflowRegistryAdapter` | Implements `CandidateRegistryPort`. Remove `promote_to_champion`. The only mutable alias API belongs to the separate legacy `MLflowReleaseRegistry`. |
| Dagster | `synthaml_recommended_release` replaces `synthaml_active_release`. It checks the recommendation and returns a candidate ID. No release credentials belong on this asset. |
| Overlay demo | Reads the full cohort so missing outcomes cannot silently change the holdout. It writes candidate evidence and no active release. |
| Dummy imbalance | `train_candidate_bundle` replaces `train_and_promote`. `mle-train` and the daily Dagster assets only stage bundles. To inspect one trusted local bundle, run `ARTIFACT_DIR=<printed candidate_directory> mle-serve` with the actual directory substituted. The runtime verifies model bytes against the manifest before loading. Only use joblib from trusted sources. |

The candidate interface reduces accidental writes. Real isolation needs separate credentials and storage permissions. The existing single-writer `ReleaseController` is a legacy adapter that assumes a separately authorized caller. It does not validate an approval itself. Do not use it as a parallel writer to the journal. The local hosting smoke publishes a fixed fixture in its own output directory and never trains.

## Refusal checks

* Reject invalid metric bounds and tolerances at construction. Deny a recommendation for missing required metrics, invalid candidate or incumbent values, arithmetic overflow or missing incumbent evidence on a regression gate.
* Freeze the chronological split without looking at classes. Keep tied evaluations together and fit only with labels available by the last training instant. A pending validation outcome or one-class partition holds the candidate before registration.
* A tiny current cohort yields `no_data`. Invalid drift counts, inconsistent maturity counts, absent required evidence and unavailable class support cannot yield `healthy`.

Run the policy checks in the core development environment with `python -m pytest tests/synthaml_overlay/test_evidence_guards.py tests/synthaml_overlay/test_release_controller.py`. These tests use no MLflow service.
