"""Watch loop runner and APScheduler orchestrator with resource reuse and overlap guards."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from playwright.async_api import Browser, async_playwright
from pydantic import BaseModel, Field

from kintsugi_qa.alerts import AlertSink, IncidentAlert, MemoryAlertSink
from kintsugi_qa.config import AppConfig
from kintsugi_qa.storage import CheckStore
from kintsugi_qa.watch.dedupe import AlertDeduper, compute_fingerprint
from kintsugi_qa.watch.health import FailureTracker, HealthCheckResult, run_health_check
from kintsugi_qa.watch.journey import run_journey_on_page
from kintsugi_qa.watch.models import JourneyResult, load_journey

IncidentCallback = Callable[[int, IncidentAlert], Awaitable[None]]


class WatchCycleReport(BaseModel):
    """Summary of a single one-shot execution across all configured checks and journeys."""

    app: str
    health_results: list[HealthCheckResult] = Field(default_factory=list)
    journey_results: list[JourneyResult] = Field(default_factory=list)
    incidents_opened: list[int] = Field(default_factory=list)

    # Return True only if every health check and journey in this cycle passed.
    @property
    def all_passed(self) -> bool:
        return all(h.passed for h in self.health_results) and all(j.passed for j in self.journey_results)


class WatchRunner:
    """Executes health checks and Playwright journeys, managing streaks, dedupe, and alerts."""

    # Initialize runner with config, SQLite store, alert sink, and optional incident hook.
    def __init__(
        self,
        config: AppConfig,
        *,
        store: CheckStore | None = None,
        sink: AlertSink | None = None,
        project_root: Path | None = None,
        screenshot_dir: Path | None = None,
        cooldown_seconds: float = 900.0,
        on_incident: IncidentCallback | None = None,
        journey_executor: Callable[[str], Awaitable[JourneyResult]] | None = None,
    ) -> None:
        self.config = config
        self.store = store or CheckStore()
        self.sink: AlertSink = sink or MemoryAlertSink()
        self.root = project_root or Path.cwd()
        self.screenshot_dir = screenshot_dir or (self.root / "data" / "screenshots")
        self.tracker = FailureTracker(threshold=config.failure_threshold)
        self.deduper = AlertDeduper(cooldown_seconds=cooldown_seconds)
        self.on_incident = on_incident
        self._journey_executor = journey_executor
        self._locks: dict[str, asyncio.Lock] = {}
        self._open_threads: dict[str, tuple[int, str | None]] = {}

    # Return a per-check asyncio.Lock so slow probes never overlap themselves.
    def _lock_for(self, name: str) -> asyncio.Lock:
        if name not in self._locks:
            self._locks[name] = asyncio.Lock()
        return self._locks[name]

    # Persist outcome, evaluate streak + dedupe, send alert on incident, or auto-close on recovery.
    async def _process_outcome(
        self,
        *,
        check_name: str,
        passed: bool,
        signal_type: str,
        latency_ms: int,
        error: str | None,
        critical: bool = True,
        screenshot_path: str | None = None,
    ) -> int | None:
        app = self.config.app
        self.store.record(
            app=app,
            check_name=check_name,
            passed=passed,
            latency_ms=latency_ms,
            error=error,
            screenshot_path=screenshot_path,
        )
        triggered = self.tracker.record(app, check_name, passed)

        if passed:
            resolved = self._open_threads.pop(check_name, None)
            if resolved is not None:
                inc_id, thread_id = resolved
                self.store.close_incident(inc_id, resolution="recovered")
                await self.sink.send_resolution(inc_id, f"`{check_name}` recovered and passed.", thread_id)
            return None

        if not triggered:
            return None

        fp = compute_fingerprint(app, check_name, signal_type)
        inc, _ = self.store.open_or_get_incident(app, fingerprint=fp)
        if not self.deduper.should_alert(fp):
            return None

        alert = IncidentAlert(
            incident_id=inc.id,
            app=app,
            severity="critical" if critical else "warning",
            check_name=check_name,
            signal_type=signal_type,
            summary=error or f"Check '{check_name}' failed {self.config.failure_threshold} consecutive times.",
            screenshot_path=screenshot_path,
        )
        if self.on_incident is not None:
            self._open_threads[check_name] = (inc.id, None)
            await self.on_incident(inc.id, alert)
            return inc.id

        thread_id = await self.sink.send_alert(alert)
        self._open_threads[check_name] = (inc.id, thread_id)
        return inc.id

    # Execute one health check under a non-overlapping lock and process its result.
    async def check_single_health(
        self,
        idx: int,
        client: httpx.AsyncClient | None = None,
    ) -> tuple[HealthCheckResult | None, int | None]:
        check = self.config.health_checks[idx]
        lock = self._lock_for(f"health:{check.name}")
        if lock.locked():
            return None, None
        async with lock:
            res = await run_health_check(check, self.config.app, client=client)
            sig = "ok" if res.passed else f"{res.check_type}_check_failed"
            inc_id = await self._process_outcome(
                check_name=res.check_name,
                passed=res.passed,
                signal_type=sig,
                latency_ms=res.latency_ms,
                error=res.error,
            )
            return res, inc_id

    # Execute one Playwright journey (reusing an open Browser when provided) and process its result.
    async def check_single_journey(
        self,
        idx: int,
        browser: Browser | None = None,
    ) -> tuple[JourneyResult | None, int | None]:
        jcfg = self.config.journeys[idx]
        lock = self._lock_for(f"journey:{jcfg.name}")
        if lock.locked():
            return None, None
        async with lock:
            if self._journey_executor is not None:
                res = await self._journey_executor(jcfg.name)
            else:
                spec = load_journey(self.root / jcfg.file)
                if browser is not None:
                    ctx = await browser.new_context()
                    page = await ctx.new_page()
                    try:
                        res = await run_journey_on_page(
                            page, spec, str(self.config.base_url), self.config.app, self.screenshot_dir
                        )
                    finally:
                        await ctx.close()
                else:
                    async with async_playwright() as pw:
                        b = await pw.chromium.launch(headless=True)
                        ctx = await b.new_context()
                        page = await ctx.new_page()
                        try:
                            res = await run_journey_on_page(
                                page, spec, str(self.config.base_url), self.config.app, self.screenshot_dir
                            )
                        finally:
                            await b.close()

            inc_id = await self._process_outcome(
                check_name=res.journey,
                passed=res.passed,
                signal_type=res.signal_type,
                latency_ms=res.latency_ms,
                error=res.error,
                critical=jcfg.critical,
                screenshot_path=res.screenshot_path,
            )
            return res, inc_id

    # Run all configured health checks and journeys once, sharing HTTP and browser resources.
    async def run_once(self) -> WatchCycleReport:
        report = WatchCycleReport(app=self.config.app)
        async with httpx.AsyncClient() as client:
            for i in range(len(self.config.health_checks)):
                h_res, inc_id = await self.check_single_health(i, client=client)
                if h_res is not None:
                    report.health_results.append(h_res)
                if inc_id is not None:
                    report.incidents_opened.append(inc_id)

        if not self.config.journeys:
            return report

        if self._journey_executor is not None:
            for i in range(len(self.config.journeys)):
                j_res, inc_id = await self.check_single_journey(i)
                if j_res is not None:
                    report.journey_results.append(j_res)
                if inc_id is not None:
                    report.incidents_opened.append(inc_id)
            return report

        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            try:
                for i in range(len(self.config.journeys)):
                    j_res, inc_id = await self.check_single_journey(i, browser=browser)
                    if j_res is not None:
                        report.journey_results.append(j_res)
                    if inc_id is not None:
                        report.incidents_opened.append(inc_id)
            finally:
                await browser.close()
        return report

    # Start APScheduler to run health checks and journeys continuously until stop_event is set.
    async def run_forever(
        self,
        *,
        journey_interval_seconds: int = 60,
        stop_event: asyncio.Event | None = None,
    ) -> None:
        scheduler = AsyncIOScheduler()
        async with httpx.AsyncClient() as client:
            for i, hc in enumerate(self.config.health_checks):
                scheduler.add_job(
                    self.check_single_health,
                    "interval",
                    seconds=hc.interval_seconds,
                    args=[i, client],
                    id=f"health:{hc.name}",
                    max_instances=1,
                    coalesce=True,
                )

            browser: Any = None
            pw_cm = async_playwright() if (self.config.journeys and self._journey_executor is None) else None
            pw = await pw_cm.__aenter__() if pw_cm is not None else None
            try:
                if pw is not None:
                    browser = await pw.chromium.launch(headless=True)
                for i, jc in enumerate(self.config.journeys):
                    scheduler.add_job(
                        self.check_single_journey,
                        "interval",
                        seconds=journey_interval_seconds,
                        args=[i, browser],
                        id=f"journey:{jc.name}",
                        max_instances=1,
                        coalesce=True,
                    )
                scheduler.start()
                stopper = stop_event or asyncio.Event()
                await stopper.wait()
            finally:
                scheduler.shutdown(wait=False)
                if browser is not None:
                    await browser.close()
                if pw_cm is not None:
                    await pw_cm.__aexit__(None, None, None)
