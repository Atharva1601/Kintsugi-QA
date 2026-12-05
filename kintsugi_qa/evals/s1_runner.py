"""Suite S1 bug-detection evaluation harness and Markdown/JSON report writer (PRD RPT-1)."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import yaml

from kintsugi_qa.evals.metrics import BugCaseRun, S1Metrics, compute_s1_metrics

BugTrialExecutor = Callable[[dict[str, Any], int], Awaitable[BugCaseRun]]


# Load the hand-written planted-bug catalog from `demo_app/bugs.yaml`.
def load_bugs_catalog(path: str | Path) -> list[dict[str, Any]]:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    return list(data.get("bugs", []))


# Run Suite S1 across all catalog entries for `repeats` iterations using an injected trial executor.
async def run_s1_suite(
    bugs: list[dict[str, Any]],
    executor: BugTrialExecutor,
    *,
    repeats: int = 3,
) -> tuple[list[BugCaseRun], S1Metrics]:
    if repeats < 1:
        raise ValueError("repeats must be >= 1")
    runs: list[BugCaseRun] = []
    for rep in range(1, repeats + 1):
        for bug in bugs:
            runs.append(await executor(bug, rep))
    return runs, compute_s1_metrics(runs)


# Format Suite S1 metrics and per-case pass rates into a concise Markdown report.
def format_s1_markdown(metrics: S1Metrics, runs: list[BugCaseRun], label: str = "s1_v1") -> str:
    by_case: dict[str, list[BugCaseRun]] = {}
    for r in runs:
        by_case.setdefault(r.case_id, []).append(r)

    rows = [
        f"| `{cid}` | {trials[0].app} | {sum(t.detected for t in trials)}/{len(trials)} |"
        for cid, trials in by_case.items()
    ]
    table = "\n".join(rows)
    return (
        f"# Suite S1 Detection Report (`{label}`)\n\n"
        f"| Metric | Value |\n|---|---|\n"
        f"| Total Trials | {metrics.total_runs} |\n"
        f"| Recall | {metrics.recall:.1%} |\n"
        f"| Precision | {metrics.precision:.1%} |\n"
        f"| False-Alarm Rate | {metrics.false_alarm_rate:.1%} |\n"
        f"| Duplicate-Alert Rate | {metrics.duplicate_alert_rate:.1%} |\n"
        f"| Mean Time to Detect | {metrics.mean_ttd_ms:.1f} ms (±{metrics.std_ttd_ms:.1f} ms) |\n\n"
        f"## Per-Case Detection\n\n| Case | App | Detected |\n|---|---|---|\n{table}\n"
    )


# Write both JSON and Markdown Suite S1 artifacts into `output_dir` (PRD RPT-1).
def write_s1_artifacts(
    output_dir: str | Path,
    label: str,
    metrics: S1Metrics,
    runs: list[BugCaseRun],
) -> tuple[Path, Path]:
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    json_path = out / f"{label}.json"
    md_path = out / f"{label}.md"

    payload = {
        "suite": "S1",
        "label": label,
        "metrics": metrics.model_dump(),
        "runs": [r.model_dump() for r in runs],
    }
    json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    md_path.write_text(format_s1_markdown(metrics, runs, label=label), encoding="utf-8")
    return json_path, md_path
