from __future__ import annotations

import os
import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--base-url",
        action="store",
        default=os.getenv("CONTRACT_BASE_URL", "https://dictionary.geezexperience.com"),
        help="Target base URL (e.g. https://dictionary.geezexperience.com or http://127.0.0.1:8080)",
    )
    parser.addoption(
        "--run-rate-limit",
        action="store_true",
        default=os.getenv("RUN_RATE_LIMIT_TESTS", "") in ("1", "true", "TRUE"),
        help="Also run destructive 429/cooldown/50-query tests (may temporarily throttle your IP).",
    )
    parser.addoption(
        "--headed",
        action="store_true",
        default=False,
        help="Launch Playwright browser in headed (visible) mode.",
    )
    parser.addoption(
        "--browser-channel",
        action="store",
        default=os.getenv("PLAYWRIGHT_CHANNEL", "chrome"),
        help="Playwright browser channel (e.g. 'chrome', 'msedge', or '' for bundled chromium).",
    )
    parser.addoption(
        "--session-cookie",
        action="store",
        default=os.getenv("GEEZ_SESSION_COOKIE", ""),
        help="Verified `__session` cookie value copied from a real Chrome browser after passing reCAPTCHA v3.",
    )


@pytest.fixture(scope="session")
def base_url(request: pytest.FixtureRequest) -> str:
    return str(request.config.getoption("--base-url")).rstrip("/")


@pytest.fixture(scope="session")
def run_rate_limit(request: pytest.FixtureRequest) -> bool:
    return bool(request.config.getoption("--run-rate-limit"))


@pytest.fixture(scope="session")
def headed(request: pytest.FixtureRequest) -> bool:
    return bool(request.config.getoption("--headed"))


@pytest.fixture(scope="session")
def browser_channel(request: pytest.FixtureRequest) -> str | None:
    val = str(request.config.getoption("--browser-channel") or "").strip()
    return val or None


@pytest.fixture(scope="session")
def session_cookie(request: pytest.FixtureRequest) -> str | None:
    val = str(request.config.getoption("--session-cookie") or "").strip()
    return val or None


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Run non-destructive tests first, then browser rate-limit tests, then bot rate-limit tests."""
    safe = [it for it in items if "run_rate_limit" not in getattr(it, "fixturenames", ())]
    destructive_user = [
        it
        for it in items
        if "run_rate_limit" in getattr(it, "fixturenames", ()) and "test_user_contracts" in str(it.fspath)
    ]
    destructive_bot = [
        it
        for it in items
        if "run_rate_limit" in getattr(it, "fixturenames", ()) and "test_user_contracts" not in str(it.fspath)
    ]
    items[:] = safe + destructive_user + destructive_bot
