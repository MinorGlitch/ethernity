"""Commands that write files print exactly what they printed before the new frontend.

``run_output_real.txt`` holds the recorded output of a backup, the preview of an update and a
restore, one command after the other. ``run_output_rebuild_and_kit.txt`` holds the runs of
``rebuild`` and ``print-kit``, each in a folder of its own. As with
``tests/unit/test_run_output_is_unchanged.py``, do not refresh them to make these tests pass.
"""

from __future__ import annotations

import re
import shutil
from importlib.resources import files
from pathlib import Path
from typing import NamedTuple

import pytest
from click.testing import CliRunner
from rich.console import Console

from ethernity.run import output
from ethernity.run.cli import cli
from tests.support.backups import PASSPHRASE, small_backup, write_codes, write_scans

RECORDED_OUTPUT = Path(__file__).with_name("run_output_real.txt")
RECORDED_REBUILDS_AND_KITS = Path(__file__).with_name("run_output_rebuild_and_kit.txt")
TERMINAL_WIDTH = 120
CONTENT = b"a tiny secret\n"

# Every backup, rebuilt backup and update has a new fingerprint. The fixed words are as long as what
# they replace, because the tables are as wide as their longest value.
BACKUP_ID = "id".ljust(16, ".")
FINGERPRINT = "backup-fingerprint".ljust(64, ".")
UPDATE_FINGERPRINT = "update-fingerprint".ljust(64, ".")
REBUILT_ID = "new-id".ljust(16, ".")
REBUILT_FINGERPRINT = "new-fingerprint".ljust(64, ".")

_OLD = "--backup-folder old --passphrase tiny-test-passphrase --output-dir rebuilt"
_SCAN = "--scan old/qr_document.pdf --passphrase tiny-test-passphrase --output-dir rebuilt"
# These pages have no signature, so only the file of the option can give it.
_UNSIGNED = "--scan pages --passphrase-file passphrase.txt --output-dir rebuilt --allow-stale-head"
_SIGNATURE_TEXT = "--auth-text signature-text.txt"
_SIGNATURE_CODES = "--auth-payloads-file signature-codes.txt"
# The fixed words in a command stand for the fingerprint of the old backup, and for that of an
# update which is not among its documents.
REBUILDS = [
    f"rebuild {_OLD} --allow-stale-head --yes",
    f"--quiet rebuild {_OLD} --allow-stale-head --yes",
    f"rebuild {_OLD} --allow-stale-head --qr-chunk-size 384 --yes",
    f"rebuild {_SCAN} --allow-stale-head --yes",
    f"rebuild {_OLD} --expected-head {FINGERPRINT} --yes",
    f"rebuild {_UNSIGNED} {_SIGNATURE_TEXT} --yes",
    f"rebuild {_UNSIGNED} {_SIGNATURE_CODES} --yes",
]
REFUSED_REBUILDS = [
    f"rebuild {_OLD} --expected-head {UPDATE_FINGERPRINT} --yes",
    f"rebuild {_OLD} --scan old/qr_document.pdf --allow-stale-head --yes",
    f"rebuild {_UNSIGNED} {_SIGNATURE_TEXT} {_SIGNATURE_CODES} --yes",
    f"rebuild {_OLD} --yes",
]
KITS = [
    "print-kit --output kit.pdf --yes",
    "print-kit --output kit.pdf --variant scanner --yes",
    "--quiet print-kit --output kit.pdf --yes",
    "print-kit --output kit.pdf --save-html --qr-chunk-size 1024 --yes",
]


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

    def printed_with_fixed_words(self, backup_id: str, rebuilt_id: str | None = None) -> str:
        text = _name_backup(self.printed, backup_id, BACKUP_ID, FINGERPRINT)
        if rebuilt_id is not None:
            text = _name_backup(text, rebuilt_id, REBUILT_ID, REBUILT_FINGERPRINT)
        text = re.sub(r"\b[0-9a-f]{64}\b", UPDATE_FINGERPRINT, text)
        return text.replace("\\", "/")


def _name_backup(text: str, backup_id: str, id_words: str, fingerprint_words: str) -> str:
    """Put fixed words for one backup. Its fingerprint begins with its id."""

    text = re.sub(rf"\b{backup_id}[0-9a-f]{{48}}\b", fingerprint_words, text)
    return text.replace(backup_id, id_words)


