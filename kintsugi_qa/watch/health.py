"""Async HTTP/TCP health checks and N-consecutive-failure anti-flapping tracker."""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime

import httpx
from pydantic import BaseModel, Field

from kintsugi_qa.config import (
    CanaryQuestionCheck,
    HealthCheckConfig,
    HttpHealthCheck,
    TcpHealthCheck,
)


class HealthCheckResult(BaseModel):
    """Structured result of a single HTTP, TCP, or canary health probe."""

    app: str
    check_name: str
    check_type: str
    passed: bool
    latency_ms: int
    error: str | None = None
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))


# Execute an async HTTP GET health probe, optionally reusing a shared httpx.AsyncClient.
async def run_http_check(
    check: HttpHealthCheck,
    app_name: str,
    client: httpx.AsyncClient | None = None,
) -> HealthCheckResult:
    start = time.perf_counter()
    owns_client = client is None
    active_client = client or httpx.AsyncClient(timeout=check.timeout_seconds)
    try:
        resp = await active_client.get(str(check.url), timeout=check.timeout_seconds)
        passed = resp.status_code == check.expected_status
        error = None if passed else f"Expected HTTP {check.expected_status}, got {resp.status_code}"
    except httpx.HTTPError as exc:
        passed, error = False, f"HTTP error: {exc}"
    finally:
        if owns_client:
            await active_client.aclose()

    return HealthCheckResult(
        app=app_name,
        check_name=check.name,
        check_type="http",
        passed=passed,
        latency_ms=int((time.perf_counter() - start) * 1000),
        error=error,
    )


# Execute an async TCP connect probe against host:port with a timeout.
async def run_tcp_check(check: TcpHealthCheck, app_name: str) -> HealthCheckResult:
    start = time.perf_counter()
    try:
        _, writer = await asyncio.wait_for(
            asyncio.open_connection(check.host, check.port),
            timeout=check.timeout_seconds,
        )
        writer.close()
        await writer.wait_closed()
        passed, error = True, None
    except (OSError, TimeoutError) as exc:
        passed, error = False, f"TCP {check.host}:{check.port} unreachable: {exc}"

    return HealthCheckResult(
        app=app_name,
        check_name=check.name,
        check_type="tcp",
        passed=passed,
        latency_ms=int((time.perf_counter() - start) * 1000),
        error=error,
    )


# Send a golden canary question to an LLM/RAG endpoint and verify a non-empty answer (PRD WCH-6).
async def run_canary_check(
    check: CanaryQuestionCheck,
    app_name: str,
    client: httpx.AsyncClient | None = None,
) -> HealthCheckResult:
    start = time.perf_counter()
    owns_client = client is None
    active_client = client or httpx.AsyncClient(timeout=check.timeout_seconds)
    try:
        resp = await active_client.post(
            str(check.url),
            json={check.question_field: check.question},
            timeout=check.timeout_seconds,
        )
        if resp.status_code != 200:
            passed, error = False, f"Canary HTTP {resp.status_code} (expected 200)"
        else:
            body = resp.json()
            answer = str(body.get(check.answer_field, "") if isinstance(body, dict) else "").strip()
            if len(answer) < check.min_answer_chars:
                passed = False
                error = f"Canary answer in '{check.answer_field}' empty or shorter than {check.min_answer_chars} chars"
            else:
                passed, error = True, None
    except (httpx.HTTPError, ValueError) as exc:
        passed, error = False, f"Canary probe failed: {exc}"
    finally:
        if owns_client:
            await active_client.aclose()

    return HealthCheckResult(
        app=app_name,
        check_name=check.name,
        check_type="canary_question",
        passed=passed,
        latency_ms=int((time.perf_counter() - start) * 1000),
        error=error,
    )


# Dispatch a typed HealthCheckConfig to the corresponding async probe runner.
async def run_health_check(
    check: HealthCheckConfig,
    app_name: str,
    client: httpx.AsyncClient | None = None,
) -> HealthCheckResult:
    if isinstance(check, HttpHealthCheck):
        return await run_http_check(check, app_name, client=client)
    if isinstance(check, TcpHealthCheck):
        return await run_tcp_check(check, app_name)
    if isinstance(check, CanaryQuestionCheck):
        return await run_canary_check(check, app_name, client=client)
    raise TypeError(f"Unsupported health check type: {type(check).__name__}")


class FailureTracker:
    """Tracks consecutive failures per (app, check_name) to avoid flapping alerts (PRD WCH-3)."""

    # Initialize tracker with the consecutive failure threshold required to declare an incident.
    def __init__(self, threshold: int = 3) -> None:
        if threshold < 1:
            raise ValueError("threshold must be >= 1")
        self.threshold = threshold
        self._streaks: dict[tuple[str, str], int] = {}

    # Record a check outcome and return True only when consecutive failures reach threshold.
    def record(self, app: str, check_name: str, passed: bool) -> bool:
        key = (app, check_name)
        if passed:
            self._streaks[key] = 0
            return False
        self._streaks[key] = self._streaks.get(key, 0) + 1
        return self._streaks[key] >= self.threshold

    # Return the current consecutive failure count for a given (app, check_name).
    def streak(self, app: str, check_name: str) -> int:
        return self._streaks.get((app, check_name), 0)
