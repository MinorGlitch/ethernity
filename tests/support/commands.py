# Copyright (C) 2026 Alex Stoyanov
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License along with this program.
# If not, see <https://www.gnu.org/licenses/>.

"""Run commands and programs from a test: their environment, their time and their output.

``conftest.py`` imports this before it sets the folders of the run, on Windows too. So it imports
nothing of ``ethernity``, and nothing that is missing on one of the systems. ``run_command`` loads
the commands of the app when a test asks for the first one.
"""

from __future__ import annotations

import io
import os
import shlex
import sys
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
from click.testing import CliRunner, Result


def app_folders(home: Path) -> dict[str, str]:
    """The environment that keeps the settings, cache and state of the app in this home folder.

    Without it a folder that the environment of the developer names would win over the home folder,
    and Windows would not ask the environment for the home folder at all.
    """
    return {
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "XDG_STATE_HOME": str(home / ".local" / "state"),
        # What platformdirs asks for on Windows, for the cache, the state and the logs.
        "WIN_PD_OVERRIDE_LOCAL_APPDATA": str(home / "AppData" / "Local"),
    }


def home_environment(home: Path) -> dict[str, str]:
    """Build cross-platform home-directory environment overrides for a test.

    They hold for this process and for the programs that a test starts, and move the settings,
    cache, state and logs of the app into this home folder too.
    """
    environment = {"HOME": str(home), "USERPROFILE": str(home), **app_folders(home)}
    drive, tail = os.path.splitdrive(str(home))
    if drive:
        environment["HOMEDRIVE"] = drive
        environment["HOMEPATH"] = tail or "\\"
    return environment


@contextmanager
def temp_env(overrides: dict[str, str], *, clear: bool = False):
    with mock.patch.dict(os.environ, overrides, clear=clear):
        yield


def build_cli_env(*, overrides: dict[str, str] | None = None) -> dict[str, str]:
    env = os.environ.copy()
    if overrides:
        env.update(overrides)
    return env


def cli_subprocess_timeout_seconds() -> float:
    raw = os.environ.get("ETHERNITY_TEST_CLI_TIMEOUT_SECONDS")
    if raw is None:
        return 300.0
    try:
        timeout = float(raw)
    except ValueError:
        return 300.0
    return timeout if timeout > 0 else 300.0


@contextmanager
def suppress_output():
    stdout = io.StringIO()
    stderr = io.StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        yield


def run_command(
    args: Sequence[str | Path],
    *,
    input: str | None = None,
    env: Mapping[str, str | None] | None = None,
    expect: int = 0,
) -> Result:
    """Run ``ethernity run`` with ``args`` in this process, and give back what it printed.

    ``input`` is what it reads from stdin, and ``env`` changes the environment for it alone. When
    the command does not end with the exit code ``expect``, the test fails and shows the output.
    An error that Click lets through reaches the test as it is.
    """
    __tracebackhide__ = True
    # Not at the top: conftest.py sets the folders of the run after it imports this module.
    from ethernity.run.cli import cli

    words = [str(arg) for arg in args]
    result = CliRunner().invoke(cli, words, input=input, env=env)
    if result.exit_code != expect:
        raise AssertionError(_wrong_ending(words, result, expect)) from _defect(result)
    return result


def _wrong_ending(words: list[str], result: Result, expect: int) -> str:
    return (
        f"ethernity run {shlex.join(words)}\n"
        f"ended with exit code {result.exit_code}, not {expect}\n"
        f"exception: {result.exception!r}\n"
        f"output:\n{result.output}"
    )


def _defect(result: Result) -> BaseException | None:
    """The error whose traceback says more than the output. Click ends commands with SystemExit."""

    return None if isinstance(result.exception, SystemExit) else result.exception


def asked_of_the_task(
    monkeypatch: pytest.MonkeyPatch,
    module: str,
    args: Sequence[str | Path],
    *,
    input: str | None = None,
    expect: int = 0,
) -> tuple[Result, Any]:
    """Run a command up to its task, and give back the state that the task would have run with.

    ``module`` is the one of ``ethernity.run.commands`` that holds the command. The state is
    ``None`` when the command ended before it asked for the task.
    """
    __tracebackhide__ = True
    states: list[Any] = []
    monkeypatch.setattr(
        f"ethernity.run.commands.{module}._confirm_{module}",
        lambda state, **_options: states.append(state),
    )
    result = run_command(args, input=input, expect=expect)
    return result, (states[0] if states else None)


# For a test that closes a folder with its rights. Windows keeps such a folder open, and so does
# a user who may do everything.
needs_folder_rights = pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="needs folder rights"
)


@contextmanager
def locked_folder(parent: Path) -> Iterator[Path]:
    """Make a folder that can't be opened, with a folder inside it. It opens again at the end."""

    folder = parent / "private"
    (folder / "inside").mkdir(parents=True)
    folder.chmod(0)
    try:
        if os.access(folder, os.R_OK):
            pytest.skip("this user can read everything")
        yield folder
    finally:
        folder.chmod(0o700)


__all__ = [
    "app_folders",
    "asked_of_the_task",
    "build_cli_env",
    "cli_subprocess_timeout_seconds",
    "home_environment",
    "locked_folder",
    "needs_folder_rights",
    "run_command",
    "suppress_output",
    "temp_env",
]
