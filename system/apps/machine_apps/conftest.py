"""Shared fixtures for Machine Apps tests."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from playwright.sync_api import Browser, sync_playwright

FORTRESS_CHROMIUM = Path("/opt/fortress/tilion-fortress/tilion")


@pytest.fixture(scope="module")
def module_browser() -> Iterator[Browser]:
    """One Chromium instance per test module, using the workspace's Fortress build when present."""
    launch_args = (
        {"executable_path": str(FORTRESS_CHROMIUM)}
        if FORTRESS_CHROMIUM.exists()
        else {}
    )
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(**launch_args)
        try:
            yield browser
        finally:
            browser.close()
