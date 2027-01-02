"""Files restored on the screens of the desk are the ones that were backed up, byte for byte."""

from __future__ import annotations

import random
from contextlib import chdir, closing
from dataclasses import replace
from pathlib import Path

import pypdfium2 as pdfium
import pytest
from textual import constants

from ethernity.app.desk.defaults import load_saved_settings
from ethernity.app.desk.opening.backup_reader import read_backup
from ethernity.app.desk.opening.backup_snapshot import BackupSource
from ethernity.app.desk.opening.open_backup import OpenBackup
from ethernity.app.desk.opening.papers import Asked, PapersFacts
from ethernity.app.desk.opening.scanned_files import ScannedFiles
from ethernity.app.desk.screens.run import RunScreen
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.jobs.shared.recovery.service import RestoreResult
from tests.support.commands import backup_folder
from tests.support.desk import Host, contents, open_desk
from tests.support.opened_backup import OpenedBackup, open_backup

PASSPHRASE = "Violet7 orchard Lantern42"


async def restore(desk: OpenedBackup) -> None:
    await desk.wait_to_see("signed, unlocked", "Restore files  r", timeout=120)
    await desk.press("r")
    await desk.wait_to_see("Restore these files?", "Restore 2 files", "enter go", timeout=120)
    await desk.press("enter")
    await desk.wait_to_see("Your files are back", "enter go", timeout=120)
    assert not desk.sees("not verified")
    result = desk.desk.result
    assert isinstance(result, RestoreResult)
    assert result.trust_basis == "internally_consistent"
    assert len(result.output_paths) == 2


async def restore_with_sheets(backup: Path, names: tuple[str, str]) -> None:
    """Load the first sheet of three and then the last one, as they turn up."""

    with chdir(backup):
        host = Host()
        async with open_desk(host) as home:
            host.apply_defaults(load_saved_settings(DEFAULT_CONFIG_PATH))
            await home.press("r")
            await home.until(lambda: home.open_task == "restore", "Restore from Home")
            desk = OpenedBackup(home, host)
            await desk.open("qr_document.pdf")
            await desk.wait_to_see("signed, locked", "No shards yet", timeout=120)
            first, second = names
            await desk.press("a")
            await desk.pick("Load shards", first)
            await desk.wait_to_see("1 of 2 shards", "shard 2 or 3", timeout=120)
            await desk.press("a")
            await desk.pick("Load shards", second)
            await restore(desk)


async def test_a_backup_is_restored_on_the_desk_with_two_of_its_sheets(
    tmp_path: Path, desk_records: Path
) -> None:
    before = contents(desk_records)
    backup = backup_folder(desk_records, tmp_path / "backup")
    first, _, third = sorted(path.name for path in backup.glob("shard-*.pdf"))

    await restore_with_sheets(backup, (first, third))

    assert contents(backup / "restored-files") == before


async def restore_with_passphrase(folder: Path, said: list[str]) -> None:
    """``said`` gets what is on screen, and what the tasks and the run tell about themselves."""

    async with open_backup(folder, host=Host()) as desk:

        def note() -> None:
            screen = desk.host.screen
            said.extend((desk.desk.text, repr(desk.tasks), repr(desk.host.opened_backup)))
            said.extend(f"{worker!r} {worker.description}" for worker in desk.host.workers)
            if isinstance(screen, RunScreen):
                said.append(f"{screen.job!r} {screen.ending!r}")

        [name] = (path.name for path in folder.glob("backup-*"))
        await desk.open(name)
        await desk.wait_to_see("signed, locked", "Unlock it first", timeout=120)
        await desk.press("p")
        await desk.wait_to_see("Type the passphrase", "enter go on")
        await desk.type(PASSPHRASE)
        note()
        await desk.press("enter")
        await desk.wait_until_gone("Type the passphrase")
        note()
        await restore(desk)
        note()


async def test_a_backup_is_restored_on_the_desk_with_a_passphrase_that_nothing_tells(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, desk_records: Path
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "settings"))
    log = tmp_path / "textual.log"
    monkeypatch.setattr(constants, "LOG_FILE", str(log))
    before = contents(desk_records)
    backup_folder(
        desk_records, tmp_path / "backup", "--recovery-count", "0", "--passphrase", PASSPHRASE
    )
    said: list[str] = []

    await restore_with_passphrase(tmp_path / "backup", said)

    assert contents(tmp_path / "backup" / "restored-files") == before
    said.append(log.read_text(encoding="utf-8", errors="replace"))
    assert "RunScreen" in said[-1]
    assert not [words for words in said if PASSPHRASE in words]


def photograph(document: Path, folder: Path) -> tuple[Path, ...]:
    """A picture of each page, with a name that does not say which page it is."""

    folder.mkdir()
    pictures = []
    with pdfium.PdfDocument(document) as pages:
        for number, page in enumerate(pages, 1):
            picture = folder / f"photo-{number * 7 % 10}{number}.png"
            page.render(scale=3).to_pil().save(picture)
            pictures.append(picture)
    return tuple(pictures)


def look_at(photos: tuple[Path, ...], scans: ScannedFiles) -> PapersFacts:
    opened = OpenBackup()
    opened.load(BackupSource.from_paths(photos))
    reading = opened.reading()
    reading.session.scans = scans
    found = read_backup(replace(reading, tell=opened.note))
    assert opened.store(reading, found)
    return opened.papers("problem" if found.problem else "locked")


@pytest.mark.parametrize(("design", "paper"), [("forge", "A4"), ("archive", "A5")])
def test_the_page_that_is_missing_from_a_printed_backup_is_named(
    tmp_path: Path, desk_records: Path, design: str, paper: str
) -> None:
    # Bytes without order do not get smaller, so the backup has several pages.
    (desk_records / "photo.raw").write_bytes(random.Random(5).randbytes(20_000))
    backup = backup_folder(desk_records, tmp_path / "backup", "--design", design, "--paper", paper)
    photos = photograph(backup / "qr_document.pdf", tmp_path / "photos")
    assert len(photos) >= 4
    # Decode each photograph once. Each selection still opens a fresh backup.
    with closing(ScannedFiles()) as scans:
        assert look_at(photos, scans).pages == len(photos)
        for number in range(1, len(photos) + 1):
            papers = look_at(photos[: number - 1] + photos[number:], scans)
            assert papers.asked == Asked(f"Page {number} is missing", f"Add page {number}")
            assert papers.papers[number - 1].number == number
