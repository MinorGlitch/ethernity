"""Files restored on the screens of the desk are the ones that were backed up, byte for byte."""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner
from textual import constants

from ethernity.app.desk.run_screen import RunScreen
from ethernity.run.cli import cli
from tests.support.desk_backup import on_the_desk
from tests.support.desk_open import OpenBackupDesk, open_backup

pytestmark = pytest.mark.portability

PASSPHRASE = "Violet7 orchard Lantern42"


def contents(folder: Path) -> dict[str, bytes]:
    files = (path for path in folder.rglob("*") if path.is_file())
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in files}


def back_up(tmp_path: Path, *options: str) -> dict[str, bytes]:
    """Back up a folder with ``ethernity run backup``, into the folder "backup"."""

    records = tmp_path / "records"
    (records / "legal").mkdir(parents=True)
    (records / "legal" / "will.pdf").write_bytes(bytes(range(256)) * 4)
    (records / "notes.txt").write_bytes(b"The key is under the third pot.\n")
    command = ["backup", "--input-dir", str(records), "--base-dir", str(records)]
    command += ["--output-dir", str(tmp_path / "backup"), *options, "--yes"]
    result = CliRunner().invoke(cli, command)
    assert result.exit_code == 0, result.output
    return contents(records)


async def wait_long_to_see(desk: OpenBackupDesk, *words: str) -> None:
    """The pages are read, unlocked and written for real."""

    await desk.desk.until(lambda: desk.sees(*words), " and ".join(words), timeout=120)


async def restore(desk: OpenBackupDesk) -> None:
    await wait_long_to_see(desk, "signed, unlocked", "Restore files  r")
    await desk.press("r")
    await wait_long_to_see(desk, "Restore these files?", "Restore 2 files", "enter go")
    await desk.press("enter")
    await wait_long_to_see(desk, "Your files are back", "enter go")
    assert not desk.sees("not verified")


@on_the_desk
async def restore_with_sheets(backup: Path, names: tuple[str, str]) -> None:
    async with open_backup(backup) as desk:
        await desk.open("qr_document.pdf")
        await wait_long_to_see(desk, "signed, locked")
        await desk.press("a")
        await desk.pick("Load recovery sheets", *names)
        await restore(desk)


def test_a_backup_is_restored_on_the_desk_with_two_of_its_sheets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "settings"))
    before = back_up(tmp_path)
    [backup] = (tmp_path / "backup").glob("backup-*")
    first, _, third = sorted(path.name for path in backup.glob("shard-*.pdf"))

    restore_with_sheets(backup, (first, third))

    assert contents(backup / "restored-files") == before


@on_the_desk
async def restore_with_passphrase(folder: Path, said: list[str]) -> None:
    """``said`` gets what is on screen, and what the tasks and the run tell about themselves."""

    async with open_backup(folder) as desk:

        def note() -> None:
            screen = desk.host.screen
            said.extend((desk.desk.text, repr(desk.tasks), repr(desk.host.opened_backup)))
            said.extend(f"{worker!r} {worker.description}" for worker in desk.host.workers)
            if isinstance(screen, RunScreen):
                said.append(f"{screen.job!r} {screen.ending!r}")

        [name] = (path.name for path in folder.glob("backup-*"))
        await desk.open(name)
        await wait_long_to_see(desk, "signed, locked", "Unlock it first")
        await desk.press("p")
        await desk.wait_to_see("Type the passphrase", "enter go on")
        await desk.press(*("space" if letter == " " else letter for letter in PASSPHRASE))
        note()
        await desk.press("enter")
        await desk.wait_until_gone("Type the passphrase")
        note()
        await restore(desk)
        note()


def test_a_backup_is_restored_on_the_desk_with_a_passphrase_that_nothing_tells(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "settings"))
    log = tmp_path / "textual.log"
    monkeypatch.setattr(constants, "LOG_FILE", str(log))
    before = back_up(tmp_path, "--recovery-count", "0", "--passphrase", PASSPHRASE)
    said: list[str] = []

    restore_with_passphrase(tmp_path / "backup", said)

    assert contents(tmp_path / "backup" / "restored-files") == before
    said.append(log.read_text(encoding="utf-8", errors="replace"))
    assert "RunScreen" in said[-1]
    assert not [words for words in said if PASSPHRASE in words]
