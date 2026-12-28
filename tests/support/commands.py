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
nothing of ``ethernity``, and nothing that is missing on one of the systems.
"""

from __future__ import annotations

import io
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import pytest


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
    "build_cli_env",
    "cli_subprocess_timeout_seconds",
    "home_environment",
    "locked_folder",
    "needs_folder_rights",
    "suppress_output",
    "temp_env",
]
