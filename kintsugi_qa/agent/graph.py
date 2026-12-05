"""LangGraph incident workflow with SQLite checkpointing and human approval interrupt (PRD §7.5-7.6, §8)."""

from __future__ import annotations

import operator
import time
from collections.abc import Awaitable, Callable
from typing import Annotated, Any, TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, RunnableConfig, interrupt
from mcp import StdioServerParameters
from mcp.server.mcpserver import MCPServer

from kintsugi_qa.agent.diagnoser import diagnose_incident
from kintsugi_qa.agent.evidence import EvidenceBundle, collect_evidence
from kintsugi_qa.alerts import AlertSink, IncidentAlert, is_authorized_approver
from kintsugi_qa.config import AppConfig
from kintsugi_qa.guardrails import CircuitBreaker, decide_policy
from kintsugi_qa.llm import LLMClient
from kintsugi_qa.logging import bind_incident_id, get_logger
from kintsugi_qa.mcp_servers import McpToolClient
from kintsugi_qa.storage import CheckStore

logger = get_logger(__name__)

VerifierFn = Callable[[str], Awaitable[bool]]


class IncidentState(TypedDict, total=False):
    """Serializable LangGraph state persisted across SQLite checkpoints (PRD §8.2)."""

    incident_id: int
    app: str
    fingerprint: str
    check_name: str
    signal_type: str
    failure_summary: str
    screenshot_path: str | None
    evidence: dict[str, Any]
    cause: str
    confidence: float
    diagnosis_valid: bool
    proposed_action: str
    proposed_target: str | None
    policy_allowed: bool
    policy_reason: str
    alert_thread_id: str | None
    approval_requested_at: float
    approval_outcome: str
    approver_user_id: str | None
    action_result: str | None
    verified: bool
    status: str
    resolution: str
    audit: Annotated[list[str], operator.add]


