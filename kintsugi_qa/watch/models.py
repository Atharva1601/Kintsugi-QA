"""Typed Pydantic models for declarative Playwright journeys and execution results."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

StepAction = Literal[
    "goto",
    "click",
    "fill",
    "select",
    "wait_for",
    "assert_text",
    "assert_not_text",
    "assert_url",
    "assert_count",
    "request",
]


class JourneyStep(BaseModel):
    """A single declarative browser or API step inside a journey."""

    model_config = ConfigDict(extra="forbid")

    action: StepAction
    path: str | None = None
    selector: str | None = None
    value: str | None = None
    contains: str | None = None
    count: int | None = None
    method: Literal["GET", "POST", "PATCH", "DELETE"] = "GET"
    json_body: dict[str, Any] | None = None
    expected_status: int | None = None
    timeout_ms: int = Field(default=5000, ge=100, le=60000)


class JourneySpec(BaseModel):
    """Declarative user journey loaded from a JSON file."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    steps: list[JourneyStep] = Field(min_length=1)
    max_latency_ms: int = Field(default=5000, ge=100, le=120000)
    fail_on_console_error: bool = True
    fail_on_http_error: bool = True
    ignore_http_statuses: list[int] = Field(default_factory=list)


class HttpErrorSignal(BaseModel):
    """Captured failed HTTP response (status >= 400) observed during a journey."""

    method: str
    url: str
    status: int


class JourneyResult(BaseModel):
    """Structured outcome of a single journey execution (PRD WCH-1, Day 9)."""

    journey: str
    app: str
    passed: bool
    signal_type: str = "ok"
    failed_step: int | None = None
    error: str | None = None
    latency_ms: int
    console_errors: list[str] = Field(default_factory=list)
    http_errors: list[HttpErrorSignal] = Field(default_factory=list)
    screenshot_path: str | None = None
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))


# Load and validate a declarative journey JSON file into a JourneySpec.
def load_journey(path: str | Path) -> JourneySpec:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    return JourneySpec.model_validate(raw)
