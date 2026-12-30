"""A backup rebuilt on the screens of the desk holds the newest files, and new sheets open it."""

from __future__ import annotations

from pathlib import Path

import pytest
from pypdf import PdfReader

from ethernity.jobs.shared.backup_facts import BackupResult
from tests.support.commands import run_command
from tests.support.desk import on_the_desk
from tests.support.opened_backup import OpenedBackup, open_backup

pytestmark = pytest.mark.portability

SIZE = "384"


def contents(folder: Path) -> dict[str, bytes]:
    files = (path for path in folder.rglob("*") if path.is_file())
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in files}


def back_up_twice(tmp_path: Path, old: Path) -> dict[str, bytes]:
    """Make a backup with sheets and one update of it, both in ``old``, with ``ethernity run``."""

    records = tmp_path / "records"
    (records / "legal").mkdir(parents=True)
    (records / "legal" / "will.pdf").write_bytes(bytes(range(256)) * 4)
    (records / "notes.txt").write_bytes(b"The key is under the third pot.\n")
    where = ("--input-dir", records, "--base-dir", records)
    run_command(["backup", *where, "--output-dir", old, "--qr-chunk-size", SIZE, "--yes"])
    [original] = old.glob("backup-*")
    (records / "notes.txt").write_bytes(b"The key is under the fourth pot.\n")
    (records / "legal" / "deed.pdf").write_bytes(b"deed" * 100)
    pages = [part for sheet in _sheets(original)[:2] for part in ("--recovery-document", sheet)]
    pages += ["--scan", original / "qr_document.pdf", "--allow-stale-head"]
    run_command(
        [
            "add-files",
            *pages,
            *where,
            "--output-dir",
            old / "update-01",
            "--qr-chunk-size",
            SIZE,
            "--yes",
        ]
    )
    return contents(records)


def _sheets(backup: Path) -> list[Path]:
    return sorted(backup.glob("shard-*.pdf"))


async def wait_long_to_see(desk: OpenedBackup, *words: str) -> None:
    """The pages are read, laid out and drawn for real."""

    await desk.desk.until(lambda: desk.sees(*words), " and ".join(words), timeout=120)


@on_the_desk
async def rebuild(folder: Path) -> None:
    async with open_backup(folder, task="rebuild") as desk:
        await desk.open("old")
        # The sheets lie among the pages, so nobody has to type or load anything.
        await wait_long_to_see(desk, "signed, unlocked", "deed.pdf", "1 question left")
        await desk.press("n")
        await wait_long_to_see(desk, "pages and new shards", "Review pages  r")
        await desk.press("r")
        await wait_long_to_see(desk, "Create this new backup?", "enter go")
        assert desk.sees("with everything up to update 01", "The passphrase stays the same")
        await desk.press("enter")
        await wait_long_to_see(desk, "Your new backup is ready", "enter go")
        assert desk.sees("Keep the old shards safe or destroy them")
        ending = desk.host.screen.ending
        assert ending is not None and ending.kind == "done"
        [made] = folder.glob("backup-*")
        pdfs = list(made.glob("*.pdf"))
        assert isinstance(ending.result, BackupResult)
        assert set(ending.result.output_paths) == set(pdfs)
        pages = sum(len(PdfReader(pdf).pages) for pdf in pdfs)
        assert desk.sees(f"{len(pdfs)} PDFs, {pages} pages, all checked")


def test_a_backup_with_an_update_is_rebuilt_on_the_desk_and_restores_the_same_files(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "settings"))
    work = tmp_path / "work"
    work.mkdir()
    newest = back_up_twice(tmp_path, work / "old")
    old = contents(work / "old")

    rebuild(work)

    [made] = work.glob("backup-*")
    sheets = _sheets(made)
    assert len(sheets) == 3
    assert contents(work / "old") == old
    unlock = [part for sheet in sheets[:2] for part in ("--recovery-document", sheet)]
    back = tmp_path / "back"
    run_command(["restore", "--scan", made / "qr_document.pdf", *unlock, "--output", back, "--yes"])
    assert contents(back) == newest
