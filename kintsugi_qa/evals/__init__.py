"""Evaluation harness, metrics (S1, S2, S4), calibration, and Markdown/JSON writers."""

from kintsugi_qa.evals.calibration import (
    CoveragePoint,
    FaultCaseRun,
    S2Metrics,
    compute_coverage_curve,
    compute_ece,
    compute_s2_s4_metrics,
)
from kintsugi_qa.evals.metrics import BugCaseRun, S1Metrics, compute_s1_metrics
from kintsugi_qa.evals.s1_runner import (
    format_s1_markdown,
    load_bugs_catalog,
    run_s1_suite,
    write_s1_artifacts,
)
from kintsugi_qa.evals.s2_runner import (
    build_fault_scenario,
    format_s2_markdown,
    run_s2_suite,
    run_single_fault_trial,
    write_s2_artifacts,
)

__all__ = [
    "BugCaseRun",
    "CoveragePoint",
    "FaultCaseRun",
    "S1Metrics",
    "S2Metrics",
    "build_fault_scenario",
    "compute_coverage_curve",
    "compute_ece",
    "compute_s1_metrics",
    "compute_s2_s4_metrics",
    "format_s1_markdown",
    "format_s2_markdown",
    "load_bugs_catalog",
    "run_s1_suite",
    "run_s2_suite",
    "run_single_fault_trial",
    "write_s1_artifacts",
    "write_s2_artifacts",
]
