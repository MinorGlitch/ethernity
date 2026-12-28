"""Shared, opt-in fixtures for native filesystem tests."""

import os
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.support.calm import WAITS, pause_until_calm
from tests.support.environment import home_environment
from tests.support.process_clock import use_an_exact_process_clock

# For the real app in other processes. The first setup and the question about new versions would
# cover its Home.
os.environ["ETHERNITY_NO_UPDATE_CHECK"] = "1"
os.environ["ETHERNITY_NO_SETUP"] = "1"
# Before any test pauses: on Windows a pause would end while the app still works.
_PROCESS_CLOCK = use_an_exact_process_clock()
# A pause of a test ends when the app is calm, also where the machine is busy.
pause_until_calm()

pytest_plugins = ("tests.support.decryption", "tests.support.rendering")


def pytest_report_header() -> list[str]:
    return [_PROCESS_CLOCK] if _PROCESS_CLOCK else []


def pytest_sessionfinish(session: pytest.Session) -> None:
    """A worker of a split run hands its count of waits to the run."""
    to_the_run = getattr(session.config, "workeroutput", None)
    if to_the_run is not None:
        to_the_run["waits"] = WAITS.counted


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node: object) -> None:
    WAITS.add(tuple(getattr(node, "workeroutput", {}).get("waits", (0, 0))))


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter) -> None:
    waits, given_up = WAITS.counted
    if waits:
        terminalreporter.write_line(
            f"waits for a calm app: {waits}, of which {given_up} gave up at their longest time"
        )


@pytest.fixture
def set_home(monkeypatch: pytest.MonkeyPatch) -> Callable[[Path], None]:
    """Point home expansion at a supplied directory for this test."""

    def apply(home: Path) -> None:
        for name, value in home_environment(home).items():
            monkeypatch.setenv(name, value)

    return apply