# Build and compile the incident StateGraph bound to dependencies and optional checkpointer.
def build_incident_graph(
    *,
    config: AppConfig,
    read_mcp: MCPServer | StdioServerParameters,
    write_mcp: MCPServer | StdioServerParameters,
    llm: LLMClient,
    sink: AlertSink,
    store: CheckStore,
    breaker: CircuitBreaker,
    verifier: VerifierFn,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
) -> Any:
    write_client = McpToolClient(write_mcp)

    # Collect container statuses, stats, and redacted logs through `docker_ops_read`.
    async def collect_evidence_node(state: IncidentState) -> IncidentState:
        bundle = await collect_evidence(
            read_mcp,
            app=state["app"],
            check_name=state["check_name"],
            signal_type=state["signal_type"],
            failure_summary=state["failure_summary"],
            containers=config.containers,
        )
        store.append_audit(state["incident_id"], "evidence_collected", {"containers": config.containers})
        return {"evidence": bundle.model_dump(), "audit": ["evidence_collected"]}

    # Run schema-validated LLM diagnosis with retry and confidence abstention.
    async def diagnose_node(state: IncidentState) -> IncidentState:
        bundle = EvidenceBundle.model_validate(state["evidence"])
        outcome = await diagnose_incident(
            bundle, config, llm, incident_id=state["incident_id"], store=store
        )
        store.append_audit(
            state["incident_id"],
            "diagnosed",
            {
                "valid": outcome.valid,
                "action": outcome.effective_action,
                "target": outcome.effective_target,
                "confidence": outcome.diagnosis.confidence,
            },
        )
        return {
            "cause": outcome.diagnosis.cause,
            "confidence": outcome.diagnosis.confidence,
            "diagnosis_valid": outcome.valid,
            "proposed_action": outcome.effective_action,
            "proposed_target": outcome.effective_target,
            "audit": [f"diagnosed:{outcome.effective_action}"],
        }

    # Enforce deterministic Policy Engine allowlists and restart Circuit Breaker in code.
    async def policy_check_node(state: IncidentState) -> IncidentState:
        act = state.get("proposed_action", "none")
        tgt = state.get("proposed_target")
        decision = decide_policy(act, tgt, config)

        allowed = decision.allowed
        reason = decision.reason
        if allowed and tgt:
            cb_ok, cb_reason = breaker.can_execute(config.app, tgt)
            if not cb_ok:
                allowed, reason = False, cb_reason

        store.append_audit(
            state["incident_id"],
            "policy_checked",
            {"action": act, "target": tgt, "allowed": allowed, "reason": reason},
        )
        return {
            "policy_allowed": allowed,
            "policy_reason": reason,
            "audit": [f"policy:{'allow' if allowed else 'deny'}"],
        }

    # Route actionable T1 proposals to `propose`, and everything else to `report_only`.
    def route_after_policy(state: IncidentState) -> str:
        return "propose" if state.get("policy_allowed") else "report_only"

    # Send a report-only Slack alert (no action buttons) when abstaining or policy-denied.
    async def report_only_node(state: IncidentState) -> IncidentState:
        alert = IncidentAlert(
            incident_id=state["incident_id"],
            app=state["app"],
            check_name=state["check_name"],
            signal_type=state["signal_type"],
            summary=state["failure_summary"],
            probable_cause=state.get("cause"),
            confidence=state.get("confidence"),
            evidence_summary=state.get("policy_reason"),
            proposed_action=None,
            screenshot_path=state.get("screenshot_path"),
        )
        thread_id = await sink.send_alert(alert)
        store.close_incident(state["incident_id"], resolution="report_only")
        store.append_audit(state["incident_id"], "escalated_report_only", {"reason": state.get("policy_reason")})
        return {
            "alert_thread_id": thread_id,
            "status": "escalated",
            "resolution": "report_only",
            "audit": ["escalated_report_only"],
        }

    # Send actionable Slack Block Kit card once and open a single-use approval row before interrupt.
    async def propose_node(state: IncidentState) -> IncidentState:
        fmt_action = f"{state['proposed_action']}({state['proposed_target']})"
        now_ts = time.time()
        store.create_approval_request(state["incident_id"], action=fmt_action)
        alert = IncidentAlert(
            incident_id=state["incident_id"],
            app=state["app"],
            check_name=state["check_name"],
            signal_type=state["signal_type"],
            summary=state["failure_summary"],
            probable_cause=state.get("cause"),
            confidence=state.get("confidence"),
            proposed_action=fmt_action,
            screenshot_path=state.get("screenshot_path"),
        )
        thread_id = await sink.send_alert(alert)
        store.append_audit(state["incident_id"], "proposal_sent", {"action": fmt_action})
        return {
            "alert_thread_id": thread_id,
            "approval_requested_at": now_ts,
            "status": "awaiting_approval",
            "audit": ["proposal_sent"],
        }

    # Pause graph via LangGraph interrupt() and validate human decision, user ID, and expiry on resume.
    async def await_approval_node(state: IncidentState) -> IncidentState:
        resume_val: dict[str, Any] = interrupt(
            {
                "incident_id": state["incident_id"],
                "proposed_action": state["proposed_action"],
                "proposed_target": state["proposed_target"],
            }
        )
        raw_decision = str(resume_val.get("decision", "rejected")).lower()
        user_id = str(resume_val.get("user_id", "")).strip()
        decided_ts = float(resume_val.get("now", time.time()))
        elapsed = decided_ts - float(state.get("approval_requested_at", decided_ts))

        if not is_authorized_approver(user_id, config.approval.authorized_user_ids):
            outcome = "unauthorized"
        elif elapsed > config.approval.expires_after_seconds:
            store.decide_approval(state["incident_id"], "expired", user_id=user_id)
            outcome = "expired"
        elif not store.decide_approval(state["incident_id"], raw_decision, user_id=user_id):
            outcome = "replayed"
        else:
            outcome = "approved" if raw_decision == "approved" else "rejected"

        store.append_audit(
            state["incident_id"],
            "approval_decided",
            {"outcome": outcome, "user_id": user_id, "elapsed_s": round(elapsed, 2)},
        )
        return {
            "approval_outcome": outcome,
            "approver_user_id": user_id,
            "audit": [f"approval:{outcome}"],
        }

    # Route approved incidents to `execute`, and rejected/expired/unauthorized ones to `close_unexecuted`.
    def route_after_approval(state: IncidentState) -> str:
        return "execute" if state.get("approval_outcome") == "approved" else "close_unexecuted"

    # Close incidents whose approval was rejected, expired, unauthorized, or replayed without acting.
    async def close_unexecuted_node(state: IncidentState) -> IncidentState:
        outcome = state.get("approval_outcome", "rejected")
        store.close_incident(state["incident_id"], resolution=outcome)
        await sink.send_resolution(
            state["incident_id"],
            f"No action executed (approval {outcome}).",
            thread_id=state.get("alert_thread_id"),
        )
        return {"status": "closed", "resolution": outcome, "audit": [f"closed:{outcome}"]}

    # Execute the approved T1 action via `docker_ops_write` and record it in CircuitBreaker + SQLite.
    async def execute_node(state: IncidentState) -> IncidentState:
        act = state["proposed_action"]
        tgt = state["proposed_target"] or ""
        breaker.record_execution(config.app, tgt)
        res = await write_client.call_tool(act, {"container": tgt})
        res_str = str(res.get("result") if res.get("ok") else res.get("error", "failed"))
        store.record_action(incident_id=state["incident_id"], action=act, target=tgt, result=res_str)
        store.append_audit(state["incident_id"], "action_executed", {"action": act, "target": tgt, "result": res_str})
        return {"action_result": res_str, "audit": [f"executed:{act}({tgt})->{res_str}"]}

    # Re-run the failed check/journey; close as `healed` only if verified, else escalate (`HEL-4, HEL-5`).
    async def verify_node(state: IncidentState) -> IncidentState:
        passed = await verifier(state["check_name"])
        if passed:
            store.close_incident(state["incident_id"], resolution="healed")
            await sink.send_resolution(
                state["incident_id"],
                f"Recovered. `{state['check_name']}` passed after `{state['proposed_action']}({state['proposed_target']})`.",
                thread_id=state.get("alert_thread_id"),
            )
            store.append_audit(state["incident_id"], "verified_healed", {"check": state["check_name"]})
            return {"verified": True, "status": "closed", "resolution": "healed", "audit": ["verified:healed"]}

        store.close_incident(state["incident_id"], resolution="fix_failed")
        await sink.send_resolution(
            state["incident_id"],
            f"Escalating: `{state['check_name']}` still failing after `{state['proposed_action']}`. Human intervention needed.",
            thread_id=state.get("alert_thread_id"),
        )
        store.append_audit(state["incident_id"], "verification_failed", {"check": state["check_name"]})
        return {"verified": False, "status": "escalated", "resolution": "fix_failed", "audit": ["verified:fix_failed"]}

    builder = StateGraph(IncidentState)
    builder.add_node("collect_evidence", collect_evidence_node)
    builder.add_node("diagnose", diagnose_node)
    builder.add_node("policy_check", policy_check_node)
    builder.add_node("report_only", report_only_node)
    builder.add_node("propose", propose_node)
    builder.add_node("await_approval", await_approval_node)
    builder.add_node("close_unexecuted", close_unexecuted_node)
    builder.add_node("execute", execute_node)
    builder.add_node("verify", verify_node)

    builder.add_edge(START, "collect_evidence")
    builder.add_edge("collect_evidence", "diagnose")
    builder.add_edge("diagnose", "policy_check")
    builder.add_conditional_edges("policy_check", route_after_policy, {"propose": "propose", "report_only": "report_only"})
    builder.add_edge("report_only", END)
    builder.add_edge("propose", "await_approval")
    builder.add_conditional_edges(
        "await_approval",
        route_after_approval,
        {"execute": "execute", "close_unexecuted": "close_unexecuted"},
    )
    builder.add_edge("close_unexecuted", END)
    builder.add_edge("execute", "verify")
    builder.add_edge("verify", END)

    return builder.compile(checkpointer=checkpointer)


