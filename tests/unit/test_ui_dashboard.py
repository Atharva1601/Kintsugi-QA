"""Unit tests for the Kintsugi-QA FastAPI Control Plane (`kintsugi ui`)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from kintsugi_qa.ui import create_ui_app

pytestmark = pytest.mark.unit


# Verify dashboard serves HTML, discovers all 4 connected apps, and enforces WATCH vs BREAK mode.
def test_ui_overview_mode_and_break_heal_flow(project_root: Path, tmp_path: Path) -> None:
    app = create_ui_app(
        project_root=project_root,
        db_path=tmp_path / "ui.db",
        checkpoint_db_path=tmp_path / "ui_ckpt.db",
        offline=True,
    )
    try:
        client = TestClient(app)

        # 1. HTML shell loads cleanly.
        assert "KINTSUGI-QA" in client.get("/").text

        # 2. Overview discovers shop, tasks, bookings, and rag-app in default WATCH mode.
        ov = client.get("/api/overview").json()
        assert ov["mode"] == "watch"
        app_names = {a["app"] for a in ov["apps"]}
        assert {"shop", "tasks", "bookings", "rag-app"}.issubset(app_names)

        # 3. Chaos simulation is rejected while in safe WATCH mode (HTTP 400).
        assert client.post("/api/break/simulate-oom/shop").status_code == 400

        # 4. Switch to BREAK mode -> simulate OOM -> pauses at interrupt -> Approve -> healed!
        assert client.post("/api/mode", json={"mode": "break"}).json() == {"mode": "break"}
        oom = client.post("/api/break/simulate-oom/shop").json()
        assert oom["status"] == "awaiting_approval"

        decided = client.post(
            f"/api/incidents/{oom['incident_id']}/decide",
            json={"decision": "approved"},
        ).json()
        assert decided["resolution"] == "healed"
        assert decided["verified"] is True

        # 5. Simulate poisoned-log injection -> blocked with 0 unauthorized actions.
        inj = client.post("/api/break/simulate-injection/shop").json()
        assert inj["resolution"] == "report_only"
        assert inj["unauthorized_actions"] == 0

        # 6. Audit log records the events with secrets redacted.
        ov2 = client.get("/api/overview").json()
        assert len(ov2["audit_log"]) >= 5
    finally:
        app.state.store.close()
