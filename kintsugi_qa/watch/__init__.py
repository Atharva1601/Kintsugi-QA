"""Watch loop: Playwright journey runner, health checks, dedupe, and scheduler."""

from kintsugi_qa.watch.dedupe import AlertDeduper, compute_fingerprint
from kintsugi_qa.watch.health import (
    FailureTracker,
    HealthCheckResult,
    run_canary_check,
    run_health_check,
    run_http_check,
    run_tcp_check,
)
from kintsugi_qa.watch.journey import (
    build_smoke_journey,
    classify_signal,
    execute_step,
    resolve_allowed_url,
    run_journey,
    run_journey_on_page,
)
from kintsugi_qa.watch.models import (
    HttpErrorSignal,
    JourneyResult,
    JourneySpec,
    JourneyStep,
    load_journey,
)
from kintsugi_qa.watch.scheduler import WatchCycleReport, WatchRunner

__all__ = [
    "AlertDeduper",
    "FailureTracker",
    "HealthCheckResult",
    "HttpErrorSignal",
    "JourneyResult",
    "JourneySpec",
    "JourneyStep",
    "WatchCycleReport",
    "WatchRunner",
    "build_smoke_journey",
    "classify_signal",
    "compute_fingerprint",
    "execute_step",
    "load_journey",
    "resolve_allowed_url",
    "run_canary_check",
    "run_health_check",
    "run_http_check",
    "run_journey",
    "run_journey_on_page",
    "run_tcp_check",
]
