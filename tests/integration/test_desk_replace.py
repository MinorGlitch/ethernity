"""New sheets made on the screens of the desk open the old backup, byte for byte."""

from __future__ import annotations

from pathlib import Path

import pytest

from ethernity.jobs.replace.service import ReplacementResult
from tests.support.commands import backup_folder, run_command
from tests.support.desk import Host, contents
from tests.support.opened_backup import open_backup

pytestmark = pytest.mark.portability


async def make_new_sheets(backup: Path, old: tuple[str, str]) -> None:
    """Open the pages with two old sheets, and make five new ones of which three are needed."""

    async with open_backup(backup, task="replace_recovery_docs", host=Host()) as desk:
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


async def test_new_sheets_made_on_the_desk_open_the_backup_without_any_old_one(
    tmp_path: Path, desk_records: Path
) -> None:
    backup = backup_folder(desk_records, tmp_path / "paper")
    before = contents(backup)
    first, _, third = sorted(path.name for path in backup.glob("shard-*.pdf"))

    await make_new_sheets(backup, (first, third))

    new = sorted((backup / "replacement-recovery-docs").glob("shard-*.pdf"))
    assert len(new) == 5
    restored = tmp_path / "restored"
    restore = ["restore", "--scan", backup / "qr_document.pdf", "--output", restored, "--yes"]
    two = [word for sheet in new[2:4] for word in ("--recovery-document", sheet)]
    refused = run_command([*restore, *two], expect=1)
    assert "need at least 3 shard(s) to recover passphrase" in refused.stderr
    assert not restored.exists()

    run_command([*restore, *two, "--recovery-document", new[4]])
    assert contents(restored) == contents(desk_records)
    # Nothing of the old backup was touched.
    after = contents(backup)
    assert {name: after[name] for name in before} == before
