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

import runpy
import subprocess
import sys
from unittest.mock import patch

import pytest

from ethernity import main as root
from ethernity.app import bootstrap, terminal
from ethernity.app.desk.app import DeskApp
from ethernity.core.app_paths import user_config_file_path


def test_importing_the_package_entrypoint_does_not_run_it() -> None:
    with patch.object(root, "main") as main:
        runpy.run_module("ethernity.__main__", run_name="ethernity.__main__")
    main.assert_not_called()


def test_package_rejects_old_commands_without_asking_the_terminal(monkeypatch, capsys) -> None:
    monkeypatch.setattr(sys, "argv", ["ethernity", "backup"])
    with patch.object(terminal, "ask_terminal") as ask, pytest.raises(SystemExit) as ended:
        runpy.run_module("ethernity.__main__", run_name="__main__")
    assert ended.value.code == 2
    assert "unknown command 'backup'" in capsys.readouterr().err
    ask.assert_not_called()


def test_help_loads_only_the_requested_frontend() -> None:
    # Pytest has already imported both frontends during collection.
    script = """
import sys
from ethernity.main import main

assert main(["--help"]) == 0
assert "click" not in sys.modules
try:
    sys.exit(main(["run", "--help"]))
finally:
    assert "ethernity.run" in sys.modules
    assert "ethernity.app" not in sys.modules
    assert "textual" not in sys.modules
"""
    subprocess.run([sys.executable, "-c", script], check=True)


@pytest.mark.parametrize("interrupt", [False, True])
def test_terminal_colours_are_asked_before_startup(interrupt) -> None:
    config = user_config_file_path()
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text('[ui]\ntheme = "terminal"\n', encoding="utf-8")
    with (
        patch.object(
            terminal,
            "ask_terminal",
            return_value=None,
            side_effect=KeyboardInterrupt if interrupt else None,
        ) as ask,
        patch.object(bootstrap, "run_app") as run,
    ):
        if interrupt:
            with pytest.raises(SystemExit) as ended:
                root.main([])
            assert ended.value.code == 130
            run.assert_not_called()
        else:
            assert root.main([]) == 0
            run.assert_called_once()
            assert isinstance(run.call_args.args[0], DeskApp)
    ask.assert_called_once_with()
