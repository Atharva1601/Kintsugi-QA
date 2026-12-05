"""Pydantic schemas for Kintsugi-QA target app YAML configurations."""

from __future__ import annotations

import re
from enum import StrEnum
from functools import lru_cache
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator, model_validator

DURATION_PATTERN = re.compile(r"^(?P<value>[1-9]\d*)(?P<unit>[smhd])$")
ENV_VAR_NAME_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]*$")
_DURATION_MULTIPLIERS: dict[str, int] = {"s": 1, "m": 60, "h": 3600, "d": 86400}

# T2 destructive actions that can never be allowlisted (PRD §11.1, GRD-3).
DESTRUCTIVE_ACTIONS: frozenset[str] = frozenset(
    {
        "delete_data",
        "remove_volume",
        "scale_to_zero",
        "change_secrets",
        "run_shell",
        "modify_code",
    }
)


# Parse a duration string like '30s', '15m', '1h', or '1d' into integer seconds.
@lru_cache(maxsize=64)
def parse_duration_seconds(raw: str) -> int:
    match = DURATION_PATTERN.match(raw.strip())
    if not match:
        raise ValueError(
            f"Invalid duration '{raw}'. Expected positive integer + s/m/h/d (e.g. '30s', '15m')."
        )
    return int(match.group("value")) * _DURATION_MULTIPLIERS[match.group("unit")]


