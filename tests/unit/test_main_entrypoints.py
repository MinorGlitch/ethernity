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
import unittest
from pathlib import Path
from unittest import mock

from ethernity import main as root


class TestMainEntrypoints(unittest.TestCase):
    @mock.patch("ethernity.main.main")
    def test_package_main_dispatches_to_root_main(self, root_main: mock.MagicMock) -> None:
        root_main.return_value = 0
        with self.assertRaises(SystemExit) as ctx:
            runpy.run_module("ethernity.__main__", run_name="__main__")
        self.assertEqual(ctx.exception.code, 0)
        root_main.assert_called_once_with()

    @mock.patch("ethernity.main.main")
    def test_package_main_import_path_does_not_dispatch(self, root_main: mock.MagicMock) -> None:
        runpy.run_module("ethernity.__main__", run_name="ethernity.__main__")
        root_main.assert_not_called()

    def test_cli_module_entrypoint_is_removed(self) -> None:
        self.assertFalse(Path("src/ethernity/cli/__main__.py").exists())

    def test_the_app_can_ask_the_terminal_for_its_colours(self) -> None:
        stand_ins = ("DeskApp", "bootstrap", "migrate_existing_user_config")
        with mock.patch.multiple(root, **dict.fromkeys(stand_ins, mock.DEFAULT)) as made:
            self.assertEqual(root.main([]), 0)
        self.assertIs(made["DeskApp"].call_args.kwargs["terminal"], root.ask_terminal)

    def test_ctrl_c_while_the_terminal_is_asked_just_ends(self) -> None:
        with (
            mock.patch.multiple(
                root,
                migrate_existing_user_config=mock.DEFAULT,
                DeskApp=mock.Mock(side_effect=KeyboardInterrupt),
            ),
            mock.patch("ethernity.app.bootstrap.run_app") as run,
            self.assertRaises(SystemExit) as ended,
        ):
            root.main([])
        self.assertEqual(ended.exception.code, 130)
        run.assert_not_called()

    @mock.patch("ethernity.main.ask_terminal")
    def test_a_script_never_asks_the_terminal(self, ask_terminal: mock.MagicMock) -> None:
        with self.assertRaises(SystemExit) as ctx:
            root.main(["run", "--help"])
        self.assertEqual(ctx.exception.code, 0)
        ask_terminal.assert_not_called()


if __name__ == "__main__":
    unittest.main()
