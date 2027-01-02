"""Pictures of an opened backup: what is at its left, and what can stand in the way of a task."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from ethernity.app.desk.opening.backup_reader import read_backup
from ethernity.app.desk.opening.backup_snapshot import (
    BackupReading,
    BackupSource,
    OpenBackupSnapshot,
    OpenProblem,
    OpenStep,
    Way,
)
from ethernity.app.desk.opening.sheets import CheckedSheet
from tests.support.backups import small_backup
from tests.support.desk import ScreenHost
from tests.support.opened_backup import (
    PAGES_MISSING,
    MadeUp,
    OpenedBackup,
    fingerprint_of,
    locked_snapshot,
    open_backup,
    open_snapshot,
    photos,
    sheet,
    steps_of,
)
from tests.support.samples import ARCHIVE, LARGE_WINDOW, SECRET, SMALLEST_WINDOW, USUAL_WINDOW, Size
from tests.support.snapshots import Scene, Take
from tests.visual.setup import pictured_restore

PAGES = BackupSource("folder", (ARCHIVE / "backup-8d44f129",))
OTHER_SHEET = sheet(2, "Shard 2 of another backup", fault="another_backup", file="other.png")
WRONG_PAGE = OpenProblem(
    "SOURCE_PAGES_MISSING",
    "Some pages are missing",
    "8 of 9 codes found. The backup needs every page.",
    (Way("add_files", "Add a better scan"), Way("type_text", "Type its text")),
)

# Every page as a photo of its own, all read.
STEPS = tuple(steps_of(photos()))


class ToldPhotos(MadeUp):
    """Tells the steps of reading made-up photos, and then finds what the test says."""

    def __init__(
        self, steps: Sequence[OpenStep], *found: OpenBackupSnapshot, held: bool = False
    ) -> None:
        super().__init__(*found, held=held)
        self.steps = steps

    def __call__(self, reading: BackupReading) -> OpenBackupSnapshot:
        assert reading.tell is not None
        for step in self.steps:
            reading.tell(step)
        return super().__call__(reading)


@asynccontextmanager
async def _pictured(
    size: Size, *found: Any, sheets: Sequence[Path] = (), **options: Any
) -> AsyncIterator[OpenedBackup]:
    """An opened backup. ``sheets`` are the files that were loaded as its sheets before."""

    options = {"read": MadeUp(*found or [open_snapshot()]), "source": PAGES} | options
    host = ScreenHost()
    if sheets:
        host.opened_backup.load(options.pop("source"))
        host.opened_backup.add_sheets(sheets)
    # From the start: a bar that moved once could still be on screen when the picture is taken.
    host.animation_level = "none"
    with TemporaryDirectory() as folder:
        async with open_backup(Path(folder).resolve(), size=size, host=host, **options) as opened:
            if opened.screen.opened.source is None:
                opened.screen.folder = ARCHIVE
            yield opened


def _shows(*words: str, found: Any = None, **options: Any) -> Take:
    async def take(scene: Scene) -> list[str]:
        async with _pictured(scene.size, *([found] if found else []), **options) as opened:
            await opened.wait_to_see(*words)
            return await scene.capture(opened.desk)

    return take


async def _ready_to_restore(scene: Scene) -> list[str]:
    """The versions of a backup, with a folder to restore to that can be made."""

    async with pictured_restore(scene.size, open_snapshot()) as desk:
        await desk.wait_to_see("newest you loaded", "Restore files  r")
        return await scene.capture(desk.desk)


async def _reading(scene: Scene) -> list[str]:
    """Four photos were read, the fifth is being read, and three wait."""

    steps = STEPS[: 1 + 2 * 4 + 1]
    read = ToldPhotos(steps, open_snapshot(), held=True)
    async with _pictured(scene.size, read=read) as opened:
        try:
            await opened.wait_to_see("Still reading it", "36 of 70 codes")
            return await scene.capture(opened.desk, at_work=["reading"])
        finally:
            read.end.set()


async def _unlocking(scene: Scene) -> list[str]:
    """The passphrase was typed, and the key is computed."""

    read = ToldPhotos(STEPS, _one_document(), open_snapshot(documents=1))
    async with _pictured(scene.size, read=read) as opened:
        await opened.wait_to_see("No shards yet")
        read.end.clear()
        try:
            await opened.type_passphrase(SECRET)
            opened.tell_unlocking(_one_document())
            await opened.wait_to_see("Unlocking it", "slow on purpose")
            return await scene.capture(opened.desk, at_work=["reading"])
        finally:
            read.end.set()


def _one_document(*sheets: CheckedSheet, **changes: Any) -> OpenBackupSnapshot:
    """The backup of the photos, which has no updates."""

    return locked_snapshot(*sheets, **{"documents": 1} | changes)


def _locked(*found: CheckedSheet, words: Sequence[str], sheets: Sequence[Path] = ()) -> Take:
    return _shows(*words, read=ToldPhotos(STEPS, _one_document(*found)), sheets=sheets)


def _pages_missing(steps: Sequence[OpenStep], *words: str) -> Take:
    failed = _one_document(phase="failed", problem=PAGES_MISSING)

    async def take(scene: Scene) -> list[str]:
        async with _pictured(scene.size, read=ToldPhotos(steps, failed)) as opened:
            await opened.wait_to_see(*words)
            assert opened.panel == "papers"
            return await scene.capture(opened.desk)

    return take


async def _wrong_passphrase(scene: Scene) -> list[str]:
    def read(reading: BackupReading) -> OpenBackupSnapshot:
        if reading.passphrase is None:
            return locked_snapshot()
        # Keep the pictured pages stable, but let the reader diagnose what was typed.
        source = BackupSource("text", text=small_backup().original.text)
        found = read_backup(BackupReading(source, reading.passphrase))
        return locked_snapshot(problem=found.problem)

    async with _pictured(scene.size, read=read) as opened:
        await opened.wait_to_see("signed, locked")
        await opened.type_passphrase("a " * 22 + SECRET)
        await opened.wait_to_see("You typed 23 words", "esc close")
        return await scene.capture(opened.desk)


def _fingerprint(typed: str, words: str) -> Take:
    async def take(scene: Scene) -> list[str]:
        async with _pictured(scene.size, task="add_files") as opened:
            await opened.wait_to_see("Did you ever print")
            await opened.press("f")
            await opened.wait_to_see("Not checked yet.")
            await opened.type(typed)
            await opened.wait_to_see(words)
            return await scene.capture(opened.desk)

    return take


async def _pasting(scene: Scene) -> list[str]:
    async with _pictured(scene.size, source=None) as opened:
        await opened.press("t")
        await opened.wait_to_see("Type or paste the text")
        await opened.type("=== MAIN FRAME ===")
        return await scene.capture(opened.desk)


SCENES = [
    Scene(
        "open-nothing",
        _shows("Open a folder, scans or PDFs", source=None),
        (USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW),
    ),
    Scene("open-reading", _reading),
    Scene(
        "open-locked",
        _locked(sheet(1), words=["1 of 2 shards", "Backup 8 pages"]),
        (USUAL_WINDOW, LARGE_WINDOW),
    ),
    Scene("open-no-shards", _locked(words=["any shard", "The first one shows how many"])),
    Scene(
        "open-many-shards",
        _locked(
            *(sheet(number, needed=12, total=20) for number in (1, 2, 3)),
            words=["3 of 12 shards", "9 more"],
        ),
    ),
    *(
        Scene(
            "open-wrong-sheet",
            _locked(
                sheet(1),
                OTHER_SHEET,
                words=[why, "1 of 2 shards"],
                sheets=[Path("other.png")],
            ),
            (size,),
        )
        for size, why in ((USUAL_WINDOW, "Another backup"), (LARGE_WINDOW, "From another backup"))
    ),
    Scene("open-unlocking", _unlocking),
    Scene(
        "open-missing-page",
        _pages_missing(tuple(steps_of(photos(without=[4]))), "Page 4 is missing", "Add page 4"),
    ),
    Scene(
        "open-partly-read",
        _pages_missing(
            tuple(steps_of(photos(partly={4: 7}))), "7 of 9", "Some codes could not be read"
        ),
    ),
    Scene(
        "open-wrong-page",
        _shows("Type its text", found=locked_snapshot(phase="failed", problem=WRONG_PAGE)),
    ),
    Scene("open-wrong-passphrase", _wrong_passphrase),
    Scene("open-versions", _ready_to_restore, (USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW)),
    Scene(
        "open-question",
        _shows("Did you ever", "Not sure", task="add_files"),
        (USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW),
    ),
    Scene(
        "open-refused",
        _shows(
            "Load signing-key shards",
            found=open_snapshot(sealed=True),
            task="replace_recovery_docs",
        ),
    ),
    Scene("open-fingerprint", _fingerprint(fingerprint_of(2)[:12], "12 of 64")),
    Scene("open-wrong-fingerprint", _fingerprint("ab" * 32, "Enter lets you load it")),
    Scene("open-paste", _pasting),
]
