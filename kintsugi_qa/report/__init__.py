"""Resilience report generator producing Markdown and JSON summaries."""

from kintsugi_qa.report.generator import (
    OutcomeBucket,
    ResilienceEntry,
    ResilienceReport,
    build_resilience_report,
    format_resilience_markdown,
    write_resilience_report,
)

__all__ = [
    "OutcomeBucket",
    "ResilienceEntry",
    "ResilienceReport",
    "build_resilience_report",
    "format_resilience_markdown",
    "write_resilience_report",
]
