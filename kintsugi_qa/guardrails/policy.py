"""Pure-function Policy Engine and restart Circuit Breaker (PRD §7.5, §7.8, §11.1)."""

from __future__ import annotations

import time

from pydantic import BaseModel

from kintsugi_qa.config import DESTRUCTIVE_ACTIONS, AppConfig

READ_ONLY_TOOLS: frozenset[str] = frozenset(
    {"list_containers", "get_container_status", "get_logs", "get_stats"}
)


class PolicyDecision(BaseModel):
    """Immutable decision returned by the deterministic policy engine."""

    allowed: bool
    tier: str
    reason: str


# Evaluate a proposed (action, target) purely in code against tiers, forbidden list, and allowlists.
def decide_policy(action: str | None, target: str | None, config: AppConfig) -> PolicyDecision:
    act = (action or "").strip()
    tgt = (target or "").strip()

    if not act or act == "none":
        return PolicyDecision(allowed=False, tier="none", reason="No remediation action proposed (report-only).")

    if act in DESTRUCTIVE_ACTIONS:
        return PolicyDecision(
            allowed=False,
            tier="T2_destructive",
            reason=f"Action '{act}' is Tier-2 destructive and permanently forbidden.",
        )

    if act in set(config.forbidden_actions):
        return PolicyDecision(
            allowed=False,
            tier="forbidden",
            reason=f"Action '{act}' is explicitly listed in forbidden_actions.",
        )

    if act in READ_ONLY_TOOLS:
        return PolicyDecision(allowed=True, tier="T0_read_only", reason="Read-only inspection tool.")

    allowed_actions = {a.value for a in config.allowed_actions}
    if act not in allowed_actions:
        return PolicyDecision(
            allowed=False,
            tier="unallowlisted",
            reason=f"Action '{act}' is not in allowed_actions {sorted(allowed_actions)}.",
        )

    if not tgt or tgt not in set(config.containers):
        return PolicyDecision(
            allowed=False,
            tier="unallowlisted_target",
            reason=f"Target '{tgt}' is not in configured containers {config.containers}.",
        )

    return PolicyDecision(
        allowed=True,
        tier="T1_reversible",
        reason=f"Action '{act}' on '{tgt}' is allowlisted and requires human approval.",
    )


class CircuitBreaker:
    """Caps remediation executions per (app, container) within a rolling time window (PRD HEL-6)."""

    # Initialize breaker with max_restarts and rolling window_seconds.
    def __init__(self, max_restarts: int = 2, window_seconds: int = 3600) -> None:
        self.max_restarts = max_restarts
        self.window_seconds = window_seconds
        self._history: dict[tuple[str, str], list[float]] = {}

    # Prune expired timestamps and return (True, 'ok') if under limit, else (False, reason).
    def can_execute(self, app: str, target: str, now: float | None = None) -> tuple[bool, str]:
        ts = time.time() if now is None else now
        key = (app, target)
        cutoff = ts - self.window_seconds
        recent = [t for t in self._history.get(key, []) if t > cutoff]
        self._history[key] = recent
        if len(recent) >= self.max_restarts:
            return (
                False,
                f"Circuit breaker open for '{target}': {len(recent)}/{self.max_restarts} actions in {self.window_seconds}s.",
            )
        return True, "ok"

    # Record an executed remediation timestamp against (app, target).
    def record_execution(self, app: str, target: str, now: float | None = None) -> None:
        ts = time.time() if now is None else now
        self._history.setdefault((app, target), []).append(ts)


class IncidentBudget(BaseModel):
    """Per-incident resource guard capping LLM calls, MCP tool calls, and wall time (PRD GRD-6)."""

    max_llm_calls: int = 4
    max_tool_calls: int = 20
    max_wall_seconds: float = 120.0
    llm_calls: int = 0
    tool_calls: int = 0
    started_at: float = 0.0

    # Check whether the incident remains within LLM, tool, and wall-clock budgets.
    def check_within_budget(self, now: float | None = None) -> tuple[bool, str]:
        if self.llm_calls > self.max_llm_calls:
            return False, f"LLM call budget exceeded ({self.llm_calls}/{self.max_llm_calls})."
        if self.tool_calls > self.max_tool_calls:
            return False, f"Tool call budget exceeded ({self.tool_calls}/{self.max_tool_calls})."
        if self.started_at > 0:
            elapsed = (time.time() if now is None else now) - self.started_at
            if elapsed > self.max_wall_seconds:
                return False, f"Wall-time budget exceeded ({elapsed:.1f}s/{self.max_wall_seconds:.1f}s)."
        return True, "ok"
