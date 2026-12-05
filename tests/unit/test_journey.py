"""Unit tests for the Playwright journey runner, signal classification, and JSON journey files."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kintsugi_qa.config import load_app_config
from kintsugi_qa.watch import (
    HttpErrorSignal,
    JourneySpec,
    JourneyStep,
    build_smoke_journey,
    classify_signal,
    load_journey,
    resolve_allowed_url,
    run_journey_on_page,
)

pytestmark = pytest.mark.unit


class _FakeLocator:
    """Minimal fake Playwright locator for deterministic unit tests."""

    # Initialize locator with fake text and element count.
    def __init__(self, text: str = "", count_val: int = 1) -> None:
        self._text = text
        self._count = count_val

    # Simulate clicking an element.
    async def click(self, timeout: int = 5000) -> None:
        return None

    # Simulate filling an input field.
    async def fill(self, value: str, timeout: int = 5000) -> None:
        return None

    # Simulate selecting a dropdown option.
    async def select_option(self, value: str, timeout: int = 5000) -> None:
        return None

    # Simulate waiting for element visibility.
    async def wait_for(self, state: str = "visible", timeout: int = 5000) -> None:
        return None

    # Return configured inner text.
    async def inner_text(self, timeout: int = 5000) -> str:
        return self._text

    # Return configured match count.
    async def count(self) -> int:
        return self._count


class _FakePage:
    """Minimal fake Playwright page supporting listeners, locators, and screenshots."""

    # Initialize fake page state and event listener registry.
    def __init__(self, texts: dict[str, str] | None = None) -> None:
        self.url = ""
        self._texts = texts or {}
        self._handlers: dict[str, list[Any]] = {"console": [], "pageerror": [], "response": []}
        self.screenshots: list[str] = []

    # Register an event callback on console, pageerror, or response.
    def on(self, event: str, handler: Any) -> None:
        self._handlers.setdefault(event, []).append(handler)

    # Emit a synthetic event to registered listeners.
    def emit(self, event: str, payload: Any) -> None:
        for handler in self._handlers.get(event, []):
            handler(payload)

    # Simulate navigating to a URL.
    async def goto(self, url: str, wait_until: str = "networkidle", timeout: int = 5000) -> None:
        self.url = url

    # Return a fake locator backed by configured text map.
    def locator(self, selector: str) -> _FakeLocator:
        return _FakeLocator(text=self._texts.get(selector, ""))

    # Simulate saving a failure screenshot to disk.
    async def screenshot(self, path: str, full_page: bool = True) -> None:
        Path(path).write_bytes(b"fake-png")
        self.screenshots.append(path)


# Verify every journey referenced in shop, tasks, and bookings configs exists and validates.
@pytest.mark.parametrize("app_name", ["shop", "tasks", "bookings"])
def test_all_configured_journeys_load_cleanly(project_root: Path, app_name: str) -> None:
    cfg = load_app_config(
        project_root / "apps" / f"{app_name}.yaml",
        env={"SLACK_APPROVER_USER_ID": "U1", "SLACK_CHANNEL_ID": "C1"},
    )
    for j in cfg.journeys:
        spec = load_journey(project_root / j.file)
        assert spec.name == j.name
        assert len(spec.steps) >= 1


# Verify relative paths resolve under base_url and off-domain URLs are blocked (GRD-7).
def test_resolve_allowed_url() -> None:
    assert resolve_allowed_url("http://localhost:8001", "/board") == "http://localhost:8001/board"
    assert resolve_allowed_url("http://localhost:8001/", "api/items") == "http://localhost:8001/api/items"
    with pytest.raises(ValueError, match="Blocked off-domain"):
        resolve_allowed_url("http://localhost:8001", "https://evil.example.com/steal")


# Verify signal classification across HTTP errors, console errors, assertions, and latency.
def test_classify_signal_variants() -> None:
    spec = build_smoke_journey(max_latency_ms=1000)
    assert classify_signal(None, [], [], 250, spec) == (True, "ok", None)

    passed, sig, _ = classify_signal(
        None, [HttpErrorSignal(method="POST", url="/api/checkout", status=500)], [], 200, spec
    )
    assert (passed, sig) == (False, "http_error_500")

    passed, sig, _ = classify_signal(
        None, [HttpErrorSignal(method="GET", url="/static/missing.js", status=404)], [], 200, spec
    )
    assert (passed, sig) == (False, "http_error_404")

    passed, sig, _ = classify_signal(None, [], ["ReferenceError: x is not defined"], 200, spec)
    assert (passed, sig) == (False, "console_error")

    passed, sig, _ = classify_signal("Expected 'Order confirmed'", [], [], 200, spec)
    assert (passed, sig) == (False, "assertion_failure")

    passed, sig, _ = classify_signal(None, [], [], 2500, spec)
    assert (passed, sig) == (False, "latency_exceeded")


# Verify run_journey_on_page passes on healthy execution with no screenshot created.
async def test_run_journey_on_page_pass(tmp_path: Path) -> None:
    page = _FakePage(texts={"#result": "Order confirmed: ORD-1001"})
    spec = JourneySpec(
        name="shop_checkout",
        steps=[
            JourneyStep(action="goto", path="/"),
            JourneyStep(action="assert_text", selector="#result", contains="Order confirmed"),
        ],
    )
    result = await run_journey_on_page(page, spec, "http://localhost:8001", "shop", tmp_path)
    assert result.passed is True
    assert result.signal_type == "ok"
    assert result.screenshot_path is None


# Verify run_journey_on_page captures failure screenshot, console error, and failed step index.
async def test_run_journey_on_page_captures_failure_and_screenshot(tmp_path: Path) -> None:
    page = _FakePage(texts={"#result": "Error: gateway down"})
    spec = JourneySpec(
        name="shop_checkout",
        steps=[
            JourneyStep(action="goto", path="/"),
            JourneyStep(action="assert_text", selector="#result", contains="Order confirmed"),
        ],
    )
    page.on("goto", lambda _: None)
    result = await run_journey_on_page(page, spec, "http://localhost:8001", "shop", tmp_path)
    assert result.passed is False
    assert result.failed_step == 2
    assert result.signal_type == "assertion_failure"
    assert result.screenshot_path is not None
    assert Path(result.screenshot_path).exists()


# Verify HTTP response listener ignores configured statuses and records unexpected 500s.
async def test_run_journey_on_page_captures_http_and_console_signals() -> None:
    page = _FakePage()
    spec = JourneySpec(
        name="tasks_board",
        ignore_http_statuses=[422],
        steps=[JourneyStep(action="goto", path="/board")],
    )

    orig_goto = page.goto

    # Emit synthetic 422 (ignored), 500 (captured), and console error during goto.
    async def _goto_with_events(url: str, wait_until: str = "networkidle", timeout: int = 5000) -> None:
        await orig_goto(url, wait_until, timeout)
        page.emit("response", SimpleNamespace(status=422, url=url, request=SimpleNamespace(method="POST")))
        page.emit("response", SimpleNamespace(status=500, url=url, request=SimpleNamespace(method="POST")))
        page.emit("console", SimpleNamespace(type="error", text="Uncaught TypeError"))

    page.goto = _goto_with_events  # type: ignore[method-assign]
    result = await run_journey_on_page(page, spec, "http://localhost:8002", "tasks")
    assert result.passed is False
    assert result.signal_type == "http_error_500"
    assert len(result.http_errors) == 1
    assert result.console_errors == ["Uncaught TypeError"]
