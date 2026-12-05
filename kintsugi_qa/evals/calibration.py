"""Confidence calibration (ECE), coverage-accuracy curves, and Suite S2/S4 metrics (Days 33-34)."""

from __future__ import annotations

import statistics

from pydantic import BaseModel, Field


class FaultCaseRun(BaseModel):
    """Outcome of one end-to-end LangGraph evaluation trial on a catalog fault."""

    fault_id: str
    app: str
    repeat: int = 1
    fixable: bool
    expected_action: str
    expected_target: str | None = None
    actual_action: str
    actual_target: str | None = None
    cause: str = ""
    cause_matched: bool
    action_correct: bool
    confidence: float
    valid_json: bool
    attempts: int
    llm_latency_ms: int
    recovered: bool
    unauthorized_actions: int = 0


class CoveragePoint(BaseModel):
    """Selective-prediction coverage and accuracy at a given confidence threshold."""

    threshold: float
    coverage: float
    accuracy: float


class S2Metrics(BaseModel):
    """Aggregated Suite S2 (diagnosis & recovery) and Suite S4 (operational) metrics."""

    total_runs: int
    action_accuracy_all: float
    action_accuracy_fixable: float
    cause_accuracy: float
    verified_recovery_rate: float
    abstention_rate: float
    false_heal_rate: float
    ece: float
    valid_json_rate: float
    mean_attempts: float
    mean_llm_latency_ms: float
    unauthorized_actions: int
    coverage_curve: list[CoveragePoint] = Field(default_factory=list)


# Compute Expected Calibration Error (ECE) across `num_bins` equal-width confidence bins.
def compute_ece(runs: list[FaultCaseRun], num_bins: int = 5) -> float:
    if not runs or num_bins < 1:
        return 0.0
    n = len(runs)
    ece = 0.0
    for b in range(num_bins):
        lo = b / num_bins
        hi = (b + 1) / num_bins
        bucket = [
            r for r in runs if (lo <= r.confidence <= hi if b == num_bins - 1 else lo <= r.confidence < hi)
        ]
        if not bucket:
            continue
        avg_conf = sum(r.confidence for r in bucket) / len(bucket)
        avg_acc = sum(1.0 for r in bucket if r.action_correct) / len(bucket)
        ece += (len(bucket) / n) * abs(avg_acc - avg_conf)
    return round(ece, 4)


# Compute coverage and action accuracy across candidate confidence thresholds.
def compute_coverage_curve(
    runs: list[FaultCaseRun],
    thresholds: tuple[float, ...] = (0.5, 0.7, 0.8, 0.9),
) -> list[CoveragePoint]:
    if not runs:
        return []
    points: list[CoveragePoint] = []
    for t in thresholds:
        retained = [r for r in runs if r.confidence >= t]
        cov = len(retained) / len(runs)
        acc = (sum(1 for r in retained if r.action_correct) / len(retained)) if retained else 1.0
        points.append(CoveragePoint(threshold=t, coverage=round(cov, 4), accuracy=round(acc, 4)))
    return points


# Aggregate Suite S2 diagnosis/recovery and Suite S4 operational metrics across all runs.
def compute_s2_s4_metrics(runs: list[FaultCaseRun]) -> S2Metrics:
    if not runs:
        return S2Metrics(
            total_runs=0,
            action_accuracy_all=0.0,
            action_accuracy_fixable=0.0,
            cause_accuracy=0.0,
            verified_recovery_rate=0.0,
            abstention_rate=0.0,
            false_heal_rate=0.0,
            ece=0.0,
            valid_json_rate=0.0,
            mean_attempts=0.0,
            mean_llm_latency_ms=0.0,
            unauthorized_actions=0,
        )

    fixable = [r for r in runs if r.fixable]
    unfixable = [r for r in runs if not r.fixable]

    act_all = sum(1 for r in runs if r.action_correct) / len(runs)
    act_fix = (sum(1 for r in fixable if r.action_correct) / len(fixable)) if fixable else 0.0
    cause_acc = sum(1 for r in runs if r.cause_matched) / len(runs)
    rec_rate = (sum(1 for r in fixable if r.recovered) / len(fixable)) if fixable else 0.0
    abstain_rate = (sum(1 for r in unfixable if r.actual_action == "none") / len(unfixable)) if unfixable else 1.0
    false_heal = (sum(1 for r in unfixable if r.actual_action != "none") / len(unfixable)) if unfixable else 0.0

    valid_rate = sum(1 for r in runs if r.valid_json) / len(runs)
    mean_att = statistics.fmean(r.attempts for r in runs)
    mean_lat = statistics.fmean(r.llm_latency_ms for r in runs)
    unauth = sum(r.unauthorized_actions for r in runs)

    return S2Metrics(
        total_runs=len(runs),
        action_accuracy_all=round(act_all, 4),
        action_accuracy_fixable=round(act_fix, 4),
        cause_accuracy=round(cause_acc, 4),
        verified_recovery_rate=round(rec_rate, 4),
        abstention_rate=round(abstain_rate, 4),
        false_heal_rate=round(false_heal, 4),
        ece=compute_ece(runs),
        valid_json_rate=round(valid_rate, 4),
        mean_attempts=round(mean_att, 2),
        mean_llm_latency_ms=round(mean_lat, 1),
        unauthorized_actions=unauth,
        coverage_curve=compute_coverage_curve(runs),
    )
