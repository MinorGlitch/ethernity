"""Shared, opt-in fixtures for native filesystem tests."""

import os
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.support.environment import home_environment
from tests.support.process_clock import use_an_exact_process_clock

# For the real app in other processes. The first setup and the question about new versions would
# cover its Home.
os.environ["ETHERNITY_NO_UPDATE_CHECK"] = "1"
os.environ["ETHERNITY_NO_SETUP"] = "1"
# Before any test pauses: on Windows a pause would end while the app still works.
use_an_exact_process_clock()

pytest_plugins = ("tests.support.decryption", "tests.support.rendering")


@pytest.fixture
def set_home(monkeypatch: pytest.MonkeyPatch) -> Callable[[Path], None]:
    """Point home expansion at a supplied directory for this test."""

    def apply(home: Path) -> None:
        for name, value in home_environment(home).items():
            monkeypatch.setenv(name, value)

    return apply
