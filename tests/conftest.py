"""Shared, opt-in fixtures for native filesystem tests."""

import os
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.support.calm import pause_until_calm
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


@pytest.fixture
def set_home(monkeypatch: pytest.MonkeyPatch) -> Callable[[Path], None]:
    """Point home expansion at a supplied directory for this test."""

    def apply(home: Path) -> None:
        for name, value in home_environment(home).items():
            monkeypatch.setenv(name, value)

    return apply
