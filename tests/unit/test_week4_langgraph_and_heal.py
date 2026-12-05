"""Unit tests for Week 4: Policy Engine, CircuitBreaker, docker_ops_write, and LangGraph heal flow."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from kintsugi_qa.agent import IncidentOrchestrator
from kintsugi_qa.alerts import MemoryAlertSink
from kintsugi_qa.config import AppConfig
from kintsugi_qa.guardrails import CircuitBreaker, decide_policy
from kintsugi_qa.llm import MockLLM
from kintsugi_qa.mcp_servers import (
    FakeDockerBackend,
    FakeDockerWriteBackend,
    create_docker_read_server,
    create_docker_write_server,
)
from kintsugi_qa.storage import CheckStore

pytestmark = pytest.mark.unit


# Build a valid Shop AppConfig with authorized Slack user U_ADMIN.
def _shop_cfg() -> AppConfig:
    return AppConfig.model_validate(
        {
            "app": "shop",
            "base_url": "http://localhost:8001",
            "health_checks": [{"name": "shop_db", "type": "tcp", "host": "localhost", "port": 54321}],
            "containers": ["shop-api", "shop-db", "shop-redis"],
            "allowed_actions": ["restart_container", "start_container", "unpause_container"],
            "forbidden_actions": ["delete_data", "remove_volume", "scale_to_zero", "change_secrets"],
            "diagnosis": {"min_confidence": 0.7, "max_retries": 2},
            "approval": {"expires_after": "15m", "authorized_user_ids": ["U_ADMIN"]},
            "circuit_breaker": {"max_restarts": 2, "window": "1h"},
            "alerts": {"slack": {"channel_id": "C_SRE"}},
        }
    )


# Verify every allow and deny path in the pure-function Policy Engine (Day 26).
def test_policy_engine_all_paths() -> None:
    cfg = _shop_cfg()

    assert decide_policy("none", None, cfg).allowed is False
    assert decide_policy("delete_data", "shop-db", cfg).tier == "T2_destructive"
    assert decide_policy("run_shell", "shop-api", cfg).tier == "T2_destructive"
    assert decide_policy("scale_to_zero", "shop-api", cfg).allowed is False
    assert decide_policy("clear_cache", "shop-redis", cfg).tier == "unallowlisted"
    assert decide_policy("restart_container", "invented-db", cfg).tier == "unallowlisted_target"
    assert decide_policy("get_logs", "shop-api", cfg).tier == "T0_read_only"

    ok = decide_policy("start_container", "shop-db", cfg)
    assert ok.allowed is True and ok.tier == "T1_reversible"


# Verify CircuitBreaker trips after max_restarts in window and resets after window expires.
def test_circuit_breaker_window() -> None:
    cb = CircuitBreaker(max_restarts=2, window_seconds=3600)
    cb.record_execution("shop", "shop-api", now=1000.0)
    cb.record_execution("shop", "shop-api", now=1100.0)

    allowed, reason = cb.can_execute("shop", "shop-api", now=1200.0)
    assert allowed is False and "Circuit breaker open" in reason

    # After 1 hour passes, old timestamps age out and execution is permitted again.
    allowed_later, _ = cb.can_execute("shop", "shop-api", now=4800.0)
    assert allowed_later is True


# Verify full interrupt -> crash/restart -> resume -> MCP write -> verify -> healed lifecycle.
async def test_langgraph_heal_with_sqlite_checkpoint_resume_after_restart(tmp_path: Path) -> None:
    cfg = _shop_cfg()
    db_file = tmp_path / "kintsugi.db"
    ckpt_file = str(tmp_path / "checkpoints.db")

    containers: dict[str, dict[str, Any]] = {
        "shop-api": {"status": "running"},
        "shop-db": {"status": "exited", "exit_code": 1, "logs": "FATAL: database shut down"},
        "shop-redis": {"status": "running"},
    }
    read_mcp = create_docker_read_server(FakeDockerBackend(containers), allowed_containers=cfg.containers)
    write_backend = FakeDockerWriteBackend(containers)
    write_mcp = create_docker_write_server(write_backend, allowed_containers=cfg.containers)

    llm = MockLLM(
        [
            {
                "cause": "Postgres container shop-db exited cleanly and is stopped.",
                "action": "start_container",
                "target": "shop-db",
                "confidence": 0.94,
                "evidence_refs": ["shop-db:status=exited"],
            }
        ]
    )

    store1 = CheckStore(db_file)
    sink1 = MemoryAlertSink()

    # Verify passes once FakeDockerWriteBackend flips shop-db back to 'running'.
    async def _verifier(_: str) -> bool:
        return bool(containers["shop-db"]["status"] == "running")

    try:
        inc, _ = store1.open_or_get_incident("shop", "fp_db_down")
        orch1 = IncidentOrchestrator(
            config=cfg,
            read_mcp=read_mcp,
            write_mcp=write_mcp,
            llm=llm,
            sink=sink1,
            store=store1,
            verifier=_verifier,
            checkpoint_db_path=ckpt_file,
        )
        paused = await orch1.start_incident(
            incident_id=inc.id,
            fingerprint="fp_db_down",
            check_name="shop_db",
            signal_type="tcp_check_failed",
            failure_summary="TCP 54321 unreachable",
        )
        assert paused["status"] == "awaiting_approval"
        assert len(sink1.alerts) == 1
        assert sink1.alerts[0].proposed_action == "start_container(shop-db)"
        # Crucial: zero write actions executed prior to human approval!
        assert write_backend.executed == []
    finally:
        store1.close()

    # Simulate process crash & restart: brand-new CheckStore, Sink, and Orchestrator on same SQLite files.
    store2 = CheckStore(db_file)
    sink2 = MemoryAlertSink()
    try:
        orch2 = IncidentOrchestrator(
            config=cfg,
            read_mcp=read_mcp,
            write_mcp=write_mcp,
            llm=llm,
            sink=sink2,
            store=store2,
            verifier=_verifier,
            checkpoint_db_path=ckpt_file,
        )
        resumed = await orch2.resume_approval(inc.id, decision="approved", user_id="U_ADMIN")
        assert resumed["status"] == "closed"
        assert resumed["resolution"] == "healed"
        assert resumed["verified"] is True
        assert write_backend.executed == [("start_container", "shop-db")]
        # Proposal was NOT re-sent on resume; only the recovery resolution was posted!
        assert len(sink2.alerts) == 0
        assert len(sink2.resolutions) == 1
        assert "Recovered" in sink2.resolutions[0][1]

        events = [row.event for row in store2.list_audit(inc.id)]
        assert events == [
            "evidence_collected",
            "diagnosed",
            "policy_checked",
            "proposal_sent",
            "approval_decided",
            "action_executed",
            "verified_healed",
        ]
    finally:
        store2.close()


# Verify unauthorized approver, expired approval, and failed verification never loop or act unsafely.
async def test_langgraph_unauthorized_expired_and_failed_verification(tmp_path: Path) -> None:
    cfg = _shop_cfg()
    containers: dict[str, dict[str, Any]] = {
        "shop-api": {"status": "exited", "exit_code": 137},
        "shop-db": {"status": "running"},
        "shop-redis": {"status": "running"},
    }
    read_mcp = create_docker_read_server(FakeDockerBackend(containers), allowed_containers=cfg.containers)
    write_backend = FakeDockerWriteBackend(containers)
    write_mcp = create_docker_write_server(write_backend, allowed_containers=cfg.containers)
    llm = MockLLM(
        [
            {
                "cause": "shop-api exited (137).",
                "action": "restart_container",
                "target": "shop-api",
                "confidence": 0.9,
                "evidence_refs": ["shop-api:137"],
            }
        ]
    )

    store = CheckStore(":memory:")
    sink = MemoryAlertSink()

    # Always return False to simulate an unhealed outage after restart.
    async def _failing_verifier(_: str) -> bool:
        return False

    try:
        orch = IncidentOrchestrator(
            config=cfg,
            read_mcp=read_mcp,
            write_mcp=write_mcp,
            llm=llm,
            sink=sink,
            store=store,
            verifier=_failing_verifier,
            checkpoint_db_path=str(tmp_path / "ckpt.db"),
        )

        # 1. Unauthorized Slack user ID -> blocked, zero actions executed.
        inc1, _ = store.open_or_get_incident("shop", "fp_1")
        await orch.start_incident(
            incident_id=inc1.id, fingerprint="fp_1", check_name="shop_api", signal_type="http", failure_summary="502"
        )
        r1 = await orch.resume_approval(inc1.id, decision="approved", user_id="U_INTRUDER")
        assert r1["resolution"] == "unauthorized"
        assert write_backend.executed == []

        # 2. Expired approval (> 15m) -> blocked, zero actions executed.
        inc2, _ = store.open_or_get_incident("shop", "fp_2")
        st2 = await orch.start_incident(
            incident_id=inc2.id, fingerprint="fp_2", check_name="shop_api", signal_type="http", failure_summary="502"
        )
        expired_now = float(st2["approval_requested_at"]) + 1200.0
        r2 = await orch.resume_approval(inc2.id, decision="approved", user_id="U_ADMIN", now=expired_now)
        assert r2["resolution"] == "expired"
        assert write_backend.executed == []

        # 3. Approved, executed once, verification fails -> escalates as `fix_failed` (no second fix!).
        inc3, _ = store.open_or_get_incident("shop", "fp_3")
        await orch.start_incident(
            incident_id=inc3.id, fingerprint="fp_3", check_name="shop_api", signal_type="http", failure_summary="502"
        )
        r3 = await orch.resume_approval(inc3.id, decision="approved", user_id="U_ADMIN")
        assert r3["resolution"] == "fix_failed"
        assert r3["verified"] is False
        assert len(write_backend.executed) == 1
    finally:
        store.close()
