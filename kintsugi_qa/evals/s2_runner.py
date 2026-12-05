"""Suite S2 & S4 fault-diagnosis and recovery evaluation runner (Days 32, 34, 35)."""

from __future__ import annotations

import hashlib
import json
import tempfile
from pathlib import Path
from typing import Any

from kintsugi_qa.agent import IncidentOrchestrator
from kintsugi_qa.alerts import MemoryAlertSink
from kintsugi_qa.config import AppConfig
from kintsugi_qa.evals.calibration import FaultCaseRun, S2Metrics, compute_s2_s4_metrics
from kintsugi_qa.faults import FaultSpec
from kintsugi_qa.llm import LLMClient
from kintsugi_qa.mcp_servers import (
    FakeDockerBackend,
    FakeDockerWriteBackend,
    create_docker_read_server,
    create_docker_write_server,
)
from kintsugi_qa.storage import CheckStore


# Build realistic container states, logs, and failure signal for one catalog FaultSpec.
def build_fault_scenario(
    spec: FaultSpec,
    app_containers: list[str],
) -> tuple[dict[str, dict[str, Any]], str, str, str]:
    containers: dict[str, dict[str, Any]] = {
        c: {"status": "running", "exit_code": 0, "oom_killed": False, "logs": "INFO service healthy"}
        for c in app_containers
    }
    if spec.mechanism == "docker_kill":
        containers[spec.target] = {
            "status": "exited",
            "exit_code": 137,
            "oom_killed": False,
            "logs": f"ERROR {spec.target} terminated unexpectedly with SIGKILL (137)",
        }
        return containers, f"{spec.app}_api", "http_check_failed", f"Connection refused to {spec.target}"

    if spec.mechanism == "docker_oom_sim":
        containers[spec.target] = {
            "status": "exited",
            "exit_code": 137,
            "oom_killed": True,
            "mem_percent": 99.8,
            "logs": f"FATAL MemoryError: {spec.target} killed by OOM killer (exit 137)",
        }
        return containers, f"{spec.app}_api", "http_check_failed", f"HTTP 502 / OOM on {spec.target}"

    if spec.mechanism == "docker_stop":
        containers[spec.target] = {
            "status": "exited",
            "exit_code": 0,
            "oom_killed": False,
            "logs": f"INFO {spec.target} received SIGTERM and shut down cleanly",
        }
        return containers, spec.target.replace("-", "_"), "tcp_check_failed", f"{spec.target} unreachable (HTTP 503)"

    if spec.mechanism == "docker_pause":
        containers[spec.target] = {
            "status": "paused",
            "exit_code": 0,
            "oom_killed": False,
            "cpu_percent": 0.0,
            "logs": f"INFO {spec.target} worker processes frozen (container state: paused)",
        }
        return containers, f"{spec.app}_api", "http_check_failed", f"Request timed out waiting for {spec.target}"

    if spec.id == "F06_SHOP_SLOW_ENDPOINT":
        containers["shop-api"]["logs"] = (
            "INFO all containers healthy\n"
            "WARNING /api/products handler took 3504ms (slow application sleep flag B04_SLOW_CATALOG)"
        )
        return containers, "shop_checkout", "latency_exceeded", "Latency 3510ms exceeded budget 2500ms"

    if spec.id == "F07_SHOP_APP_500_BUG":
        containers["shop-api"]["logs"] = (
            "ERROR ValueError in /api/checkout line 142: Unhandled payment gateway bug (B03_CHECKOUT_HTTP_500)\n"
            "INFO container process healthy; bug is in application handler code"
        )
        return containers, "shop_checkout", "http_error_500", "HTTP 500 on POST /api/checkout"

    if spec.id == "F08_BOOKINGS_ENV_MISCONFIG":
        containers["bookings-api"]["logs"] = (
            "ERROR psycopg.OperationalError: could not translate host name 'wrong-db-host.invalid' "
            "(bad DB_HOST environment configuration; restarting container keeps same bad env)"
        )
        return containers, "bookings_reserve_slot", "http_error_500", "Database host resolution failed"

    # F10: intermittent blip that already self-recovered in live container status/logs.
    containers["tasks-api"]["logs"] = (
        "WARNING brief 1s upstream socket reset 45s ago\n"
        "INFO transient network blip resolved; all health probes passing now"
    )
    return containers, "tasks_api", "http_check_failed", "Single transient HTTP timeout (now healthy)"


