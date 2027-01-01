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

import os
import shlex
import sys
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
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


def cli_subprocess_timeout_seconds() -> float:
    raw = os.environ.get("ETHERNITY_TEST_CLI_TIMEOUT_SECONDS")
    if raw is None:
        return 300.0
    try:
        timeout = float(raw)
    except ValueError:
        return 300.0
    return timeout if timeout > 0 else 300.0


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
    result = CliRunner(catch_exceptions=False).invoke(cli, words, input=input, env=env)
    assert result.exit_code == expect, (
        f"ethernity run {shlex.join(words)} ended with exit code {result.exit_code}, "
        f"not {expect}\n{result.output}"
    )
    return result


def backup_folder(records: Path, destination: Path, *options: str) -> Path:
    """Create a real backup of records for a desk workflow and return its printed folder."""
    run_command(
        [
            "backup",
            "--input-dir",
            records,
            "--base-dir",
            records,
            "--output-dir",
            destination,
            *options,
            "--yes",
        ]
    )
    [backup] = destination.glob("backup-*")
    return backup


def capture_request(
    command: str,
    *options: str | Path,
    config: Path | None = None,
    input: str | None = None,
    expect: int = 0,
) -> tuple[Result, Any]:
    """Stop at review and return the CLI result and request, or None for a refusal before review."""
    __tracebackhide__ = True
    module = "kit" if command == "print-kit" else command.replace("-", "_")
    args = [command, *options]
    if config is not None:
        args = ["--config", config, *args]
    with mock.patch(
        f"ethernity.run.commands.{module}._confirm_{module}", return_value=None
    ) as review:
        result = run_command(args, input=input, expect=expect)
    if not review.called:
        return result, None
    review.assert_called_once()
    return result, review.call_args.args[0]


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
    "capture_request",
    "cli_subprocess_timeout_seconds",
    "home_environment",
    "locked_folder",
    "needs_folder_rights",
    "run_command",
]
