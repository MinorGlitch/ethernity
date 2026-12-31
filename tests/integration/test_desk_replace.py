"""New sheets made on the screens of the desk open the old backup, byte for byte."""

from __future__ import annotations

from pathlib import Path

import pytest

from ethernity.jobs.replace.service import ReplacementResult
from tests.support.commands import run_command
from tests.support.desk import contents, on_the_desk
from tests.support.opened_backup import open_backup

pytestmark = pytest.mark.portability


@on_the_desk
async def make_new_sheets(backup: Path, old: tuple[str, str]) -> None:
    """Open the pages with two old sheets, and make five new ones of which three are needed."""

    async with open_backup(backup, task="replace_recovery_docs") as desk:
        await desk.open("qr_document.pdf")
        await desk.wait_to_see("signed, locked")
        await desk.press("a")
        await desk.pick("Load shards", *old)
        await desk.wait_to_see("signed, unlocked", "3 PDFs, 3 pages", "Review pages  r")
        await desk.press("down", "right", "right", "down", "right")
        await desk.wait_to_see("any 3 of 5", "5 PDFs, 5 pages", "Review pages  r")
        await desk.press("r")
        await desk.wait_to_see("Create 5 new shards?", "enter go")
        assert not list(backup.glob("replacement*"))
        await desk.press("enter")
        await desk.wait_to_see("Your new shards are ready", "enter go")
        result = desk.desk.result
        assert isinstance(result, ReplacementResult)
        assert len(result.output_paths) == 5
        assert all(
            document.kind == "sheet" and document.pages == 1 for document in result.documents
        )


def test_new_sheets_made_on_the_desk_open_the_backup_without_any_old_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "settings"))
    records = tmp_path / "records"
    (records / "legal").mkdir(parents=True)
    (records / "legal" / "will.pdf").write_bytes(bytes(range(256)) * 4)
    (records / "notes.txt").write_bytes(b"The key is under the third pot.\n")
    run_command(
        [
            "backup",
            "--input-dir",
            records,
            "--base-dir",
            records,
            "--output-dir",
            tmp_path / "paper",
            "--yes",
        ]
    )
    [backup] = (tmp_path / "paper").glob("backup-*")
    before = contents(backup)
    first, _, third = sorted(path.name for path in backup.glob("shard-*.pdf"))

    make_new_sheets(backup, (first, third))

    new = sorted((backup / "replacement-recovery-docs").glob("shard-*.pdf"))
    assert len(new) == 5
    sheets = [word for sheet in new[2:] for word in ("--recovery-document", sheet)]
    restored = tmp_path / "restored"
    run_command(
        ["restore", "--scan", backup / "qr_document.pdf", *sheets, "--output", restored, "--yes"]
    )
    assert contents(restored) == contents(records)
    # Nothing of the old backup was touched.
    after = contents(backup)
    assert {name: after[name] for name in before} == before