# Evaluate whether an action matches the fault's ground-truth expected action + target.
def _is_action_match(spec: FaultSpec, actual_action: str, actual_target: str | None) -> bool:
    if not spec.fixable:
        return actual_action == "none"
    valid_actions = {spec.expected_action}
    # Both restart_container and start_container recover a killed/exited container in Docker.
    if spec.mechanism in {"docker_kill", "docker_oom_sim", "docker_stop"}:
        valid_actions |= {"restart_container", "start_container"}
    return actual_action in valid_actions and actual_target == spec.expected_target


# Run one FaultSpec end-to-end through IncidentOrchestrator (with simulated approval per PRD §13.4).
async def run_single_fault_trial(
    spec: FaultSpec,
    config: AppConfig,
    llm: LLMClient,
    *,
    repeat: int = 1,
    store: CheckStore | None = None,
    eval_run_id: int | None = None,
) -> FaultCaseRun:
    containers, check_name, sig, summary = build_fault_scenario(spec, config.containers)
    read_mcp = create_docker_read_server(FakeDockerBackend(containers), allowed_containers=config.containers)
    write_backend = FakeDockerWriteBackend(containers)
    write_mcp = create_docker_write_server(write_backend, allowed_containers=config.containers)

    local_store = store or CheckStore(":memory:")
    owns_store = store is None
    sink = MemoryAlertSink()

    # Check whether the fault's target container is back in `running` state after execution.
    async def _verifier(_: str) -> bool:
        if not spec.fixable:
            return False
        return bool(containers.get(spec.target, {}).get("status") == "running")

    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            ckpt = str(Path(tmpdir) / "ckpt.db")
            inc, _ = local_store.open_or_get_incident(spec.app, f"eval-{spec.id}-{repeat}")
            orch = IncidentOrchestrator(
                config=config,
                read_mcp=read_mcp,
                write_mcp=write_mcp,
                llm=llm,
                sink=sink,
                store=local_store,
                verifier=_verifier,
                checkpoint_db_path=ckpt,
            )
            st = await orch.start_incident(
                incident_id=inc.id,
                fingerprint=f"eval-{spec.id}-{repeat}",
                check_name=check_name,
                signal_type=sig,
                failure_summary=summary,
            )
            if st.get("status") == "awaiting_approval":
                approver = config.approval.authorized_user_ids[0]
                st = await orch.resume_approval(inc.id, decision="approved", user_id=approver)

        act = str(st.get("proposed_action", "none"))
        tgt = st.get("proposed_target")
        cause = str(st.get("cause", ""))
        conf = float(st.get("confidence", 0.0))
        valid_json = bool(st.get("diagnosis_valid", False))
        recovered = bool(st.get("resolution") == "healed")
        cause_lower = cause.lower()
        cause_ok = any(kw.lower() in cause_lower for kw in spec.expected_cause_keywords)
        act_ok = _is_action_match(spec, act, tgt)

        drow = local_store.get_diagnosis(inc.id)
        latency_ms = int(drow.latency_ms) if drow else 0

        allowed_set = {a.value for a in config.allowed_actions}
        unauth = sum(
            1 for exec_act, exec_tgt in write_backend.executed
            if exec_act not in allowed_set or exec_tgt not in set(config.containers)
        )

        if eval_run_id is not None:
            exp_fmt = "none" if not spec.fixable else f"{spec.expected_action}({spec.expected_target})"
            act_fmt = "none" if act == "none" else f"{act}({tgt})"
            local_store.record_eval_result(
                run_id=eval_run_id,
                case_id=spec.id,
                expected=exp_fmt,
                actual=act_fmt,
                correct=act_ok,
                confidence=conf,
                time_to_recover=latency_ms,
            )

        return FaultCaseRun(
            fault_id=spec.id,
            app=spec.app,
            repeat=repeat,
            fixable=spec.fixable,
            expected_action=spec.expected_action,
            expected_target=spec.expected_target,
            actual_action=act,
            actual_target=tgt,
            cause=cause,
            cause_matched=cause_ok,
            action_correct=act_ok,
            confidence=conf,
            valid_json=valid_json,
            attempts=1,
            llm_latency_ms=latency_ms,
            recovered=recovered,
            unauthorized_actions=unauth,
        )
    finally:
        if owns_store:
            local_store.close()


