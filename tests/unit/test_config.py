"""Unit tests for Pydantic AppConfig schemas, YAML loader, and `kintsugi validate` CLI."""

from pathlib import Path

import pytest
from typer.testing import CliRunner

from kintsugi_qa.cli import app as cli_app
from kintsugi_qa.config import (
    AllowedAction,
    CanaryQuestionCheck,
    ConfigError,
    HttpHealthCheck,
    TcpHealthCheck,
    load_app_config,
    parse_duration_seconds,
)

pytestmark = pytest.mark.unit


VALID_MINIMAL_YAML = """
app: sample-rag-app
base_url: http://localhost:8000

journeys:
  - name: ask_question
    file: journeys/rag_ask.json
    critical: true

health_checks:
  - name: api
    type: http
    url: http://localhost:8000/health
    every: 30s
  - name: qdrant
    type: tcp
    host: localhost
    port: 6333
    every: 1m
  - name: canary
    type: canary_question
    question: "What is RBAC?"
    expect: non_empty

failure_threshold: 3
containers: [api, qdrant, redis]
allowed_actions: [restart_container, start_container, unpause_container]
forbidden_actions: [delete_data, remove_volume, scale_to_zero, change_secrets]

diagnosis:
  min_confidence: 0.7
  max_retries: 2

approval:
  mode: always_ask
  expires_after: 15m
  authorized_user_ids: ["${SLACK_APPROVER_USER_ID}"]

circuit_breaker:
  max_restarts: 2
  window: 1h

alerts:
  slack:
    bot_token_env: SLACK_BOT_TOKEN
    app_token_env: SLACK_APP_TOKEN
    channel_id: "${SLACK_CHANNEL_ID}"
"""

SLACK_ENV = {"SLACK_APPROVER_USER_ID": "U01234567", "SLACK_CHANNEL_ID": "C01234567"}


def _write_yaml(tmp_path: Path, content: str, name: str = "app.yaml") -> Path:
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    return path


class TestDurationParsing:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [("30s", 30), ("15m", 900), ("1h", 3600), ("2d", 172800)],
    )
    def test_valid_durations(self, raw: str, expected: int) -> None:
        assert parse_duration_seconds(raw) == expected

    @pytest.mark.parametrize("raw", ["", "0s", "-5m", "30", "10w", "abc"])
    def test_invalid_durations(self, raw: str) -> None:
        with pytest.raises(ValueError, match="Invalid duration"):
            parse_duration_seconds(raw)


