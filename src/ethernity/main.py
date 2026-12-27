#!/usr/bin/env python3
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

from __future__ import annotations

import argparse
import multiprocessing
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from ethernity import desktop
from ethernity.app import bootstrap
from ethernity.app.browser import run_browser
from ethernity.app.desk.app import DeskApp
from ethernity.app.terminal_colours import ask_terminal
from ethernity.config import migrate_existing_user_config
from ethernity.run.cli import cli as run_cli
from ethernity.tasks.first_setup import NO_SETUP_ENV, FirstSetup
from ethernity.tasks.update_check import NO_UPDATE_CHECK_ENV, UpdateCheck
from ethernity.version import get_ethernity_version

ROOT_HELP = """Usage: ethernity [run] [OPTIONS] COMMAND [ARGS]...

Launch the Ethernity terminal app when run without arguments.

Options:
  --web             Open the same app in your browser, on this computer only.
  --web --no-open   Print the browser link without opening it automatically.
  --version         Show the installed version.
  --help            Show this help.

Commands:
  run      Run scriptable Ethernity tasks.

Examples:
  ethernity
  ethernity --web
  ethernity run backup --input secrets.txt --output-dir backup-out --preview
  ethernity run restore --scan scans --output recovered --preview
  ethernity run add-files --scan backup-out --input new-file.txt \\
    --output-dir update-out --allow-stale-head --preview
  ethernity run rebuild --scan backup-out --output-dir rebuilt \\
    --allow-stale-head --preview
  ethernity run replace-recovery-docs --scan scans --passphrase '...' \\
    --allow-stale-head --output-dir replacement-docs --preview
  ethernity run print-kit --output recovery_kit_qr.pdf --preview
"""


def run_app() -> None:
    """Open the app in this terminal."""
    migrate_existing_user_config()
    looks = not os.environ.get(NO_UPDATE_CHECK_ENV)
    asks = not os.environ.get(NO_SETUP_ENV)
    try:
        app = DeskApp(
            updates=UpdateCheck() if looks else None,
            setup=FirstSetup() if asks else None,
            terminal=ask_terminal,
        )
    except KeyboardInterrupt:
        # A slow terminal can take seconds to tell its colours. Nothing has started by then.
        raise SystemExit(130) from None
    bootstrap.run_app(app)


def main(argv: Sequence[str] | None = None) -> int:
    multiprocessing.freeze_support()
    if getattr(sys, "frozen", False):
        executable = Path(sys.executable)
        if sys.platform == "win32":
            # Use the windowless bootloader so background work does not flash console windows.
            multiprocessing.set_executable(str(executable.with_name("ethernity-desktop.exe")))
        if executable.stem == "ethernity-desktop":
            return desktop.main()
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        run_app()
        return 0

    command = args[0]
    if command in {"-h", "--help"}:
        print(ROOT_HELP)
        return 0

    if command == "--version":
        version = get_ethernity_version() or "unknown"
        print(f"ethernity {version}")
        return 0

    if command == "--web":
        parser = argparse.ArgumentParser(prog="ethernity --web", allow_abbrev=False)
        parser.add_argument(
            "--no-open", action="store_true", help="Print the link without opening it"
        )
        options = parser.parse_args(args[1:])
        try:
            run_browser(open_browser=not options.no_open)
        except OSError as error:
            print(f"Could not start browser mode: {error}", file=sys.stderr)
            return 1
        return 0

    if command == "run":
        run_cli.main(args=list(args[1:]), prog_name="ethernity run", standalone_mode=True)
        return 0

    print(f"Error: unknown command '{command}'. Run `ethernity --help`.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
