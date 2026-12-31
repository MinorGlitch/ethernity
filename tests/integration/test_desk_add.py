"""Files added on the screens of the desk come out of the paper again, byte for byte."""

from __future__ import annotations

from pathlib import Path

import pytest
from pypdf import PdfReader

from ethernity.app.desk.screens.run import RunScreen
from ethernity.jobs.add_files.service import AddFilesExecutionResult
from tests.support.commands import run_command
from tests.support.desk import contents, on_the_desk
from tests.support.opened_backup import open_backup

pytestmark = pytest.mark.portability


def pages(folder: Path) -> int:
    return sum(len(PdfReader(path).pages) for path in folder.glob("*.pdf"))


@on_the_desk
async def add_files(folder: Path, backup: Path) -> None:
    """Open the pages with two sheets, add a file and a folder, and make the update."""

    async with open_backup(folder, task="add_files") as desk:
        await desk.open(backup.name)
        await desk.wait_to_see(
            "signed, unlocked", "Did you ever print", "Choose files  r", timeout=120
        )
        await desk.press("r")
        await desk.pick("Add to the backup", "insurance.txt", "photos")
        await desk.wait_to_see("insurance.txt", "photos/", "1 question left", timeout=120)
        await desk.press("n")
        await desk.wait_to_see("You said", "2 PDFs, ", " pages", "Review pages  r", timeout=120)
        await desk.press("r")
        await desk.wait_to_see("Create update 01?", "enter go", timeout=120)
        await desk.press("enter")
        await desk.wait_to_see("Update 01 is ready", "enter go", timeout=120)
        screen = desk.host.screen
        assert isinstance(screen, RunScreen)
        result = desk.desk.result
        assert isinstance(result, AddFilesExecutionResult)
        assert not result.partial
        [made] = folder.glob("backup-*-update-01")
        assert set(result.output_paths) == set(made.glob("*.pdf"))
        assert sum(document.pages or 0 for document in screen.job.plan.documents) == pages(made)
        await desk.press("escape")
        await desk.wait_to_see("or open a backup you have")
        # The run is over, so the next update starts with nothing.
        assert not desk.tasks.add_files.new_files


def test_files_added_on_the_desk_are_restored_from_the_paper(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "settings"))
    records = tmp_path / "records"
    records.mkdir()
    (records / "notes.txt").write_bytes(b"The key is under the third pot.\n")
    desk = tmp_path / "desk"
    run_command(
        ["backup", "--input-dir", records, "--base-dir", records, "--output-dir", desk, "--yes"]
    )
    [backup] = desk.glob("backup-*")
    before = contents(backup)
    (desk / "insurance.txt").write_bytes(b"Policy 7781\n" * 20)
    (desk / "photos").mkdir()
    (desk / "photos" / "house.jpg").write_bytes(bytes(range(256)) * 6)

    add_files(desk, backup)

    [update] = desk.glob("backup-*-update-01")
    sheets = [
        word
        for sheet in sorted(backup.glob("shard-*.pdf"))[:2]
        for word in ("--recovery-document", sheet)
    ]
    codes = (path for folder in (backup, update) for path in folder.glob("qr_document*.pdf"))
    scans = [word for path in codes for word in ("--scan", path)]
    restored = tmp_path / "restored"
    run_command(["restore", *scans, *sheets, "--output", restored, "--yes"])
    assert contents(restored) == {
        "notes.txt": (records / "notes.txt").read_bytes(),
        "insurance.txt": (desk / "insurance.txt").read_bytes(),
        "photos/house.jpg": (desk / "photos" / "house.jpg").read_bytes(),
    }
    assert contents(backup) == before
