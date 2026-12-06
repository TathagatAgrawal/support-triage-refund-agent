"""Safety net for live LLM tests: never run them in CI, even if `-m live` is passed there.

Live tests spend real free-tier quota. They are excluded by default (`addopts = -m 'not live'` in
`pyproject.toml`), CI runs `pytest -m "not live"` explicitly, and this hook additionally skips them
whenever the `CI` environment variable is set (GitHub Actions sets `CI=true`).
"""

from __future__ import annotations

import os

import pytest


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Skip every live test when running under CI."""
    if not os.environ.get("CI"):
        return
    skip = pytest.mark.skip(reason="live LLM tests never run in CI (CI env var is set)")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip)
