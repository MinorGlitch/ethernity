"""New sheets made on the screens of the desk open the old backup, byte for byte."""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from ethernity.run.cli import cli
from tests.support.desk_backup import on_the_desk
from tests.support.desk_open import OpenBackupDesk, open_backup

pytestmark = pytest.mark.portability


def contents(folder: Path) -> dict[str, bytes]:
    files = (path for path in folder.rglob("*") if path.is_file())
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in files}


def run(*arguments: str | Path) -> None:
    result = CliRunner().invoke(cli, [*map(str, arguments), "--yes"])
    assert result.exit_code == 0, result.output


async def wait_long_to_see(desk: OpenBackupDesk, *words: str) -> None:
    """The pages are read and the sheets are made for real."""

    await desk.desk.until(lambda: desk.sees(*words), " and ".join(words), timeout=60)


@on_the_desk
async def make_new_sheets(backup: Path, old: tuple[str, str]) -> None:
    """Open the pages with two old sheets, and make five new ones of which three are needed."""

    async with open_backup(backup, task="replace_recovery_docs") as desk:
        await desk.open("qr_document.pdf")
        await wait_long_to_see(desk, "signed, locked")
        await desk.press("a")
        await desk.pick("Load recovery sheets", *old)
        await wait_long_to_see(desk, "signed, unlocked", "3 PDFs, 3 pages", "Review pages  r")
        await desk.press("down", "right", "right", "down", "right")
        await wait_long_to_see(desk, "any 3 of 5", "5 PDFs, 5 pages", "Review pages  r")
        await desk.press("r")
        await wait_long_to_see(desk, "Create 5 new sheets?", "enter go")
        assert not list(backup.glob("replacement*"))
        await desk.press("enter")
        await wait_long_to_see(desk, "Your new sheets are ready", "enter go")


def test_new_sheets_made_on_the_desk_open_the_backup_without_any_old_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "settings"))
    records = tmp_path / "records"
    (records / "legal").mkdir(parents=True)
    (records / "legal" / "will.pdf").write_bytes(bytes(range(256)) * 4)
    (records / "notes.txt").write_bytes(b"The key is under the third pot.\n")
    run("backup", "--input-dir", records, "--base-dir", records, "--output-dir", tmp_path / "paper")
    [backup] = (tmp_path / "paper").glob("backup-*")
    before = contents(backup)
    first, _, third = sorted(path.name for path in backup.glob("shard-*.pdf"))

    make_new_sheets(backup, (first, third))

    new = sorted((backup / "replacement-recovery-docs").glob("shard-*.pdf"))
    assert len(new) == 5
    sheets = [word for sheet in new[2:] for word in ("--recovery-document", sheet)]
    restored = tmp_path / "restored"
    run("restore", "--scan", backup / "qr_document.pdf", *sheets, "--output", restored)
    assert contents(restored) == contents(records)
    # Nothing of the old backup was touched.
    after = contents(backup)
    assert {name: after[name] for name in before} == before