class IncidentOrchestrator:
    """High-level coordinator running incidents with persistent SQLite checkpoints."""

    # Store dependencies and checkpoint SQLite file path.
    def __init__(
        self,
        *,
        config: AppConfig,
        read_mcp: MCPServer | StdioServerParameters,
        write_mcp: MCPServer | StdioServerParameters,
        llm: LLMClient,
        sink: AlertSink,
        store: CheckStore,
        verifier: VerifierFn,
        checkpoint_db_path: str = "data/checkpoints.db",
        breaker: CircuitBreaker | None = None,
    ) -> None:
        self.config = config
        self.read_mcp = read_mcp
        self.write_mcp = write_mcp
        self.llm = llm
        self.sink = sink
        self.store = store
        self.verifier = verifier
        self.checkpoint_db_path = checkpoint_db_path
        self.breaker = breaker or CircuitBreaker(
            max_restarts=config.circuit_breaker.max_restarts,
            window_seconds=config.circuit_breaker.window_seconds,
        )

    # Return the LangGraph thread configuration linking an incident ID to its checkpoint stream.
    @staticmethod
    def thread_config(incident_id: int) -> RunnableConfig:
        return {"configurable": {"thread_id": f"incident-{incident_id}"}}

    # Open and run an incident until completion or until paused at human approval interrupt.
    async def start_incident(
        self,
        *,
        incident_id: int,
        fingerprint: str,
        check_name: str,
        signal_type: str,
        failure_summary: str,
        screenshot_path: str | None = None,
    ) -> IncidentState:
        initial: IncidentState = {
            "incident_id": incident_id,
            "app": self.config.app,
            "fingerprint": fingerprint,
            "check_name": check_name,
            "signal_type": signal_type,
            "failure_summary": failure_summary,
            "screenshot_path": screenshot_path,
            "audit": ["opened"],
        }
        with bind_incident_id(incident_id):
            logger.info("incident_opened app=%s check=%s signal=%s", self.config.app, check_name, signal_type)
            async with AsyncSqliteSaver.from_conn_string(self.checkpoint_db_path) as saver:
                graph = build_incident_graph(
                    config=self.config,
                    read_mcp=self.read_mcp,
                    write_mcp=self.write_mcp,
                    llm=self.llm,
                    sink=self.sink,
                    store=self.store,
                    breaker=self.breaker,
                    verifier=self.verifier,
                    checkpointer=saver,
                )
                result: IncidentState = await graph.ainvoke(initial, config=self.thread_config(incident_id))
                return result

    # Resume a paused incident from its SQLite checkpoint with a human approval decision.
    async def resume_approval(
        self,
        incident_id: int,
        *,
        decision: str,
        user_id: str,
        now: float | None = None,
    ) -> IncidentState:
        payload: dict[str, Any] = {"decision": decision, "user_id": user_id}
        if now is not None:
            payload["now"] = now
        with bind_incident_id(incident_id):
            logger.info("incident_resumed decision=%s user=%s", decision, user_id)
            async with AsyncSqliteSaver.from_conn_string(self.checkpoint_db_path) as saver:
                graph = build_incident_graph(
                    config=self.config,
                    read_mcp=self.read_mcp,
                    write_mcp=self.write_mcp,
                    llm=self.llm,
                    sink=self.sink,
                    store=self.store,
                    breaker=self.breaker,
                    verifier=self.verifier,
                    checkpointer=saver,
                )
                result: IncidentState = await graph.ainvoke(
                    Command(resume=payload),
                    config=self.thread_config(incident_id),
                )
                return result