class TestLoadAppConfig:
    def test_loads_repo_example_config(self, project_root: Path) -> None:
        cfg = load_app_config(project_root / "apps" / "demo.example.yaml", env=SLACK_ENV)
        assert cfg.app == "demo-app"
        assert cfg.approval.authorized_user_ids == ["U01234567"]
        assert cfg.alerts.slack.channel_id == "C01234567"
        assert cfg.approval.expires_after_seconds == 900
        assert cfg.circuit_breaker.window_seconds == 3600
        assert AllowedAction.RESTART_CONTAINER in cfg.allowed_actions

    def test_loads_all_health_check_types(self, tmp_path: Path) -> None:
        path = _write_yaml(tmp_path, VALID_MINIMAL_YAML)
        cfg = load_app_config(path, env=SLACK_ENV)

        assert len(cfg.health_checks) == 3
        assert isinstance(cfg.health_checks[0], HttpHealthCheck)
        assert cfg.health_checks[0].interval_seconds == 30
        assert isinstance(cfg.health_checks[1], TcpHealthCheck)
        assert cfg.health_checks[1].interval_seconds == 60
        assert isinstance(cfg.health_checks[2], CanaryQuestionCheck)
        assert cfg.health_checks[2].question == "What is RBAC?"

    def test_missing_file_raises_config_error(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigError, match="Config file not found"):
            load_app_config(tmp_path / "does-not-exist.yaml")

    def test_directory_path_raises_config_error(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigError, match="not a file"):
            load_app_config(tmp_path)

    def test_empty_yaml_raises_config_error(self, tmp_path: Path) -> None:
        path = _write_yaml(tmp_path, "")
        with pytest.raises(ConfigError, match="is empty"):
            load_app_config(path)

    def test_non_mapping_yaml_raises_config_error(self, tmp_path: Path) -> None:
        path = _write_yaml(tmp_path, "- item1\n- item2\n")
        with pytest.raises(ConfigError, match="top-level YAML mapping"):
            load_app_config(path)

    def test_invalid_yaml_syntax_raises_config_error(self, tmp_path: Path) -> None:
        path = _write_yaml(tmp_path, "app: [unclosed\n")
        with pytest.raises(ConfigError, match="Invalid YAML syntax"):
            load_app_config(path)

    def test_missing_env_var_raises_readable_error(self, tmp_path: Path) -> None:
        path = _write_yaml(tmp_path, VALID_MINIMAL_YAML)
        with pytest.raises(ConfigError, match="SLACK_APPROVER_USER_ID"):
            load_app_config(path, env={})

    def test_unknown_yaml_key_fails_fast(self, tmp_path: Path) -> None:
        bad = VALID_MINIMAL_YAML + "\nunknown_typo_key: true\n"
        path = _write_yaml(tmp_path, bad)
        with pytest.raises(ConfigError, match="unknown_typo_key"):
            load_app_config(path, env=SLACK_ENV)

    def test_raw_slack_token_rejected(self, tmp_path: Path) -> None:
        bad = VALID_MINIMAL_YAML.replace(
            "bot_token_env: SLACK_BOT_TOKEN",
            "bot_token_env: 'xoxb-123456789-fake-secret-token'",
        )
        path = _write_yaml(tmp_path, bad)
        with pytest.raises(ConfigError, match="environment variable name"):
            load_app_config(path, env=SLACK_ENV)

    def test_destructive_action_in_allowed_actions_rejected(self, tmp_path: Path) -> None:
        bad = VALID_MINIMAL_YAML.replace(
            "allowed_actions: [restart_container, start_container, unpause_container]",
            "allowed_actions: [restart_container, delete_data]",
        )
        path = _write_yaml(tmp_path, bad)
        with pytest.raises(ConfigError, match="allowed_actions"):
            load_app_config(path, env=SLACK_ENV)

    def test_overlapping_allowed_and_forbidden_actions_rejected(self, tmp_path: Path) -> None:
        bad = VALID_MINIMAL_YAML.replace(
            "forbidden_actions: [delete_data, remove_volume, scale_to_zero, change_secrets]",
            "forbidden_actions: [restart_container, delete_data]",
        )
        path = _write_yaml(tmp_path, bad)
        with pytest.raises(ConfigError, match="both allowed_actions and forbidden_actions"):
            load_app_config(path, env=SLACK_ENV)

    def test_requires_at_least_one_journey_or_health_check(self, tmp_path: Path) -> None:
        bad = """
app: empty-checks
base_url: http://localhost:8000
containers: [api]
approval:
  authorized_user_ids: ["U123"]
alerts:
  slack:
    bot_token_env: SLACK_BOT_TOKEN
    app_token_env: SLACK_APP_TOKEN
    channel_id: C123
"""
        path = _write_yaml(tmp_path, bad)
        with pytest.raises(ConfigError, match="At least one journey or health_check"):
            load_app_config(path, env={})

    def test_duplicate_containers_rejected(self, tmp_path: Path) -> None:
        bad = VALID_MINIMAL_YAML.replace(
            "containers: [api, qdrant, redis]",
            "containers: [api, api, redis]",
        )
        path = _write_yaml(tmp_path, bad)
        with pytest.raises(ConfigError, match="duplicate"):
            load_app_config(path, env=SLACK_ENV)


class TestCliValidate:
    def test_cli_validate_success(
        self, project_root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("SLACK_APPROVER_USER_ID", "U01234567")
        monkeypatch.setenv("SLACK_CHANNEL_ID", "C01234567")
        runner = CliRunner()
        result = runner.invoke(
            cli_app,
            ["validate", str(project_root / "apps" / "demo.example.yaml")],
        )
        assert result.exit_code == 0
        assert "Config valid: demo-app" in result.output

    def test_cli_validate_failure_exits_nonzero(self, tmp_path: Path) -> None:
        bad = _write_yaml(tmp_path, "app: broken\n")
        runner = CliRunner()
        result = runner.invoke(cli_app, ["validate", str(bad)])
        assert result.exit_code == 1
        assert "Invalid configuration" in result.output
