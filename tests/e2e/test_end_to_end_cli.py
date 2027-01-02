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

from pathlib import Path

from tests.e2e._cli import invoke, run_task


def test_root_help_points_to_terminal_app_and_run_commands(tmp_path: Path) -> None:
    result = invoke(tmp_path, "--help")

    assert result.returncode == 0, result.stderr
    assert "Launch the Ethernity terminal app" in result.stdout
    assert "ethernity run backup" in result.stdout
    assert "ethernity --web" in result.stdout
    assert not (tmp_path / "xdg").exists()


def test_run_backup_and_restore_round_trip_via_module_entrypoint(tmp_path: Path) -> None:
    input_path = tmp_path / "payload.txt"
    backup_dir = tmp_path / "backup"
    restored_dir = tmp_path / "restored"
    input_path.write_text("subprocess round trip\n", encoding="utf-8")

    run_task(
        tmp_path,
        "backup",
        "--input",
        str(input_path),
        "--output-dir",
        str(backup_dir),
        "--passphrase",
        "correct horse battery staple",
    )
    [backup_dir] = backup_dir.glob("backup-*")
    run_task(
        tmp_path,
        "restore",
        "--scan",
        str(backup_dir),
        "--passphrase",
        "correct horse battery staple",
        "--output",
        str(restored_dir),
    )

    assert (backup_dir / "qr_document.pdf").read_bytes().startswith(b"%PDF")
    assert (backup_dir / "recovery_document.pdf").read_bytes().startswith(b"%PDF")
    assert sorted(path.name for path in restored_dir.iterdir()) == [input_path.name]
    assert (restored_dir / input_path.name).read_bytes() == input_path.read_bytes()
