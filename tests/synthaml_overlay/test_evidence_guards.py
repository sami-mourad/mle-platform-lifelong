from datetime import UTC, datetime
from types import SimpleNamespace

import pandas as pd
import pytest

from mle_platform.monitoring.monitoring_policy import MonitoringDecision, MonitoringPolicy
from mle_platform.projects.synthaml import SynthAMLFeatureContract, SynthAMLTrainingService
from mle_platform.registry.mlflow import MLflowRegistryAdapter
from mle_platform.release.promotion_policy import MetricRequirement, PromotionPolicy

BAD = [float("nan"), float("inf"), float("-inf"), True, None, "0.8", 1.1, -0.1]


@pytest.mark.parametrize("bad", BAD)
def test_malformed_evidence_cannot_recommend_or_clear_monitoring(bad):
    policy = PromotionPolicy([MetricRequirement("validation_f1", minimum=0, maximum_regression=1)])
    for candidate, incumbent in ((bad, 0.8), (0.8, bad)):
        decision = policy.evaluate(
            candidate_metrics={"validation_f1": candidate},
            incumbent_metrics={"validation_f1": incumbent},
        )
        assert not decision.approved
        assert "validation_f1" in decision.reasons[0]
    for metric in ("matured_fraction", "recall"):
        status, reasons = MonitoringPolicy(minimum_recall=0).evaluate(
            current_row_count=50,
            monitored_feature_count=2,
            drifted_feature_count=0,
            summary={"matured_fraction": 1, "recall": 0.8, metric: bad},
        )
        assert status is MonitoringDecision.INVESTIGATE
        assert reasons


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf"), True, "0.5", -0.5])
def test_invalid_policy_constants_are_configuration_errors(bad):
    with pytest.raises(ValueError):
        MetricRequirement("validation_f1", minimum=bad)
    with pytest.raises(ValueError):
        MetricRequirement("loss", maximum=2.0, maximum_regression=bad)
    with pytest.raises(ValueError):
        MonitoringPolicy(minimum_matured_fraction=bad)


@pytest.mark.parametrize(
    "counts,summary",
    [
        ((1, 0, 0), {"matured_fraction": 1}),
        ((1, 2, 1), {"matured_fraction": 1}),
        ((1, -1, 1), {"matured_fraction": 1}),
        ((True, 0, 1), {"matured_fraction": 1}),
        ((1, 0, 1), {}),
        ((1, 0, 1), {"matured_fraction": 0}),
        ((1, 0, 1), {"matured_fraction": 1, "prediction_count": 0}),
        ((1, 0, 1), {"matured_fraction": 1, "roc_auc": None}),
    ],
)
def test_monitoring_cannot_derive_health_from_undefined_support(counts, summary):
    status, reasons = MonitoringPolicy(
        minimum_current_rows=1, minimum_matured_fraction=0, maximum_drifted_feature_fraction=1
    ).evaluate(
        current_row_count=counts[0],
        drifted_feature_count=counts[1],
        monitored_feature_count=counts[2],
        summary=summary,
    )
    assert status is MonitoringDecision.INVESTIGATE
    assert reasons


def test_validation_counts_and_overflow_fail_closed():
    policy = PromotionPolicy([MetricRequirement("loss", maximum=1e308, maximum_regression=1.0)])
    assert not policy.evaluate(
        candidate_metrics={"loss": -1e308}, incumbent_metrics={"loss": 1e308}
    ).approved
    for rows, positives in [(0, 0), (10, 0), (10, 10), (10, 11), (10.5, 1)]:
        assert not policy.evaluate(
            candidate_metrics={
                "loss": 1,
                "validation_rows": rows,
                "positive_validation_rows": positives,
            },
            incumbent_metrics={"loss": 1},
        ).approved


def test_training_retry_has_no_alias_or_controller_access(tmp_path):
    class Registry:
        def __init__(self):
            self.attempts = []

        def train_register_release(self, **kwargs):
            self.attempts.append(kwargs)
            return SimpleNamespace(release_manifest=SimpleNamespace(metrics={"validation_f1": 0.9}))

    registry = Registry()
    contract = SynthAMLFeatureContract.read_json("contracts/synthaml/feature_contract_v4_0_0.json")
    service = SynthAMLTrainingService(
        contract=contract,
        registry=registry,
        promotion_policy=PromotionPolicy([MetricRequirement("validation_f1", minimum=0.8)]),
    )
    for _ in range(2):
        _, decision = service.train_candidate(
            training_table=pd.DataFrame(),
            target_column="target",
            output_directory=tmp_path,
            decision_threshold=0.5,
            label_maturity_cutoff=datetime(2026, 1, 1, tzinfo=UTC),
        )
        assert decision.approved
    assert len(registry.attempts) == 2
    assert all("promote_to_champion" not in args for args in registry.attempts)
    assert not hasattr(service, "release_controller")
    assert not hasattr(MLflowRegistryAdapter, "set_alias")


def test_monitoring_reports_healthy_for_supported_consistent_summary():
    status, reasons = MonitoringPolicy().evaluate(
        current_row_count=50,
        monitored_feature_count=4,
        drifted_feature_count=1,
        summary={
            "prediction_count": 50,
            "matured_prediction_count": 40,
            "pending_prediction_count": 10,
            "matured_fraction": 0.8,
            "recall": 0.7,
        },
    )
    assert status is MonitoringDecision.HEALTHY
    assert reasons == ()
