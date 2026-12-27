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

import pytest
from click.testing import CliRunner

from ethernity.run.cli import cli
from ethernity.tasks import backup as backup_task
from ethernity.workflows.execution import BackupExecutionResult, execute_backup
from ethernity.workflows.shared.requests import BackupRequest

PASSPHRASE = "correct horse battery staple"


def test_backup_command_with_a_passphrase_makes_pdfs_that_it_opens(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    payload = b"backup integration payload\n"
    input_path = tmp_path / "secret.txt"
    input_path.write_bytes(payload)
    output_dir = tmp_path / "backup"
    restored_dir = tmp_path / "restored"
    results: list[BackupExecutionResult] = []

    def execute(request: BackupRequest) -> BackupExecutionResult:
        results.append(execute_backup(request))
        return results[-1]

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setattr(backup_task, "execute_backup", execute)
    runner = CliRunner()
    backup = runner.invoke(
        cli,
        [
            "backup",
            "--input",
            str(input_path),
            "--output-dir",
            str(output_dir),
            "--passphrase",
            PASSPHRASE,
            "--yes",
        ],
    )
    assert backup.exit_code == 0, backup.output

    [backup_dir] = output_dir.glob("backup-*")
    [result] = results
    assert result.qr_path == backup_dir / "qr_document.pdf"
    assert result.recovery_path == backup_dir / "recovery_document.pdf"
    assert result.qr_path.read_bytes().startswith(b"%PDF")
    assert result.recovery_path.read_bytes().startswith(b"%PDF")
    assert any(backup_dir.glob("shard-*-1-of-3.pdf"))

    restore = runner.invoke(
        cli,
        [
            "restore",
            "--scan",
            str(backup_dir),
            "--passphrase",
            PASSPHRASE,
            "--output",
            str(restored_dir),
            "--yes",
        ],
    )
    assert restore.exit_code == 0, restore.output
    assert (restored_dir / input_path.name).read_bytes() == payload
