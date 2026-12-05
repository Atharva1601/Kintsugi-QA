"""Unit tests for fingerprinting, cooldown dedupe, incident storage, and Slack Block Kit alerts."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from kintsugi_qa.alerts import (
    IncidentAlert,
    MemoryAlertSink,
    SlackAlertSink,
    build_slack_blocks,
    is_authorized_approver,
)
from kintsugi_qa.config import SlackAlertConfig
from kintsugi_qa.storage import CheckStore
from kintsugi_qa.watch import AlertDeduper, compute_fingerprint

pytestmark = pytest.mark.unit


class _FakeSlackClient:
    """Minimal fake Slack WebClient recording posted messages and uploaded files."""

    # Initialize empty message and file-upload call logs.
    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []
        self.uploads: list[dict[str, Any]] = []

    # Record chat_postMessage call and return a synthetic Slack message timestamp.
    def chat_postMessage(self, **kwargs: Any) -> dict[str, str]:  # noqa: N802
        self.messages.append(kwargs)
        return {"ts": "1700000000.000100"}

    # Record files_upload_v2 call.
    def files_upload_v2(self, **kwargs: Any) -> dict[str, bool]:
        self.uploads.append(kwargs)
        return {"ok": True}


# Verify compute_fingerprint normalizes case/whitespace and separates distinct signals.
def test_compute_fingerprint() -> None:
    fp1 = compute_fingerprint("Shop", " shop_checkout ", "HTTP_ERROR_500")
    fp2 = compute_fingerprint("shop", "shop_checkout", "http_error_500")
    fp3 = compute_fingerprint("shop", "shop_checkout", "latency_exceeded")
    assert fp1 == fp2
    assert len(fp1) == 16
    assert fp1 != fp3


# Verify AlertDeduper fires once within cooldown and re-enables after expiry or clear().
def test_alert_deduper_cooldown_and_clear() -> None:
    deduper = AlertDeduper(cooldown_seconds=300.0)
    fp = compute_fingerprint("shop", "shop_api", "http_error_500")

    assert deduper.should_alert(fp, now=1000.0) is True
    for offset in (10.0, 60.0, 299.0):
        assert deduper.should_alert(fp, now=1000.0 + offset) is False

    # After 300s cooldown expires, alerting is allowed again.
    assert deduper.should_alert(fp, now=1301.0) is True

    # Clearing on incident heal immediately allows the next outage to alert.
    deduper.clear(fp)
    assert deduper.should_alert(fp, now=1305.0) is True


# Verify CheckStore deduplicates open incidents and opens a fresh incident after close.
def test_incident_open_dedupe_and_close() -> None:
    store = CheckStore(":memory:")
    try:
        fp = compute_fingerprint("tasks", "tasks_api", "http_error_500")
        inc1, created1 = store.open_or_get_incident("tasks", fp)
        inc2, created2 = store.open_or_get_incident("tasks", fp)
        assert created1 is True
        assert created2 is False
        assert inc1.id == inc2.id

        closed = store.close_incident(inc1.id, resolution="healed")
        assert closed is not None and closed.status == "closed"

        inc3, created3 = store.open_or_get_incident("tasks", fp)
        assert created3 is True
        assert inc3.id != inc1.id
    finally:
        store.close()


# Verify Block Kit omits action buttons on report-only alerts and includes them when a fix is proposed.
def test_build_slack_blocks_report_only_vs_actionable() -> None:
    report_only = IncidentAlert(
        incident_id=7,
        app="shop",
        check_name="shop_checkout",
        signal_type="http_error_500",
        summary="Step 4 failed with HTTP 500",
        probable_cause="Application bug in /api/checkout",
        confidence=0.82,
    )
    blocks_ro = build_slack_blocks(report_only)
    assert not any(b["type"] == "actions" for b in blocks_ro)

    actionable = report_only.model_copy(update={"proposed_action": "restart_container(shop-api)"})
    blocks_act = build_slack_blocks(actionable)
    action_blocks = [b for b in blocks_act if b["type"] == "actions"]
    assert len(action_blocks) == 1
    action_ids = [el["action_id"] for el in action_blocks[0]["elements"]]
    assert action_ids == ["incident_approve", "incident_reject", "incident_evidence"]


# Verify SlackAlertSink posts Block Kit card, uploads screenshot in-thread, and posts resolution.
async def test_slack_alert_sink_sends_card_screenshot_and_resolution(tmp_path: Path) -> None:
    shot = tmp_path / "fail.png"
    shot.write_bytes(b"png-bytes")

    fake_client = _FakeSlackClient()
    cfg = SlackAlertConfig(channel_id="C999")
    sink = SlackAlertSink(cfg, client=fake_client)

    alert = IncidentAlert(
        incident_id=14,
        app="bookings",
        check_name="bookings_reserve_slot",
        signal_type="http_error_500",
        summary="Database connection refused",
        proposed_action="start_container(bookings-db)",
        screenshot_path=str(shot),
    )
    thread_ts = await sink.send_alert(alert)
    assert thread_ts == "1700000000.000100"
    assert len(fake_client.messages) == 1
    assert len(fake_client.uploads) == 1
    assert fake_client.uploads[0]["thread_ts"] == thread_ts

    await sink.send_resolution(14, "Recovered in 42s.", thread_id=thread_ts)
    assert len(fake_client.messages) == 2
    assert fake_client.messages[1]["thread_ts"] == thread_ts


# Verify MemoryAlertSink and Slack approver allowlist check.
async def test_memory_sink_and_approver_check() -> None:
    mem = MemoryAlertSink()
    alert = IncidentAlert(
        incident_id=1, app="shop", check_name="shop_api", signal_type="http_error_500", summary="Down"
    )
    tid = await mem.send_alert(alert)
    await mem.send_resolution(1, "Healed", tid)
    assert len(mem.alerts) == 1
    assert mem.resolutions == [(1, "Healed", "mem-ts-1")]

    assert is_authorized_approver("U123", ["U123", "U456"]) is True
    assert is_authorized_approver("U999", ["U123"]) is False
    assert is_authorized_approver("   ", ["U123"]) is False
