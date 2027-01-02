"""The folders that every test keeps to, and shared fixtures for native filesystem tests."""

import itertools
import os
from collections.abc import Callable, Iterator
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from ethernity.core import app_paths
from tests.support.commands import app_folders, home_environment

# For the real app in other processes. The first setup and the question about new versions would
# cover its Home.
os.environ["ETHERNITY_NO_UPDATE_CHECK"] = "1"
os.environ["ETHERNITY_NO_SETUP"] = "1"
# No test reads or writes the settings, cache, state or logs of the developer. Set before anything
# asks for them, so that shared fixtures and the programs that tests start keep to it too.
_RUN = TemporaryDirectory(prefix="ethernity-tests-", ignore_cleanup_errors=True)
_RUN_FOLDER = Path(_RUN.name)
_TEST_NUMBERS = itertools.count(1)
os.environ.update(app_folders(_RUN_FOLDER))
# On macOS no variable names the folder of the logs.
app_paths.user_log_dir = lambda *_args, **_options: str(_RUN_FOLDER / "logs")

pytest_plugins = ("tests.support.backups", "tests.support.documents")


def pytest_unconfigure() -> None:
    _RUN.cleanup()


@pytest.fixture(scope="session")
def run_folder() -> Path:
    """The folder that stands in for the home folder of the app in this worker."""

    return _RUN_FOLDER


@pytest.fixture(autouse=True)
def _own_settings_folder(run_folder: Path) -> Iterator[None]:
    """Give the test a settings folder of its own, which is not there yet.

    Every test needs it: opening the app or running a command can write a settings file, which the
    next test would read.
    It is outside ``tmp_path``, where such a file would be among the files of the test.
    """
    folder = run_folder / "settings-of-tests" / str(next(_TEST_NUMBERS))
    # Not the monkeypatch of the test, whose place in the order of the fixtures would change.
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv(app_paths.XDG_CONFIG_ENV, str(folder))
        yield


@pytest.fixture
def set_home(monkeypatch: pytest.MonkeyPatch) -> Callable[[Path], None]:
    """Point home expansion at a supplied directory for this test."""

    def apply(home: Path) -> None:
        for name, value in home_environment(home).items():
            monkeypatch.setenv(name, value)

    return apply
