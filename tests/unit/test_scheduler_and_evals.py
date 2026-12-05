"""Unit tests for WatchRunner, APScheduler loop, and Suite S1 evaluation metrics/harness."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from kintsugi_qa.alerts import MemoryAlertSink
from kintsugi_qa.config import AppConfig
from kintsugi_qa.evals import (
    BugCaseRun,
    compute_s1_metrics,
    load_bugs_catalog,
    run_s1_suite,
    write_s1_artifacts,
)
from kintsugi_qa.storage import CheckStore
from kintsugi_qa.watch import JourneyResult, WatchRunner

pytestmark = pytest.mark.unit


# Build a minimal valid AppConfig with one journey and configurable failure_threshold.
def _make_app_config(threshold: int = 3) -> AppConfig:
    return AppConfig.model_validate(
        {
            "app": "shop",
            "base_url": "http://localhost:8001",
            "journeys": [{"name": "shop_checkout", "file": "journeys/shop_checkout.json", "critical": True}],
            "failure_threshold": threshold,
            "containers": ["shop-api"],
            "allowed_actions": ["restart_container"],
            "approval": {"authorized_user_ids": ["U123"]},
            "alerts": {"slack": {"channel_id": "C123"}},
        }
    )


# Verify WatchRunner suppresses flapping, fires once at threshold, dedupes repeats, and closes on heal.
async def test_watch_runner_incident_lifecycle() -> None:
    outcomes = [
        # Flapping: 2 fails then 1 pass -> 0 alerts
        JourneyResult(journey="shop_checkout", app="shop", passed=False, signal_type="http_error_500", error="500", latency_ms=100),
        JourneyResult(journey="shop_checkout", app="shop", passed=False, signal_type="http_error_500", error="500", latency_ms=100),
        JourneyResult(journey="shop_checkout", app="shop", passed=True, signal_type="ok", latency_ms=80),
        # Real outage: 4 consecutive fails -> opens 1 incident on 3rd, dedupes 4th
        JourneyResult(journey="shop_checkout", app="shop", passed=False, signal_type="http_error_500", error="500", latency_ms=110),
        JourneyResult(journey="shop_checkout", app="shop", passed=False, signal_type="http_error_500", error="500", latency_ms=115),
        JourneyResult(journey="shop_checkout", app="shop", passed=False, signal_type="http_error_500", error="500", latency_ms=120),
        JourneyResult(journey="shop_checkout", app="shop", passed=False, signal_type="http_error_500", error="500", latency_ms=125),
        # Recovery -> sends resolution and closes incident
        JourneyResult(journey="shop_checkout", app="shop", passed=True, signal_type="ok", latency_ms=75),
    ]
    it = iter(outcomes)

    # Return next synthetic JourneyResult from sequence.
    async def _fake_exec(_: str) -> JourneyResult:
        return next(it)

    store = CheckStore(":memory:")
    sink = MemoryAlertSink()
    hook_calls: list[int] = []

    # Record incident hook invocation and forward alert to sink.
    async def _on_inc(inc_id: int, alert: Any) -> None:
        hook_calls.append(inc_id)
        await sink.send_alert(alert)

    try:
        runner = WatchRunner(
            _make_app_config(threshold=3),
            store=store,
            sink=sink,
            journey_executor=_fake_exec,
            on_incident=_on_inc,
        )
        for _ in range(len(outcomes)):
            await runner.run_once()

        assert len(sink.alerts) == 1
        assert hook_calls == [sink.alerts[0].incident_id]
        assert len(sink.resolutions) == 1
        assert "recovered" in sink.resolutions[0][1]
    finally:
        store.close()


# Verify overlapping runs of the same journey are skipped cleanly when already locked.
async def test_watch_runner_skips_overlapping_execution() -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    # Block until `release` is set to simulate a slow in-flight journey.
    async def _slow_exec(name: str) -> JourneyResult:
        started.set()
        await release.wait()
        return JourneyResult(journey=name, app="shop", passed=True, latency_ms=500)

    store = CheckStore(":memory:")
    try:
        runner = WatchRunner(_make_app_config(), store=store, journey_executor=_slow_exec)
        task1 = asyncio.create_task(runner.check_single_journey(0))
        await started.wait()

        # Second concurrent call returns (None, None) immediately instead of piling up.
        skipped = await runner.check_single_journey(0)
        assert skipped == (None, None)

        release.set()
        first_res, _ = await task1
        assert first_res is not None and first_res.passed is True
    finally:
        store.close()


# Verify run_forever starts APScheduler and shuts down cleanly when stop_event is set.
async def test_watch_runner_run_forever_clean_stop() -> None:
    # Return passing synthetic JourneyResult.
    async def _fast_exec(name: str) -> JourneyResult:
        return JourneyResult(journey=name, app="shop", passed=True, latency_ms=10)

    store = CheckStore(":memory:")
    stop = asyncio.Event()
    try:
        runner = WatchRunner(_make_app_config(), store=store, journey_executor=_fast_exec)
        loop_task = asyncio.create_task(runner.run_forever(journey_interval_seconds=1, stop_event=stop))
        await asyncio.sleep(0.05)
        stop.set()
        await asyncio.wait_for(loop_task, timeout=2.0)
    finally:
        store.close()


# Verify Suite S1 metrics calculation (recall, precision, FAR, duplicate rate, and TTD stats).
def test_compute_s1_metrics() -> None:
    runs = [
        BugCaseRun(case_id="B01", app="shop", bug_planted=True, detected=True, alerts_fired=1, time_to_detect_ms=400),
        BugCaseRun(case_id="B02", app="shop", bug_planted=True, detected=True, alerts_fired=2, time_to_detect_ms=600),
        BugCaseRun(case_id="B03", app="shop", bug_planted=True, detected=False, alerts_fired=0),
        BugCaseRun(case_id="H01", app="shop", bug_planted=False, detected=False, alerts_fired=0),
        BugCaseRun(case_id="H02", app="shop", bug_planted=False, detected=True, alerts_fired=1),
    ]
    m = compute_s1_metrics(runs)
    assert m.recall == pytest.approx(2 / 3, rel=1e-3)
    assert m.precision == pytest.approx(2 / 3, rel=1e-3)
    assert m.false_alarm_rate == pytest.approx(0.5, rel=1e-3)
    assert m.duplicate_alert_rate == pytest.approx(1 / 4, rel=1e-3)
    assert m.mean_ttd_ms == 500.0


# Verify Suite S1 harness runs across all 18 catalog bugs x 3 repeats and writes JSON + Markdown.
async def test_run_s1_suite_and_write_artifacts(project_root: Path, tmp_path: Path) -> None:
    bugs = load_bugs_catalog(project_root / "demo_app" / "bugs.yaml")
    assert len(bugs) == 18

    # Simulate deterministic detection of every planted bug in 250ms.
    async def _sim_trial(bug: dict[str, Any], repeat: int) -> BugCaseRun:
        return BugCaseRun(
            case_id=bug["id"],
            app=bug["app"],
            bug_planted=True,
            detected=True,
            alerts_fired=1,
            time_to_detect_ms=240 + repeat * 5,
        )

    runs, metrics = await run_s1_suite(bugs, _sim_trial, repeats=3)
    assert len(runs) == 54
    assert metrics.recall == 1.0
    assert metrics.duplicate_alert_rate == 0.0

    json_path, md_path = write_s1_artifacts(tmp_path, "s1_test", metrics, runs)
    assert json.loads(json_path.read_text(encoding="utf-8"))["metrics"]["recall"] == 1.0
    assert "Recall | 100.0%" in md_path.read_text(encoding="utf-8")
