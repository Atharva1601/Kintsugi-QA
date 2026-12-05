"""Configuration schemas (Pydantic) and YAML loader for target apps."""

from kintsugi_qa.config.loader import ConfigError, load_app_config
from kintsugi_qa.config.schema import (
    DESTRUCTIVE_ACTIONS,
    AlertsConfig,
    AllowedAction,
    AppConfig,
    ApprovalConfig,
    ApprovalMode,
    CanaryQuestionCheck,
    CircuitBreakerConfig,
    DiagnosisConfig,
    HealthCheckConfig,
    HttpHealthCheck,
    JourneyConfig,
    SlackAlertConfig,
    TcpHealthCheck,
    parse_duration_seconds,
)

__all__ = [
    "DESTRUCTIVE_ACTIONS",
    "AlertsConfig",
    "AllowedAction",
    "AppConfig",
    "ApprovalConfig",
    "ApprovalMode",
    "CanaryQuestionCheck",
    "CircuitBreakerConfig",
    "ConfigError",
    "DiagnosisConfig",
    "HealthCheckConfig",
    "HttpHealthCheck",
    "JourneyConfig",
    "SlackAlertConfig",
    "TcpHealthCheck",
    "load_app_config",
    "parse_duration_seconds",
]