def _work_in(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run in this folder, with a plain terminal of a fixed width."""

    monkeypatch.chdir(folder)
    terminal = Console(width=TERMINAL_WIDTH, force_terminal=False, legacy_windows=False)
    monkeypatch.setattr(output, "console", terminal)


@pytest.fixture
def working_folder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Run in a new folder, with built-in settings and a plain terminal of a fixed width."""

    folder = tmp_path / "work"
    folder.mkdir()
    _work_in(folder, monkeypatch)
    return folder


class ToRebuild(NamedTuple):
    """A folder with what the rebuilds read, and the fingerprint of the backup in ``old``."""

    folder: Path
    fingerprint: str


@pytest.fixture(scope="module")
def to_rebuild(tmp_path_factory: pytest.TempPathFactory) -> ToRebuild:
    """Make a real backup with shards, and the pages of a small one apart from their signature."""

    folder = tmp_path_factory.mktemp("to-rebuild")
    (folder / "secret.txt").write_bytes(CONTENT)
    session = RunSession()
    with pytest.MonkeyPatch.context() as patch:
        _work_in(folder, patch)
        session.run("backup --input secret.txt --passphrase tiny-test-passphrase --yes")
    assert session.printed.endswith("--- exit 0\n"), session.printed
    [backup] = folder.glob("backup-*")
    [fingerprint] = re.findall(r"\b[0-9a-f]{64}\b", session.printed)
    assert backup.name == f"backup-{fingerprint[:16]}"
    # Under one name for every run, so that a command is the key of its record.
    backup.rename(folder / "old")

    unsigned = small_backup().original
    write_scans(folder / "pages", page=unsigned.pages)
    write_codes(folder / "signature-codes.txt", [unsigned.signature])
    signature_text = unsigned.text[unsigned.text.index("=== AUTH FRAME") :]
    (folder / "signature-text.txt").write_text(signature_text, encoding="utf-8")
    (folder / "passphrase.txt").write_text(PASSPHRASE, encoding="utf-8")
    return ToRebuild(folder, fingerprint)


def _recorded_rebuilds_and_kits() -> dict[str, str]:
    """Return the record of each run by its command, which is also its first line."""

    text = RECORDED_REBUILDS_AND_KITS.read_text(encoding="utf-8")
    entries = re.split(r"^(?=\$ ethernity run )", text, flags=re.MULTILINE)[1:]
    return {entry.split("\n", 1)[0].removeprefix("$ ethernity run "): entry for entry in entries}


def _run_rebuild(command: str, source: ToRebuild, folder: Path) -> tuple[str, list[Path]]:
    """Return what a rebuild prints, with fixed words, and the backups that it made."""

    shutil.copytree(source.folder, folder, dirs_exist_ok=True)
    session = RunSession()
    session.run(
        command.replace(UPDATE_FINGERPRINT, "0" * 64).replace(FINGERPRINT, source.fingerprint)
    )
    made = list((folder / "rebuilt").glob("*"))
    rebuilt_id = made[0].name.removeprefix("backup-") if made else None
    return session.printed_with_fixed_words(source.fingerprint[:16], rebuilt_id), made


def _run_kit(command: str) -> str:
    """Return what a kit prints, without the numbers that change with every build of the kit."""

    session = RunSession()
    session.run(command)
    kit = "recovery_kit.scanner" if "scanner" in command else "recovery_kit"
    built = files("ethernity.resources").joinpath("kit", f"{kit}.bundle.html").read_bytes()
    numbers = rf"\b\d+ QR codes from {len(built)} bytes"
    return re.sub(numbers, "N QR codes from SIZE bytes", session.printed)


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


@pytest.mark.parametrize("command", REBUILDS)
def test_a_rebuild_prints_what_was_recorded(
    command: str, to_rebuild: ToRebuild, working_folder: Path
) -> None:
    printed, made = _run_rebuild(command, to_rebuild, working_folder)

    assert printed == _recorded_rebuilds_and_kits()[command]
    assert len(made) == 1


@pytest.mark.parametrize("command", REFUSED_REBUILDS)
def test_a_refused_rebuild_prints_what_was_recorded_and_makes_nothing(
    command: str, to_rebuild: ToRebuild, working_folder: Path
) -> None:
    printed, made = _run_rebuild(command, to_rebuild, working_folder)

    assert printed == _recorded_rebuilds_and_kits()[command]
    assert made == []


@pytest.mark.parametrize("command", KITS)
def test_a_kit_prints_what_was_recorded(command: str, working_folder: Path) -> None:
    assert _run_kit(command) == _recorded_rebuilds_and_kits()[command]
    assert (working_folder / "kit.pdf").is_file()


def test_every_recorded_rebuild_and_kit_is_run() -> None:
    assert list(_recorded_rebuilds_and_kits()) == [*REBUILDS, *REFUSED_REBUILDS, *KITS]