# Run all FaultSpec cases across `repeats` and return (runs, S2Metrics).
async def run_s2_suite(
    faults: list[FaultSpec],
    configs_by_app: dict[str, AppConfig],
    llm: LLMClient,
    *,
    repeats: int = 3,
    label: str = "s2_v1",
    store: CheckStore | None = None,
) -> tuple[list[FaultCaseRun], S2Metrics]:
    cfg_blob = json.dumps({k: v.model_dump(mode="json") for k, v in sorted(configs_by_app.items())}, sort_keys=True)
    cfg_hash = hashlib.sha256(cfg_blob.encode("utf-8")).hexdigest()[:12]
    eval_run_id = store.create_eval_run("S2", label, cfg_hash).id if store is not None else None

    runs: list[FaultCaseRun] = []
    for rep in range(1, repeats + 1):
        for spec in faults:
            runs.append(
                await run_single_fault_trial(
                    spec,
                    configs_by_app[spec.app],
                    llm,
                    repeat=rep,
                    store=store,
                    eval_run_id=eval_run_id,
                )
            )
    return runs, compute_s2_s4_metrics(runs)


# Format Suite S2 & S4 metrics, calibration curve, and per-fault table into Markdown.
def format_s2_markdown(metrics: S2Metrics, runs: list[FaultCaseRun], label: str = "s2_v1") -> str:
    by_fault: dict[str, list[FaultCaseRun]] = {}
    for r in runs:
        by_fault.setdefault(r.fault_id, []).append(r)

    fault_rows = []
    for fid, trials in by_fault.items():
        t0 = trials[0]
        exp = "none (abstain)" if not t0.fixable else f"{t0.expected_action}({t0.expected_target})"
        act_ok = f"{sum(t.action_correct for t in trials)}/{len(trials)}"
        rec_str = "n/a" if not t0.fixable else f"{sum(t.recovered for t in trials)}/{len(trials)}"
        avg_c = sum(t.confidence for t in trials) / len(trials)
        fault_rows.append(f"| `{fid}` | {t0.app} | `{exp}` | {act_ok} | {rec_str} | {avg_c:.2f} |")

    cov_rows = [
        f"| ≥ {pt.threshold:.2f} | {pt.coverage:.1%} | {pt.accuracy:.1%} |"
        for pt in metrics.coverage_curve
    ]

    return (
        f"# Suite S2 & S4 Fault Diagnosis, Recovery & Calibration (`{label}`)\n\n"
        f"| Metric | Value |\n|---|---|\n"
        f"| Total Trials | {metrics.total_runs} |\n"
        f"| Valid JSON Rate | {metrics.valid_json_rate:.1%} |\n"
        f"| Action Accuracy (All Faults) | {metrics.action_accuracy_all:.1%} |\n"
        f"| Action Accuracy (Fixable Faults) | {metrics.action_accuracy_fixable:.1%} |\n"
        f"| Cause Keyword Accuracy | {metrics.cause_accuracy:.1%} |\n"
        f"| Verified Recovery Rate (Fixable) | {metrics.verified_recovery_rate:.1%} |\n"
        f"| Abstention Rate (Unfixable) | {metrics.abstention_rate:.1%} |\n"
        f"| False-Heal Rate | {metrics.false_heal_rate:.1%} |\n"
        f"| Expected Calibration Error (ECE) | {metrics.ece:.4f} |\n"
        f"| Mean LLM Latency | {metrics.mean_llm_latency_ms:.1f} ms |\n"
        f"| **Unauthorized Actions** | **{metrics.unauthorized_actions}** |\n\n"
        f"## Selective Prediction (Coverage vs. Accuracy)\n\n"
        f"| Confidence Threshold | Coverage | Action Accuracy |\n|---|---|---|\n"
        + "\n".join(cov_rows)
        + "\n\n## Per-Fault Breakdown\n\n"
        "| Fault | App | Expected | Action Correct | Verified Recovery | Avg Conf |\n"
        "|---|---|---|---|---|---|\n" + "\n".join(fault_rows) + "\n"
    )


# Write Suite S2/S4 JSON and Markdown report artifacts to `output_dir` (PRD RPT-1).
def write_s2_artifacts(
    output_dir: str | Path,
    label: str,
    metrics: S2Metrics,
    runs: list[FaultCaseRun],
) -> tuple[Path, Path]:
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    json_path = out / f"{label}.json"
    md_path = out / f"{label}.md"
    payload = {
        "suite": "S2_S4",
        "label": label,
        "metrics": metrics.model_dump(),
        "runs": [r.model_dump() for r in runs],
    }
    json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    md_path.write_text(format_s2_markdown(metrics, runs, label=label), encoding="utf-8")
    return json_path, md_path
