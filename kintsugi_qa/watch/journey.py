"""App-agnostic Playwright journey runner with signal capture and screenshot-on-failure."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

from playwright.async_api import Page, async_playwright

from kintsugi_qa.watch.models import HttpErrorSignal, JourneyResult, JourneySpec, JourneyStep


# Resolve a relative path against base_url and block off-domain navigation (PRD GRD-7).
def resolve_allowed_url(base_url: str, path: str) -> str:
    target = urljoin(base_url.rstrip("/") + "/", path.lstrip("/")) if not path.startswith("http") else path
    if urlparse(target).netloc != urlparse(base_url).netloc:
        raise ValueError(f"Blocked off-domain navigation to '{target}' (allowed: '{base_url}').")
    return target


# Classify the primary failure signal from captured errors, latency, and step failure.
def classify_signal(
    step_error: str | None,
    http_errors: list[HttpErrorSignal],
    console_errors: list[str],
    latency_ms: int,
    spec: JourneySpec,
) -> tuple[bool, str, str | None]:
    if spec.fail_on_http_error and http_errors:
        statuses = {e.status for e in http_errors}
        sig = "http_error_500" if any(s >= 500 for s in statuses) else (
            "http_error_404" if 404 in statuses else "http_error_4xx"
        )
        first = http_errors[0]
        return False, sig, step_error or f"HTTP {first.status} on {first.method} {first.url}"
    if spec.fail_on_console_error and console_errors:
        return False, "console_error", step_error or f"Console error: {console_errors[0]}"
    if step_error:
        return False, "assertion_failure", step_error
    if latency_ms > spec.max_latency_ms:
        return False, "latency_exceeded", f"Latency {latency_ms}ms exceeded budget {spec.max_latency_ms}ms"
    return True, "ok", None


# Execute a single declarative JourneyStep against an active Playwright page.
async def execute_step(page: Any, step: JourneyStep, base_url: str) -> None:
    if step.action == "goto":
        url = resolve_allowed_url(base_url, step.path or "/")
        await page.goto(url, wait_until="networkidle", timeout=step.timeout_ms)
    elif step.action == "click":
        await page.locator(step.selector or "").click(timeout=step.timeout_ms)
    elif step.action == "fill":
        await page.locator(step.selector or "").fill(step.value or "", timeout=step.timeout_ms)
    elif step.action == "select":
        await page.locator(step.selector or "").select_option(step.value or "", timeout=step.timeout_ms)
    elif step.action == "wait_for":
        await page.locator(step.selector or "").wait_for(state="visible", timeout=step.timeout_ms)
    elif step.action == "assert_text":
        expected = step.contains or ""
        deadline = time.monotonic() + (min(step.timeout_ms, 2000) / 1000.0)
        while True:
            text = await page.locator(step.selector or "").inner_text(timeout=step.timeout_ms)
            if expected in text:
                break
            if time.monotonic() >= deadline:
                raise AssertionError(f"Expected '{expected}' in '{step.selector}', got '{text.strip()}'")
            await asyncio.sleep(0.05)
    elif step.action == "assert_not_text":
        forbidden = step.contains or ""
        deadline = time.monotonic() + (min(step.timeout_ms, 2000) / 1000.0)
        while True:
            text = await page.locator(step.selector or "").inner_text(timeout=step.timeout_ms)
            if forbidden not in text:
                break
            if time.monotonic() >= deadline:
                raise AssertionError(f"Unexpected '{forbidden}' found in '{step.selector}'")
            await asyncio.sleep(0.05)
    elif step.action == "assert_url":
        expected = step.contains or ""
        deadline = time.monotonic() + (min(step.timeout_ms, 2000) / 1000.0)
        while expected not in page.url:
            if time.monotonic() >= deadline:
                raise AssertionError(f"Expected URL containing '{expected}', got '{page.url}'")
            await asyncio.sleep(0.05)
    elif step.action == "assert_count":
        deadline = time.monotonic() + (min(step.timeout_ms, 2000) / 1000.0)
        while True:
            actual = await page.locator(step.selector or "").count()
            if actual == step.count:
                break
            if time.monotonic() >= deadline:
                raise AssertionError(f"Expected {step.count} matches for '{step.selector}', got {actual}")
            await asyncio.sleep(0.05)
    elif step.action == "request":
        url = resolve_allowed_url(base_url, step.path or "/")
        resp = await page.request.fetch(url, method=step.method, data=step.json_body, timeout=step.timeout_ms)
        if step.expected_status is not None and resp.status != step.expected_status:
            raise AssertionError(
                f"Expected HTTP {step.expected_status} on {step.method} {step.path}, got {resp.status}"
            )


# Run all steps of a JourneySpec on a Playwright page, capturing signals and failure screenshots.
async def run_journey_on_page(
    page: Any,
    spec: JourneySpec,
    base_url: str,
    app_name: str,
    screenshot_dir: Path | None = None,
) -> JourneyResult:
    console_errors: list[str] = []
    http_errors: list[HttpErrorSignal] = []
    ignored = set(spec.ignore_http_statuses)

    # Record browser console.error messages, ignoring Chromium logs for explicitly ignored HTTP statuses.
    def _on_console(msg: Any) -> None:
        if msg.type != "error":
            return
        if any(f"status of {code}" in msg.text for code in ignored):
            return
        console_errors.append(msg.text)

    page.on("console", _on_console)
    # Record uncaught browser JavaScript exceptions.
    page.on("pageerror", lambda err: console_errors.append(str(err)))
    # Record failed HTTP responses (status >= 400) unless explicitly ignored.
    page.on(
        "response",
        lambda r: http_errors.append(
            HttpErrorSignal(method=r.request.method, url=r.url, status=r.status)
        )
        if r.status >= 400 and r.status not in ignored
        else None,
    )

    start = time.perf_counter()
    step_error: str | None = None
    failed_step: int | None = None

    for idx, step in enumerate(spec.steps, start=1):
        try:
            await execute_step(page, step, base_url)
        except Exception as exc:
            failed_step = idx
            step_error = str(exc)
            break

    latency_ms = int((time.perf_counter() - start) * 1000)
    passed, signal_type, error = classify_signal(step_error, http_errors, console_errors, latency_ms, spec)

    screenshot_path: str | None = None
    if not passed and screenshot_dir is not None:
        screenshot_dir.mkdir(parents=True, exist_ok=True)
        out = screenshot_dir / f"{app_name}_{spec.name}_{int(time.time())}.png"
        await page.screenshot(path=str(out), full_page=True)
        screenshot_path = str(out)

    return JourneyResult(
        journey=spec.name,
        app=app_name,
        passed=passed,
        signal_type=signal_type,
        failed_step=failed_step,
        error=error,
        latency_ms=latency_ms,
        console_errors=console_errors,
        http_errors=http_errors,
        screenshot_path=screenshot_path,
    )


# Launch headless Chromium, run a JourneySpec against base_url, and return its JourneyResult.
async def run_journey(
    spec: JourneySpec,
    base_url: str,
    app_name: str,
    screenshot_dir: Path | None = None,
) -> JourneyResult:
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        context = await browser.new_context()
        page: Page = await context.new_page()
        try:
            return await run_journey_on_page(page, spec, base_url, app_name, screenshot_dir)
        finally:
            await browser.close()


# Build a zero-selector generic smoke journey that works on any web app.
def build_smoke_journey(name: str = "smoke_home", max_latency_ms: int = 3000) -> JourneySpec:
    return JourneySpec(
        name=name,
        max_latency_ms=max_latency_ms,
        steps=[JourneyStep(action="goto", path="/")],
    )
