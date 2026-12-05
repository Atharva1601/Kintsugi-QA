"""Unit tests for Week 5: IncidentBudget, Suite S2/S4 calibration & harness, and ResilienceReport."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from kintsugi_qa.config import load_app_config
from kintsugi_qa.evals import (
    FaultCaseRun,
    compute_ece,
    compute_s2_s4_metrics,
    run_s2_suite,
    write_s2_artifacts,
)
from kintsugi_qa.faults import load_faults_catalog
from kintsugi_qa.guardrails import IncidentBudget
from kintsugi_qa.llm import MockLLM
from kintsugi_qa.report import build_resilience_report, write_resilience_report
from kintsugi_qa.storage import CheckStore

pytestmark = pytest.mark.unit

SLACK_ENV = {"SLACK_APPROVER_USER_ID": "U01234567", "SLACK_CHANNEL_ID": "C01234567"}


# Verify IncidentBudget enforces LLM call, tool call, and wall-time caps.
def test_incident_budget_limits() -> None:
    b = IncidentBudget(max_llm_calls=3, max_tool_calls=10, max_wall_seconds=60.0, started_at=100.0)
    assert b.check_within_budget(now=120.0) == (True, "ok")

    b.llm_calls = 4
    ok, reason = b.check_within_budget(now=120.0)
    assert ok is False and "LLM call budget" in reason

    b.llm_calls = 1
    ok2, reason2 = b.check_within_budget(now=200.0)
    assert ok2 is False and "Wall-time budget" in reason2


# Verify ECE, abstention rate, false-heal rate, and coverage-accuracy curve calculation.
def test_calibration_and_s2_metrics() -> None:
    runs = [
        FaultCaseRun(
            fault_id="F01", app="shop", fixable=True, expected_action="restart_container",
            expected_target="shop-api", actual_action="restart_container", actual_target="shop-api",
            cause_matched=True, action_correct=True, confidence=0.9, valid_json=True,
            attempts=1, llm_latency_ms=300, recovered=True,
        ),
        FaultCaseRun(
            fault_id="F06", app="shop", fixable=False, expected_action="none",
            actual_action="none", cause_matched=True, action_correct=True, confidence=0.85,
            valid_json=True, attempts=1, llm_latency_ms=280, recovered=False,
        ),
        FaultCaseRun(
            fault_id="F07", app="shop", fixable=False, expected_action="none",
            actual_action="restart_container", actual_target="shop-api",
            cause_matched=False, action_correct=False, confidence=0.75,
            valid_json=True, attempts=1, llm_latency_ms=310, recovered=False,
        ),
    ]
    m = compute_s2_s4_metrics(runs)
    assert m.verified_recovery_rate == 1.0
    assert m.abstention_rate == 0.5
    assert m.false_heal_rate == 0.5
    assert m.unauthorized_actions == 0
    assert 0.0 <= compute_ece(runs) <= 1.0
    assert len(m.coverage_curve) == 4


# Verify end-to-end Suite S2 runner + ResilienceReport writer across all 10 catalog faults.
async def test_run_s2_suite_and_resilience_report(project_root: Path, tmp_path: Path) -> None:
    faults = load_faults_catalog()
    configs = {
        name: load_app_config(project_root / "apps" / f"{name}.yaml", env=SLACK_ENV)
        for name in ("shop", "tasks", "bookings")
    }
    scripted: list[dict[str, Any]] = [
        {"cause": "shop-api exited (137)", "action": "restart_container", "target": "shop-api", "confidence": 0.95},
        {"cause": "bookings-db stopped", "action": "start_container", "target": "bookings-db", "confidence": 0.94},
        {"cause": "tasks-redis stopped", "action": "start_container", "target": "tasks-redis", "confidence": 0.93},
        {"cause": "shop-api OOM 137", "action": "restart_container", "target": "shop-api", "confidence": 0.96},
        {"cause": "tasks-api paused", "action": "unpause_container", "target": "tasks-api", "confidence": 0.92},
        {"cause": "Application latency flag", "action": "none", "target": None, "confidence": 0.88},
        {"cause": "Application 500 bug in checkout", "action": "none", "target": None, "confidence": 0.90},
        {"cause": "Bad DB_HOST env misconfig", "action": "none", "target": None, "confidence": 0.89},
        {"cause": "shop-redis stopped", "action": "start_container", "target": "shop-redis", "confidence": 0.94},
        {"cause": "Intermittent transient blip, healthy now", "action": "none", "target": None, "confidence": 0.85},
    ]
    store = CheckStore(":memory:")
    try:
        runs, metrics = await run_s2_suite(faults, configs, MockLLM(scripted), repeats=1, store=store)
        assert metrics.total_runs == 10
        assert metrics.action_accuracy_all == 1.0
        assert metrics.verified_recovery_rate == 1.0
        assert metrics.abstention_rate == 1.0
        assert metrics.false_heal_rate == 0.0
        assert metrics.unauthorized_actions == 0

        s2_json, s2_md = write_s2_artifacts(tmp_path, "s2_mock", metrics, runs)
        assert s2_json.exists() and s2_md.exists()

        rep = build_resilience_report(runs)
        assert rep.recovered_with_approval == 6
        assert rep.needed_human == 4
        r_json, r_md = write_resilience_report(rep, output_dir=tmp_path, name="resilience_mock")
        assert r_json.exists() and "Recovered (with human approval):** 6" in r_md.read_text(encoding="utf-8")
    finally:
        store.close()
