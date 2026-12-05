"""Shared pytest fixtures (mock LLM, temporary SQLite DBs, sample configs)."""

from pathlib import Path

import pytest


@pytest.fixture
def project_root() -> Path:
    """Return the repository root directory."""
    return Path(__file__).resolve().parent.parent
