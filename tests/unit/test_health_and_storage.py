"""Unit tests for HTTP/TCP health checks, FailureTracker, and SQLite CheckStore."""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest
from pydantic import HttpUrl

from kintsugi_qa.config import HttpHealthCheck, TcpHealthCheck
from kintsugi_qa.storage import CheckStore
from kintsugi_qa.watch import FailureTracker, run_health_check

pytestmark = pytest.mark.unit


# Verify HTTP health check passes on expected 200 and fails on 503 or transport error.
async def test_http_health_check_pass_and_fail() -> None:
    check = HttpHealthCheck(name="shop_api", type="http", url=HttpUrl("http://localhost:8001/health"))

    # Return 200 OK via mock transport.
    ok_transport = httpx.MockTransport(lambda _: httpx.Response(200, json={"status": "ok"}))
    async with httpx.AsyncClient(transport=ok_transport) as client:
        res = await run_health_check(check, "shop", client=client)
        assert res.passed is True
        assert res.error is None

    # Return 503 Service Unavailable via mock transport.
    fail_transport = httpx.MockTransport(lambda _: httpx.Response(503))
    async with httpx.AsyncClient(transport=fail_transport) as client:
        res = await run_health_check(check, "shop", client=client)
        assert res.passed is False
        assert "503" in (res.error or "")

    # Raise ConnectError via mock transport.
    def _raise(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    async with httpx.AsyncClient(transport=httpx.MockTransport(_raise)) as client:
        res = await run_health_check(check, "shop", client=client)
        assert res.passed is False
        assert "HTTP error" in (res.error or "")


# Verify TCP health check passes against an open local socket and fails on a closed port.
async def test_tcp_health_check_open_and_closed_port() -> None:
    # Accept and immediately close incoming TCP probe connections.
    async def _noop(_: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(_noop, "127.0.0.1", 0)
    open_port = server.sockets[0].getsockname()[1]
    try:
        ok_check = TcpHealthCheck(name="db", type="tcp", host="127.0.0.1", port=open_port, timeout_seconds=1.0)
        res = await run_health_check(ok_check, "shop")
        assert res.passed is True
        assert res.error is None
    finally:
        server.close()
        await server.wait_closed()

    closed_check = TcpHealthCheck(name="db", type="tcp", host="127.0.0.1", port=open_port, timeout_seconds=0.5)
    fail_res = await run_health_check(closed_check, "shop")
    assert fail_res.passed is False
    assert "unreachable" in (fail_res.error or "")


# Verify FailureTracker ignores flapping failures and triggers only at N consecutive failures.
def test_failure_tracker_prevents_flapping() -> None:
    tracker = FailureTracker(threshold=3)
    assert tracker.record("shop", "shop_api", False) is False
    assert tracker.record("shop", "shop_api", False) is False
    assert tracker.streak("shop", "shop_api") == 2

    # A passing check resets the streak so transient blips do not alert.
    assert tracker.record("shop", "shop_api", True) is False
    assert tracker.streak("shop", "shop_api") == 0

    # Three consecutive failures trigger an incident.
    assert tracker.record("shop", "shop_api", False) is False
    assert tracker.record("shop", "shop_api", False) is False
    assert tracker.record("shop", "shop_api", False) is True


# Verify CheckStore persists results to SQLite and accurately counts trailing failures.
def test_check_store_sqlite_persistence_and_streak(tmp_path: Path) -> None:
    db_file = tmp_path / "kintsugi.db"
    store = CheckStore(db_file)
    try:
        store.record(app="shop", check_name="shop_api", passed=True, latency_ms=25)
        store.record(app="shop", check_name="shop_api", passed=False, latency_ms=110, error="HTTP 503")
        store.record(app="shop", check_name="shop_api", passed=False, latency_ms=105, error="HTTP 503")

        rows = store.recent("shop", "shop_api", limit=5)
        assert len(rows) == 3
        assert rows[0].status == "fail"
        assert store.consecutive_failures("shop", "shop_api") == 2

        store.record(app="shop", check_name="shop_api", passed=True, latency_ms=20)
        assert store.consecutive_failures("shop", "shop_api") == 0
    finally:
        store.close()
