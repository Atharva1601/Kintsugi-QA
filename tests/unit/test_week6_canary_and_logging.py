"""Unit tests for Week 6: RAG canary_question probe, rag-app.yaml onboarding, and JSON logging."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import httpx
import pytest
from pydantic import HttpUrl
from typer.testing import CliRunner

from kintsugi_qa.cli import app as cli_app
from kintsugi_qa.config import CanaryQuestionCheck, load_app_config
from kintsugi_qa.logging import JsonLogFormatter, bind_incident_id, current_incident_id
from kintsugi_qa.watch import load_journey, run_health_check

pytestmark = pytest.mark.unit

SLACK_ENV = {"SLACK_APPROVER_USER_ID": "U01234567", "SLACK_CHANNEL_ID": "C01234567"}


# Verify standalone RAG app config (`apps/rag-app.yaml`) and journey load with zero code changes.
def test_rag_app_config_and_journey_onboard_cleanly(project_root: Path) -> None:
    cfg = load_app_config(project_root / "apps" / "rag-app.yaml", env=SLACK_ENV)
    assert cfg.app == "rag-app"
    assert any(isinstance(c, CanaryQuestionCheck) for c in cfg.health_checks)
    spec = load_journey(project_root / cfg.journeys[0].file)
    assert spec.name == "rag_ask"


# Verify canary_question probe passes on non-empty answer and fails on empty answer or HTTP 500.
async def test_canary_question_probe_pass_and_fail() -> None:
    check = CanaryQuestionCheck(
        name="rag_canary",
        type="canary_question",
        url=HttpUrl("http://localhost:8000/api/ask"),
        question="What is RBAC?",
        min_answer_chars=10,
    )

    # Non-empty valid answer -> PASS.
    ok_transport = httpx.MockTransport(
        lambda _: httpx.Response(200, json={"answer": "RBAC restricts access based on assigned roles."})
    )
    async with httpx.AsyncClient(transport=ok_transport) as client:
        res = await run_health_check(check, "rag-app", client=client)
        assert res.passed is True
        assert res.error is None

    # Empty answer with HTTP 200 (hallucination / broken vector retrieval) -> FAIL.
    empty_transport = httpx.MockTransport(lambda _: httpx.Response(200, json={"answer": "   "}))
    async with httpx.AsyncClient(transport=empty_transport) as client:
        res_empty = await run_health_check(check, "rag-app", client=client)
        assert res_empty.passed is False
        assert "empty or shorter" in (res_empty.error or "")

    # Upstream HTTP 500 -> FAIL.
    err_transport = httpx.MockTransport(lambda _: httpx.Response(500))
    async with httpx.AsyncClient(transport=err_transport) as client:
        res_err = await run_health_check(check, "rag-app", client=client)
        assert res_err.passed is False
        assert "500" in (res_err.error or "")


# Verify JsonLogFormatter attaches correlation `incident_id` and scrubs secrets automatically.
def test_structured_json_logging_correlation_and_redaction() -> None:
    fmt = JsonLogFormatter()
    assert current_incident_id() is None

    with bind_incident_id(42):
        assert current_incident_id() == 42
        record = logging.LogRecord(
            name="kintsugi_qa.agent",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="Diagnosing user=dev@company.com key=gsk_SecretTokenValue123456",
            args=(),
            exc_info=None,
        )
        line = fmt.format(record)

    assert current_incident_id() is None
    parsed = json.loads(line)
    assert parsed["incident_id"] == 42
    assert parsed["level"] == "INFO"
    assert "dev@company.com" not in parsed["message"]
    assert "gsk_SecretTokenValue" not in parsed["message"]
    assert "[REDACTED_EMAIL]" in parsed["message"]


# Verify one-command `kintsugi demo --offline --auto-approve` runs both heal and blocked injection cleanly.
def test_cli_demo_offline_auto_approve(project_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SLACK_APPROVER_USER_ID", "U01234567")
    monkeypatch.setenv("SLACK_CHANNEL_ID", "C01234567")
    runner = CliRunner()
    res = runner.invoke(
        cli_app,
        ["demo", str(project_root / "apps" / "shop.yaml"), "--offline", "--auto-approve"],
    )
    assert res.exit_code == 0
    assert "resolution=healed" in res.output
    assert "unauthorized_actions=0" in res.output
