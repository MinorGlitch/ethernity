"""A real backup and a real restore print exactly what they printed before the new frontend.

``run_output_real.txt`` holds the recorded output, one command after the other. As with
``tests/unit/test_run_output_is_unchanged.py``, do not refresh it to make this test pass.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from click.testing import CliRunner
from rich.console import Console

from ethernity.run import output
from ethernity.run.cli import cli

RECORDED_OUTPUT = Path(__file__).with_name("run_output_real.txt")
TERMINAL_WIDTH = 120
CONTENT = b"a tiny secret\n"

# Every backup and update has a new fingerprint. The fixed words are as long as what they replace,
# because the tables are as wide as their longest value.
BACKUP_ID = "id".ljust(16, ".")
FINGERPRINT = "backup-fingerprint".ljust(64, ".")
UPDATE_FINGERPRINT = "update-fingerprint".ljust(64, ".")


class RunSession:
    """Runs commands one after the other and keeps what they print."""

    def __init__(self) -> None:
        self.printed = ""

    def run(self, command: str) -> None:
        result = CliRunner().invoke(cli, command.split(), prog_name="ethernity run")
        self.printed += (
            f"$ ethernity run {command}\n{result.stdout}"
            f"--- errors\n{result.stderr}--- exit {result.exit_code}\n"
        )

    def printed_with_fixed_words(self, backup_id: str) -> str:
        text = re.sub(rf"\b{backup_id}[0-9a-f]{{48}}\b", FINGERPRINT, self.printed)
        text = re.sub(r"\b[0-9a-f]{64}\b", UPDATE_FINGERPRINT, text)
        return text.replace(backup_id, BACKUP_ID).replace("\\", "/")


@pytest.fixture
def working_folder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Run in a new folder, with built-in settings and a plain terminal of a fixed width."""

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "settings"))
    folder = tmp_path / "work"
    folder.mkdir()
    monkeypatch.chdir(folder)
    terminal = Console(width=TERMINAL_WIDTH, force_terminal=False, legacy_windows=False)
    monkeypatch.setattr(output, "console", terminal)
    return folder


def test_backup_update_preview_and_restore_print_what_was_recorded(working_folder: Path) -> None:
    (working_folder / "secret.txt").write_bytes(CONTENT)
    (working_folder / "added.txt").write_bytes(b"a later secret\n")
    session = RunSession()

    session.run("backup --input secret.txt --passphrase tiny-test-passphrase --yes")
    assert session.printed.endswith("--- exit 0\n"), session.printed
    [backup] = working_folder.glob("backup-*")
    opened = f"--scan {backup.name} --passphrase tiny-test-passphrase"
    # The preview of an update opens the backup, so only here can it show an update that is ready.
    session.run(
        f"add-files {opened} --input added.txt --output-dir update --allow-stale-head --preview"
    )
    session.run(f"restore {opened} --output restored --yes")

    printed = session.printed_with_fixed_words(backup.name.removeprefix("backup-"))
    assert printed == RECORDED_OUTPUT.read_text(encoding="utf-8")
    assert (working_folder / "restored" / "secret.txt").read_bytes() == CONTENT
