"""Structured JSON logging with per-incident correlation IDs via contextvars (Day 40)."""

from __future__ import annotations

import contextvars
import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

from kintsugi_qa.guardrails.redaction import redact_text

_INCIDENT_ID_VAR: contextvars.ContextVar[int | None] = contextvars.ContextVar("incident_id", default=None)


# Bind `incident_id` for all logs emitted inside the current async/sync execution context.
@contextmanager
def bind_incident_id(incident_id: int | None) -> Iterator[None]:
    token = _INCIDENT_ID_VAR.set(incident_id)
    try:
        yield
    finally:
        _INCIDENT_ID_VAR.reset(token)


# Return the currently bound incident_id (or None outside an incident context).
def current_incident_id() -> int | None:
    return _INCIDENT_ID_VAR.get()


class JsonLogFormatter(logging.Formatter):
    """Formats Python log records into single-line, redacted JSON with `incident_id`."""

    # Serialize a LogRecord into a compact JSON line including correlation `incident_id`.
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "ts": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "incident_id": _INCIDENT_ID_VAR.get(),
            "message": redact_text(record.getMessage()),
        }
        return json.dumps(payload, separators=(",", ":"))


# Configure root logger to emit structured JSON lines at the specified level.
def configure_json_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonLogFormatter())
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(getattr(logging, level.upper(), logging.INFO))


# Return a named logger bound to Kintsugi-QA's structured JSON logging pipeline.
def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
