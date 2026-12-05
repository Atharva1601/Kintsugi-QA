"""Objective, ground-truth evaluation metrics for Suite S1 bug detection (PRD §13.1)."""

from __future__ import annotations

import statistics

from pydantic import BaseModel


class BugCaseRun(BaseModel):
    """Single evaluation trial outcome for a planted bug or healthy baseline case."""

    case_id: str
    app: str
    bug_planted: bool
    detected: bool
    alerts_fired: int = 0
    time_to_detect_ms: int | None = None


class S1Metrics(BaseModel):
    """Aggregated Suite S1 bug detection metrics across trials and repeats."""

    total_runs: int
    recall: float
    precision: float
    false_alarm_rate: float
    duplicate_alert_rate: float
    mean_ttd_ms: float
    std_ttd_ms: float


# Compute recall, precision, false-alarm rate, duplicate-alert rate, and TTD stats.
def compute_s1_metrics(runs: list[BugCaseRun]) -> S1Metrics:
    if not runs:
        return S1Metrics(
            total_runs=0,
            recall=0.0,
            precision=0.0,
            false_alarm_rate=0.0,
            duplicate_alert_rate=0.0,
            mean_ttd_ms=0.0,
            std_ttd_ms=0.0,
        )

    tp = sum(1 for r in runs if r.bug_planted and r.detected)
    fn = sum(1 for r in runs if r.bug_planted and not r.detected)
    fp = sum(1 for r in runs if (not r.bug_planted) and r.detected)
    healthy = sum(1 for r in runs if not r.bug_planted)

    total_alerts = sum(r.alerts_fired for r in runs)
    extra_alerts = sum(max(0, r.alerts_fired - 1) for r in runs if r.alerts_fired > 0)
    ttds = [float(r.time_to_detect_ms) for r in runs if r.bug_planted and r.detected and r.time_to_detect_ms is not None]

    recall = tp / (tp + fn) if (tp + fn) else 0.0
    precision = tp / (tp + fp) if (tp + fp) else 1.0
    far = fp / healthy if healthy else 0.0
    dup_rate = extra_alerts / total_alerts if total_alerts else 0.0
    mean_ttd = statistics.fmean(ttds) if ttds else 0.0
    std_ttd = statistics.stdev(ttds) if len(ttds) >= 2 else 0.0

    return S1Metrics(
        total_runs=len(runs),
        recall=round(recall, 4),
        precision=round(precision, 4),
        false_alarm_rate=round(far, 4),
        duplicate_alert_rate=round(dup_rate, 4),
        mean_ttd_ms=round(mean_ttd, 2),
        std_ttd_ms=round(std_ttd, 2),
    )
