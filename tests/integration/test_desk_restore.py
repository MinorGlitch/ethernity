"""Files restored on the screens of the desk are the ones that were backed up, byte for byte."""

from __future__ import annotations

import random
from dataclasses import replace
from pathlib import Path

import pypdfium2 as pdfium
import pytest
from click.testing import CliRunner
from textual import constants

from ethernity.app.desk.opening.backup_reader import read_backup
from ethernity.app.desk.opening.backup_snapshot import BackupSource
from ethernity.app.desk.opening.open_backup import OpenBackup
from ethernity.app.desk.opening.papers import Asked, PapersFacts
from ethernity.app.desk.screens.run import RunScreen
from ethernity.jobs.shared.recovery.service import RestoreResult
from ethernity.run.cli import cli
from tests.support.desk import on_the_desk
from tests.support.opened_backup import OpenedBackup, open_backup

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


async def wait_long_to_see(desk: OpenedBackup, *words: str) -> None:
    """The pages are read, unlocked and written for real."""

    await desk.desk.until(lambda: desk.sees(*words), " and ".join(words), timeout=120)


async def restore(desk: OpenedBackup) -> None:
    await wait_long_to_see(desk, "signed, unlocked", "Restore files  r")
    await desk.press("r")
    await wait_long_to_see(desk, "Restore these files?", "Restore 2 files", "enter go")
    await desk.press("enter")
    await wait_long_to_see(desk, "Your files are back", "enter go")
    assert not desk.sees("not verified")
    result = desk.desk.result
    assert isinstance(result, RestoreResult)
    assert result.trust_basis == "internally_consistent"
    assert len(result.output_paths) == 2


@on_the_desk
async def restore_with_sheets(backup: Path, names: tuple[str, str]) -> None:
    """Load the first sheet of three and then the last one, as they turn up."""

    async with open_backup(backup) as desk:
        await desk.open("qr_document.pdf")
        await wait_long_to_see(desk, "signed, locked", "No shards yet")
        first, second = names
        await desk.press("a")
        await desk.pick("Load shards", first)
        await wait_long_to_see(desk, "1 of 2 shards", "shard 2 or 3")
        await desk.press("a")
        await desk.pick("Load shards", second)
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


def look_at(photos: list[Path]) -> PapersFacts:
    opened = OpenBackup()
    opened.load(BackupSource.from_paths(photos))
    reading = opened.reading()
    found = read_backup(replace(reading, tell=opened.note))
    assert opened.store(reading, found)
    return opened.papers("problem" if found.problem else "locked")


@pytest.mark.parametrize(("design", "paper"), [("forge", "A4"), ("archive", "A5")])
def test_the_page_that_is_missing_from_a_printed_backup_is_named(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, design: str, paper: str
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "settings"))
    (tmp_path / "records").mkdir()
    # Bytes without order do not get smaller, so the backup has several pages.
    (tmp_path / "records" / "photo.raw").write_bytes(random.Random(5).randbytes(20_000))
    back_up(tmp_path, "--design", design, "--paper", paper)
    [backup] = (tmp_path / "backup").glob("backup-*")
    photos = photograph(backup / "qr_document.pdf", tmp_path / "photos")
    assert len(photos) >= 4
    assert look_at(list(photos)).pages == len(photos)

    for number in range(1, len(photos) + 1):
        papers = look_at([photo for page, photo in enumerate(photos, 1) if page != number])

        assert papers.asked == Asked(f"Page {number} is missing", f"Add page {number}")
        assert papers.papers[number - 1].number == number
