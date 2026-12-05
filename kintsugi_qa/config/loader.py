"""YAML configuration loader with environment variable expansion and readable errors."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from kintsugi_qa.config.schema import AppConfig

_ENV_PLACEHOLDER = re.compile(r"\$\{([A-Z][A-Z0-9_]*)\}")


class ConfigError(Exception):
    """Raised when an app YAML configuration cannot be read or fails validation."""


# Recursively expand `${VAR_NAME}` placeholders in parsed YAML values.
def _expand_env_placeholders(value: Any, env: Mapping[str, str], field_path: str = "") -> Any:
    if isinstance(value, str):
        missing: list[str] = []

        # Substitute a single `${VAR_NAME}` match or record it as missing.
        def _replace(match: re.Match[str]) -> str:
            var_name = match.group(1)
            resolved = env.get(var_name)
            if resolved is None or not resolved.strip():
                missing.append(var_name)
                return match.group(0)
            return resolved

        expanded = _ENV_PLACEHOLDER.sub(_replace, value)
        if missing:
            loc = f" at '{field_path}'" if field_path else ""
            raise ConfigError(
                f"Missing required environment variable(s){loc}: {', '.join(sorted(set(missing)))}. "
                "Set them in your environment or .env file."
            )
        return expanded

    if isinstance(value, list):
        return [_expand_env_placeholders(v, env, f"{field_path}[{i}]") for i, v in enumerate(value)]

    if isinstance(value, dict):
        return {
            k: _expand_env_placeholders(v, env, f"{field_path}.{k}" if field_path else str(k))
            for k, v in value.items()
        }

    return value


# Format a Pydantic ValidationError into a readable bulleted error message.
def _format_validation_error(path: Path, exc: ValidationError) -> str:
    lines = [f"Invalid configuration in '{path}':"]
    for err in exc.errors():
        loc = ".".join(str(part) for part in err["loc"]) or "<root>"
        lines.append(f"  - {loc}: {err['msg']}")
    return "\n".join(lines)


# Load, expand env placeholders, and validate a target app YAML config file.
def load_app_config(path: str | Path, *, env: Mapping[str, str] | None = None) -> AppConfig:
    config_path = Path(path)
    if not config_path.exists():
        raise ConfigError(f"Config file not found: '{config_path}'")
    if not config_path.is_file():
        raise ConfigError(f"Config path is not a file: '{config_path}'")

    try:
        raw_data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ConfigError(f"Unable to read config file '{config_path}': {exc}") from exc
    except yaml.YAMLError as exc:
        raise ConfigError(f"Invalid YAML syntax in '{config_path}': {exc}") from exc

    if raw_data is None:
        raise ConfigError(f"Config file '{config_path}' is empty.")
    if not isinstance(raw_data, dict):
        raise ConfigError(
            f"Config file '{config_path}' must define a top-level YAML mapping, "
            f"got {type(raw_data).__name__}."
        )

    expanded = _expand_env_placeholders(raw_data, os.environ if env is None else env)
    try:
        return AppConfig.model_validate(expanded)
    except ValidationError as exc:
        raise ConfigError(_format_validation_error(config_path, exc)) from exc
