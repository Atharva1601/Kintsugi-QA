"""Secret/PII redaction and LLM-safe log preparation (PRD MCP-4, GRD-4)."""

from __future__ import annotations

import re

_REDACT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Slack bot/app/user tokens
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{8,}\b"), "[REDACTED_SLACK_TOKEN]"),
    # Bearer / Authorization headers
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-+/=]{8,}"), r"\1[REDACTED_TOKEN]"),
    # URLs with embedded credentials (e.g. postgres://user:pass@host)
    (re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://[^:\s/@]+:)[^@\s]+(@)"), r"\1[REDACTED_SECRET]\2"),
    # Key-value secrets (password=..., api_key: ..., token=..., secret=...)
    (
        re.compile(r"(?i)\b(password|passwd|secret|api[_-]?key|token|authorization)(\s*[:=]\s*)([^\s,;\"']+)"),
        r"\1\2[REDACTED_SECRET]",
    ),
    # OpenAI / Anthropic / Groq (sk-... / gsk_...) style API keys
    (re.compile(r"\b(?:sk-|gsk_)[A-Za-z0-9_-]{12,}\b"), "[REDACTED_API_KEY]"),
    # Email addresses (PII)
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[REDACTED_EMAIL]"),
)


# Redact emails, API keys, tokens, and credentials from arbitrary text.
def redact_text(text: str) -> str:
    out = text
    for pattern, replacement in _REDACT_PATTERNS:
        out = pattern.sub(replacement, out)
    return out


# Tail, collapse consecutive duplicate lines, redact secrets/PII, and cap character length.
def prepare_logs(raw_logs: str, *, max_lines: int = 50, max_chars: int = 4000) -> str:
    if not raw_logs.strip():
        return ""

    raw_lines = [line.rstrip() for line in raw_logs.splitlines() if line.strip()]
    tailed = raw_lines[-max_lines:] if max_lines > 0 else []

    deduped: list[str] = []
    prev: str | None = None
    repeat = 0

    for line in tailed:
        clean = redact_text(line)
        if clean == prev:
            repeat += 1
        else:
            if prev is not None:
                deduped.append(f"{prev} [repeated x{repeat}]" if repeat > 1 else prev)
            prev, repeat = clean, 1
    if prev is not None:
        deduped.append(f"{prev} [repeated x{repeat}]" if repeat > 1 else prev)

    joined = "\n".join(deduped)
    if len(joined) > max_chars:
        return "...[truncated]\n" + joined[-(max_chars - 15) :]
    return joined
