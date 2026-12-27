from __future__ import annotations

from datetime import UTC, datetime

from fastapi.testclient import TestClient

from mle_platform.projects.synthaml.service import create_app
from mle_platform.serving.contracts import ScoreRequest, ScoreResponse, ServingStatus


class FakeApplication:
    @property
    def manifests(self):
        return self

    def load_active(self):
        return object()

    def score(self, request: ScoreRequest) -> ScoreResponse:
        return ScoreResponse(
            request_id="request-1",
            entity_id=request.entity_id,
            evaluation_timestamp=request.evaluation_timestamp,
            status=ServingStatus.MANUAL_REVIEW,
            reason="test fallback",
        )


def test_health_and_prediction_transport() -> None:
    with TestClient(create_app(lambda: FakeApplication())) as client:
        assert client.get("/health/live").status_code == 200
        assert client.get("/health/ready").status_code == 200
        response = client.post(
            "/predict",
            json={
                "entity_id": 1,
                "evaluation_timestamp": datetime(2025, 1, 1, tzinfo=UTC).isoformat(),
            },
        )
        assert response.status_code == 200
        assert response.json()["status"] == "manual_review"


def test_readiness_refuses_unsettled_alias_and_future_evaluation():
    from datetime import timedelta

    class Paused(FakeApplication):
        def load_active(self):
            raise RuntimeError("recovery")

    with TestClient(create_app(Paused)) as client:
        assert client.get("/health/live").status_code == 200
        assert client.get("/health/ready").status_code == 503
        future = (datetime.now(UTC) + timedelta(days=1)).isoformat()
        assert (
            client.post(
                "/predict", json={"entity_id": 1, "evaluation_timestamp": future}
            ).status_code
            == 422
        )
