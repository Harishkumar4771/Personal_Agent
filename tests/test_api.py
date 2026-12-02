"""End-to-end API tests covering dashboard, approval flow, idempotency, and demo reset."""

from fastapi.testclient import TestClient

from app.main import app


def test_dashboard_and_approval_lifecycle() -> None:
    with TestClient(app) as client:
        reset = client.post("/api/demo/reset")
        assert reset.status_code == 200
        data = reset.json()

        assert data["brief"]["items_triaged"] == 5
        assert data["brief"]["recoverable_refunds_usd"] == 280.0
        assert len(data["intents"]) == 5
        assert len(data["vault"]) >= 6

        # Home page & static assets serve cleanly
        assert client.get("/").status_code == 200
        assert client.get("/static/artifacts/form_preview_SKY94K.svg").status_code == 200

        # Blocked phishing wire cannot be approved (403)
        blocked = client.post(
            "/api/approvals/intent-mail-003/decide",
            json={"decision": "approve"},
        )
        assert blocked.status_code == 403

        # Approve normal FiberWave bill once -> executed, second attempt -> 409 idempotency guard
        first_pay = client.post(
            "/api/approvals/intent-mail-004/decide",
            json={"decision": "approve"},
        )
        assert first_pay.status_code == 200
        assert first_pay.json()["intent"]["status"] == "executed"

        dup_pay = client.post(
            "/api/approvals/intent-mail-004/decide",
            json={"decision": "approve"},
        )
        assert dup_pay.status_code == 409

        # Clean reset after test
        assert client.post("/api/demo/reset").status_code == 200