class StrictBaseModel(BaseModel):
    """Base model that rejects unknown YAML keys so typos fail fast."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class AllowedAction(StrEnum):
    """Allowable T1 reversible remediation actions (PRD §11.1)."""

    RESTART_CONTAINER = "restart_container"
    START_CONTAINER = "start_container"
    UNPAUSE_CONTAINER = "unpause_container"
    CLEAR_CACHE = "clear_cache"


class ApprovalMode(StrEnum):
    """Human-in-the-loop approval modes."""

    ALWAYS_ASK = "always_ask"


class JourneyConfig(StrictBaseModel):
    """A recorded Playwright user journey."""

    name: str = Field(min_length=1)
    file: str = Field(min_length=1)
    critical: bool = True


class _BaseHealthCheck(StrictBaseModel):
    """Shared fields and interval parsing for all health check types."""

    name: str = Field(min_length=1)
    every: str = "30s"

    # Validate the check interval duration string.
    @field_validator("every")
    @classmethod
    def _validate_every(cls, v: str) -> str:
        parse_duration_seconds(v)
        return v

    # Return the check interval in seconds.
    @property
    def interval_seconds(self) -> int:
        return parse_duration_seconds(self.every)


class HttpHealthCheck(_BaseHealthCheck):
    """HTTP endpoint health check."""

    type: Literal["http"]
    url: HttpUrl
    expected_status: int = Field(default=200, ge=100, le=599)
    timeout_seconds: float = Field(default=5.0, gt=0, le=60)


class TcpHealthCheck(_BaseHealthCheck):
    """TCP port connectivity health check."""

    type: Literal["tcp"]
    host: str = Field(min_length=1)
    port: int = Field(ge=1, le=65535)
    timeout_seconds: float = Field(default=3.0, gt=0, le=60)


class CanaryQuestionCheck(_BaseHealthCheck):
    """Config-driven canary probe for LLM / RAG apps (PRD WCH-6)."""

    type: Literal["canary_question"]
    url: HttpUrl = Field(default=HttpUrl("http://localhost:8000/api/ask"))
    question: str = Field(min_length=1)
    question_field: str = Field(default="question", min_length=1)
    answer_field: str = Field(default="answer", min_length=1)
    min_answer_chars: int = Field(default=3, ge=1, le=10000)
    expect: Literal["non_empty"] = "non_empty"
    every: str = "5m"
    timeout_seconds: float = Field(default=30.0, gt=0, le=120)


HealthCheckConfig = Annotated[
    HttpHealthCheck | TcpHealthCheck | CanaryQuestionCheck,
    Field(discriminator="type"),
]


class DiagnosisConfig(StrictBaseModel):
    """Diagnosis confidence threshold and retry budget."""

    min_confidence: float = Field(default=0.7, ge=0.0, le=1.0)
    max_retries: int = Field(default=2, ge=0, le=5)


class ApprovalConfig(StrictBaseModel):
    """Human-in-the-loop approval settings."""

    mode: ApprovalMode = ApprovalMode.ALWAYS_ASK
    expires_after: str = "15m"
    authorized_user_ids: list[str] = Field(min_length=1)

    # Validate the approval expiry duration string.
    @field_validator("expires_after")
    @classmethod
    def _validate_expires_after(cls, v: str) -> str:
        parse_duration_seconds(v)
        return v

    # Ensure at least one non-empty authorized Slack user ID is configured.
    @field_validator("authorized_user_ids")
    @classmethod
    def _validate_user_ids(cls, v: list[str]) -> list[str]:
        cleaned = [uid.strip() for uid in v if uid.strip()]
        if not cleaned:
            raise ValueError("authorized_user_ids must contain at least one non-empty user ID.")
        return cleaned

    # Return approval expiry timeout in seconds.
    @property
    def expires_after_seconds(self) -> int:
        return parse_duration_seconds(self.expires_after)


class CircuitBreakerConfig(StrictBaseModel):
    """Limits restarts per container per time window (PRD HEL-6)."""

    max_restarts: int = Field(default=2, ge=1, le=20)
    window: str = "1h"

    # Validate the circuit breaker window duration string.
    @field_validator("window")
    @classmethod
    def _validate_window(cls, v: str) -> str:
        parse_duration_seconds(v)
        return v

    # Return the circuit breaker window in seconds.
    @property
    def window_seconds(self) -> int:
        return parse_duration_seconds(self.window)


class SlackAlertConfig(StrictBaseModel):
    """Slack alert sink config using Socket Mode (tokens come from env vars only, PRD CFG-4)."""

    bot_token_env: str = Field(default="SLACK_BOT_TOKEN", min_length=1)
    app_token_env: str = Field(default="SLACK_APP_TOKEN", min_length=1)
    channel_id: str = Field(min_length=1)

    # Reject raw Slack tokens (xoxb-/xapp-); require uppercase environment variable names.
    @field_validator("bot_token_env", "app_token_env")
    @classmethod
    def _validate_token_env(cls, v: str) -> str:
        if "-" in v or ":" in v or not ENV_VAR_NAME_PATTERN.match(v):
            raise ValueError(
                f"Token field must be an environment variable name (e.g. 'SLACK_BOT_TOKEN'), "
                f"not a raw secret value. Got: '{v}'."
            )
        return v


class AlertsConfig(StrictBaseModel):
    """Pluggable alert sink configuration."""

    slack: SlackAlertConfig


class AppConfig(StrictBaseModel):
    """Top-level configuration for a single target web application."""

    app: str = Field(min_length=1)
    base_url: HttpUrl
    journeys: list[JourneyConfig] = Field(default_factory=list)
    health_checks: list[HealthCheckConfig] = Field(default_factory=list)
    failure_threshold: int = Field(default=3, ge=1, le=20)
    containers: list[str] = Field(min_length=1)
    allowed_actions: list[AllowedAction] = Field(default_factory=list)
    forbidden_actions: list[str] = Field(default_factory=lambda: sorted(DESTRUCTIVE_ACTIONS))
    diagnosis: DiagnosisConfig = Field(default_factory=DiagnosisConfig)
    approval: ApprovalConfig
    circuit_breaker: CircuitBreakerConfig = Field(default_factory=CircuitBreakerConfig)
    alerts: AlertsConfig

    # Ensure container names are non-empty and unique.
    @field_validator("containers")
    @classmethod
    def _validate_containers(cls, v: list[str]) -> list[str]:
        cleaned = [c.strip() for c in v if c.strip()]
        if not cleaned:
            raise ValueError("containers must contain at least one container name.")
        if len(set(cleaned)) != len(cleaned):
            raise ValueError("containers must not contain duplicate names.")
        return cleaned

    # Enforce cross-field invariants: unique names, at least one check, and safe action policy.
    @model_validator(mode="after")
    def _validate_cross_fields(self) -> AppConfig:
        if not self.journeys and not self.health_checks:
            raise ValueError("At least one journey or health_check must be configured.")
        if len({j.name for j in self.journeys}) != len(self.journeys):
            raise ValueError("Journey names must be unique.")
        if len({c.name for c in self.health_checks}) != len(self.health_checks):
            raise ValueError("Health check names must be unique.")

        allowed = {a.value for a in self.allowed_actions}
        if overlap := allowed & DESTRUCTIVE_ACTIONS:
            raise ValueError(f"Destructive T2 actions cannot be allowlisted: {sorted(overlap)}")
        if overlap := allowed & set(self.forbidden_actions):
            raise ValueError(
                f"Actions cannot appear in both allowed_actions and forbidden_actions: "
                f"{sorted(overlap)}"
            )
        return self
