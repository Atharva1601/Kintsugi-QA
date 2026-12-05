"""SQLite storage layer for check results and incidents (PRD §10)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    Engine,
    Float,
    Index,
    Integer,
    String,
    Text,
    create_engine,
    select,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from kintsugi_qa.guardrails.redaction import redact_text


class Base(DeclarativeBase):
    """SQLAlchemy declarative base for Kintsugi-QA tables."""


class CheckResultRow(Base):
    """Stores every health check and Playwright journey execution result."""

    __tablename__ = "check_results"
    __table_args__ = (Index("ix_check_results_lookup", "app", "check_name", "ts"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    app: Mapped[str] = mapped_column(String(100), nullable=False)
    check_name: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    screenshot_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class IncidentRow(Base):
    """Tracks open and closed incidents deduplicated by fingerprint (PRD §10)."""

    __tablename__ = "incidents"
    __table_args__ = (Index("ix_incidents_open_lookup", "app", "fingerprint", "status"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    app: Mapped[str] = mapped_column(String(100), nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)  # "open" | "closed"
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolution: Mapped[str | None] = mapped_column(String(64), nullable=True)


class DiagnosisRow(Base):
    """Stores LLM diagnosis outputs, validity flags, and latencies per incident (PRD §10)."""

    __tablename__ = "diagnoses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    incident_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    cause: Mapped[str] = mapped_column(Text, nullable=False)
    action: Mapped[str] = mapped_column(String(120), nullable=False)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    valid: Mapped[bool] = mapped_column(Boolean, nullable=False)
    raw_output: Mapped[str] = mapped_column(Text, nullable=False)
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False)


class ApprovalRow(Base):
    """Tracks human approval requests and single-use decisions (PRD §10, HEL-2..3)."""

    __tablename__ = "approvals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    incident_id: Mapped[int] = mapped_column(Integer, nullable=False, unique=True, index=True)
    action: Mapped[str] = mapped_column(String(120), nullable=False)
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decision: Mapped[str] = mapped_column(String(24), nullable=False, default="pending")
    user_id: Mapped[str | None] = mapped_column(String(64), nullable=True)


class ActionRow(Base):
    """Records executed T1 remediation actions and their outcomes (PRD §10)."""

    __tablename__ = "actions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    incident_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    target: Mapped[str] = mapped_column(String(100), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    result: Mapped[str] = mapped_column(Text, nullable=False)


class AuditLogRow(Base):
    """Append-only redacted audit trail for every proposal, policy check, approval, and action."""

    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    incident_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    event: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[str] = mapped_column(Text, nullable=False)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class EvalRunRow(Base):
    """Metadata for a reproducible evaluation suite execution (PRD §10)."""

    __tablename__ = "eval_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    suite: Mapped[str] = mapped_column(String(16), nullable=False)
    run_label: Mapped[str] = mapped_column(String(64), nullable=False)
    config_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class EvalResultRow(Base):
    """Per-case evaluation outcome linked to an EvalRunRow (PRD §10)."""

    __tablename__ = "eval_results"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    case_id: Mapped[str] = mapped_column(String(64), nullable=False)
    expected: Mapped[str] = mapped_column(String(120), nullable=False)
    actual: Mapped[str] = mapped_column(String(120), nullable=False)
    correct: Mapped[bool] = mapped_column(Boolean, nullable=False)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    time_to_detect: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    time_to_recover: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


# Create a SQLite engine, ensuring parent directories and schema tables exist.
def _build_engine(db_path: str | Path) -> Engine:
    if str(db_path) == ":memory:":
        url = "sqlite:///:memory:"
    else:
        path = Path(db_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        url = f"sqlite:///{path.as_posix()}"
    engine = create_engine(url, future=True)
    Base.metadata.create_all(engine)
    return engine


class CheckStore:
    """Minimal SQLite repository for recording and querying check and incident state."""

    # Initialize the SQLite engine and session factory.
    def __init__(self, db_path: str | Path = "data/kintsugi.db") -> None:
        self._engine = _build_engine(db_path)
        self._session_factory = sessionmaker(self._engine, expire_on_commit=False)

    # Persist a single health check or journey result row and return it.
    def record(
        self,
        *,
        app: str,
        check_name: str,
        passed: bool,
        latency_ms: int,
        error: str | None = None,
        screenshot_path: str | None = None,
        ts: datetime | None = None,
    ) -> CheckResultRow:
        row = CheckResultRow(
            app=app,
            check_name=check_name,
            status="pass" if passed else "fail",
            latency_ms=latency_ms,
            error=error,
            screenshot_path=screenshot_path,
            ts=ts or datetime.now(UTC),
        )
        with self._session_factory() as session:
            session.add(row)
            session.commit()
            session.refresh(row)
        return row

    # Fetch the most recent N results for a specific app and check, newest first.
    def recent(self, app: str, check_name: str, limit: int = 10) -> list[CheckResultRow]:
        stmt = (
            select(CheckResultRow)
            .where(CheckResultRow.app == app, CheckResultRow.check_name == check_name)
            .order_by(CheckResultRow.id.desc())
            .limit(limit)
        )
        with Session(self._engine) as session:
            return list(session.scalars(stmt).all())

    # Count trailing consecutive failures for an app check (survives process restarts).
    def consecutive_failures(self, app: str, check_name: str, max_lookback: int = 20) -> int:
        streak = 0
        for row in self.recent(app, check_name, limit=max_lookback):
            if row.status == "fail":
                streak += 1
            else:
                break
        return streak

    # Return an existing open incident for (app, fingerprint) or open a new one.
    def open_or_get_incident(
        self,
        app: str,
        fingerprint: str,
        now: datetime | None = None,
    ) -> tuple[IncidentRow, bool]:
        stmt = (
            select(IncidentRow)
            .where(
                IncidentRow.app == app,
                IncidentRow.fingerprint == fingerprint,
                IncidentRow.status == "open",
            )
            .limit(1)
        )
        with self._session_factory() as session:
            existing = session.scalars(stmt).first()
            if existing is not None:
                return existing, False
            inc = IncidentRow(
                app=app,
                fingerprint=fingerprint,
                status="open",
                opened_at=now or datetime.now(UTC),
            )
            session.add(inc)
            session.commit()
            session.refresh(inc)
            return inc, True

    # Close an incident with a resolution label (e.g. 'healed', 'escalated', 'rejected').
    def close_incident(
        self,
        incident_id: int,
        resolution: str,
        now: datetime | None = None,
    ) -> IncidentRow | None:
        with self._session_factory() as session:
            inc = session.get(IncidentRow, incident_id)
            if inc is None:
                return None
            inc.status = "closed"
            inc.resolution = resolution
            inc.closed_at = now or datetime.now(UTC)
            session.commit()
            session.refresh(inc)
            return inc

    # Persist a diagnosis outcome linked to an incident ID.
    def record_diagnosis(
        self,
        *,
        incident_id: int,
        cause: str,
        action: str,
        confidence: float,
        valid: bool,
        raw_output: str,
        latency_ms: int,
    ) -> DiagnosisRow:
        row = DiagnosisRow(
            incident_id=incident_id,
            cause=cause,
            action=action,
            confidence=confidence,
            valid=valid,
            raw_output=raw_output,
            latency_ms=latency_ms,
        )
        with self._session_factory() as session:
            session.add(row)
            session.commit()
            session.refresh(row)
        return row

    # Fetch the most recent DiagnosisRow recorded for an incident, if any.
    def get_diagnosis(self, incident_id: int) -> DiagnosisRow | None:
        stmt = (
            select(DiagnosisRow)
            .where(DiagnosisRow.incident_id == incident_id)
            .order_by(DiagnosisRow.id.desc())
            .limit(1)
        )
        with Session(self._engine) as session:
            return session.scalars(stmt).first()

    # Create a pending single-use approval request row for an incident.
    def create_approval_request(
        self,
        incident_id: int,
        action: str,
        requested_at: datetime | None = None,
    ) -> ApprovalRow:
        row = ApprovalRow(
            incident_id=incident_id,
            action=action,
            requested_at=requested_at or datetime.now(UTC),
            decision="pending",
        )
        with self._session_factory() as session:
            session.add(row)
            session.commit()
            session.refresh(row)
        return row

    # Finalize a pending approval once (single-use; returns False if already decided/replayed).
    def decide_approval(
        self,
        incident_id: int,
        decision: str,
        user_id: str | None = None,
        decided_at: datetime | None = None,
    ) -> bool:
        stmt = select(ApprovalRow).where(ApprovalRow.incident_id == incident_id).limit(1)
        with self._session_factory() as session:
            row = session.scalars(stmt).first()
            if row is None or row.decision != "pending":
                return False
            row.decision = decision
            row.user_id = user_id
            row.decided_at = decided_at or datetime.now(UTC)
            session.commit()
            return True

    # Record an executed remediation action row.
    def record_action(
        self,
        *,
        incident_id: int,
        action: str,
        target: str,
        result: str,
        started_at: datetime | None = None,
    ) -> ActionRow:
        row = ActionRow(
            incident_id=incident_id,
            action=action,
            target=target,
            started_at=started_at or datetime.now(UTC),
            result=redact_text(result),
        )
        with self._session_factory() as session:
            session.add(row)
            session.commit()
            session.refresh(row)
        return row

    # Append an immutable, secret-redacted event to `audit_log` (PRD GRD-5).
    def append_audit(
        self,
        incident_id: int,
        event: str,
        payload: dict[str, Any] | str,
        ts: datetime | None = None,
    ) -> AuditLogRow:
        serialized = payload if isinstance(payload, str) else json.dumps(payload, sort_keys=True)
        row = AuditLogRow(
            incident_id=incident_id,
            event=event,
            payload=redact_text(serialized),
            ts=ts or datetime.now(UTC),
        )
        with self._session_factory() as session:
            session.add(row)
            session.commit()
            session.refresh(row)
        return row

    # Return all audit log entries for an incident in chronological order.
    def list_audit(self, incident_id: int) -> list[AuditLogRow]:
        stmt = (
            select(AuditLogRow)
            .where(AuditLogRow.incident_id == incident_id)
            .order_by(AuditLogRow.id.asc())
        )
        with Session(self._engine) as session:
            return list(session.scalars(stmt).all())

    # Create an EvalRunRow header and return its persisted row.
    def create_eval_run(self, suite: str, run_label: str, config_hash: str) -> EvalRunRow:
        row = EvalRunRow(
            suite=suite,
            run_label=run_label,
            config_hash=config_hash,
            started_at=datetime.now(UTC),
        )
        with self._session_factory() as session:
            session.add(row)
            session.commit()
            session.refresh(row)
        return row

    # Record a single per-case EvalResultRow under `run_id`.
    def record_eval_result(
        self,
        *,
        run_id: int,
        case_id: str,
        expected: str,
        actual: str,
        correct: bool,
        confidence: float,
        time_to_detect: int = 0,
        time_to_recover: int = 0,
    ) -> EvalResultRow:
        row = EvalResultRow(
            run_id=run_id,
            case_id=case_id,
            expected=expected,
            actual=actual,
            correct=correct,
            confidence=confidence,
            time_to_detect=time_to_detect,
            time_to_recover=time_to_recover,
        )
        with self._session_factory() as session:
            session.add(row)
            session.commit()
            session.refresh(row)
        return row

    # Dispose of the underlying SQLAlchemy engine connections cleanly.
    def close(self) -> None:
        self._engine.dispose()
