"""Pluggable alert sink protocol, IncidentAlert model, and in-memory test sink."""

from __future__ import annotations

from typing import Literal, Protocol

from pydantic import BaseModel


class IncidentAlert(BaseModel):
    """Structured incident notification payload (PRD §7.9 ALT-1..3)."""

    incident_id: int
    app: str
    severity: Literal["critical", "warning"] = "critical"
    check_name: str
    signal_type: str
    summary: str
    probable_cause: str | None = None
    confidence: float | None = None
    evidence_summary: str | None = None
    proposed_action: str | None = None
    screenshot_path: str | None = None


class AlertSink(Protocol):
    """Pluggable interface implemented by Slack, in-memory, or future webhook sinks."""

    # Send an incident alert and return an optional message/thread identifier.
    async def send_alert(self, alert: IncidentAlert) -> str | None: ...

    # Send a follow-up resolution or escalation update (in-thread when supported).
    async def send_resolution(
        self,
        incident_id: int,
        message: str,
        thread_id: str | None = None,
    ) -> None: ...


class MemoryAlertSink:
    """Deterministic in-memory AlertSink used for unit tests, CI, and eval runs."""

    # Initialize empty alert and resolution lists.
    def __init__(self) -> None:
        self.alerts: list[IncidentAlert] = []
        self.resolutions: list[tuple[int, str, str | None]] = []

    # Record an alert in memory and return a synthetic thread ID.
    async def send_alert(self, alert: IncidentAlert) -> str | None:
        self.alerts.append(alert)
        return f"mem-ts-{alert.incident_id}"

    # Record a resolution update in memory.
    async def send_resolution(
        self,
        incident_id: int,
        message: str,
        thread_id: str | None = None,
    ) -> None:
        self.resolutions.append((incident_id, message, thread_id))
