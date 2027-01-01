"""Open a backup in a folder of the test's own, and use it the way a person does.

``open_snapshot`` makes up what is known of a backup, ``with_versions`` and ``with_files`` its
versions and its files.

``photo`` and the names after it make up photos of a backup: what each file has, told step by step
as a worker tells it. That backup has 70 codes on 8 pages: 9 on each, and on the last one 7 and the
signature.
"""

from __future__ import annotations

import asyncio
from collections.abc import (
    AsyncIterator,
    Callable,
    Collection,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from contextlib import AbstractContextManager, asynccontextmanager, chdir, contextmanager
from dataclasses import replace
from itertools import groupby
from pathlib import Path
from threading import Event
from typing import Any, Generic, TypeVar
from unittest import mock

from textual import events
from textual.geometry import Region
from textual.message import Message
from textual.widgets import OptionList

from ethernity.app.desk.file_rows import FolderListing, list_folder
from ethernity.app.desk.opening.backup_files import (
    PagesToAdd,
    SignatureFile,
    check_pages,
    signatures_in,
    source_from_files,
)
from ethernity.app.desk.opening.backup_reader import changes_between, lacking_between, read_backup
from ethernity.app.desk.opening.backup_snapshot import (
    BackupReading,
    BackupSource,
    LoadedVersion,
    OpenBackupSnapshot,
    OpenProblem,
    OpenStep,
    OpenTask,
    Unlocks,
    Way,
)
from ethernity.app.desk.opening.page_layouts import PageLayout
from ethernity.app.desk.opening.papers import PapersFacts
from ethernity.app.desk.opening.read_files import (
    Began,
    DocumentCodes,
    Expected,
    FileCodes,
    PagesRead,
    ReadStep,
)
from ethernity.app.desk.opening.sheets import CheckedSheet, SheetFault
from ethernity.app.desk.panels import task as task_panel
from ethernity.app.desk.panels.restore_facts import chosen_version
from ethernity.app.desk.panels.versions import VersionItem, VersionList
from ethernity.app.desk.pictures.papers import Papers, PaperSketches, SeenDesign, sketch_papers
from ethernity.app.desk.preferences import SettingsTaskState
from ethernity.app.desk.screens import opened as open_screen
from ethernity.app.desk.screens.opened import OpenDesk
from ethernity.app.desk.task_types import TaskModels
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from tests.support.backups import PASSPHRASE
from tests.support.cells import Drawing, drawing
from tests.support.desk import Host, OpenDialog, open_desk
from tests.support.waiting import PATIENCE, wait_for_the_test

ID = "8d44f12960c1b7aa"
FILES = (("legal/will-2026.pdf", 4_900), ("accounts.kdbx", 11_300), ("recovery-codes.txt", 1_400))
WRONG_PASSPHRASE = OpenProblem(
    "PASSPHRASE_DID_NOT_OPEN",
    "This didn't open the backup",
    "You typed 23 words. Ethernity makes 12, 15, 18, 21 or 24. "
    "Check the passphrase for a typo or a missing word. "
    "If it is right, the original backup may be missing from what you loaded.",
    (Way("change_passphrase", "Change the passphrase"), Way("add_files", "Add the pages")),
)

Reader = Callable[[BackupReading], OpenBackupSnapshot]
Checker = Callable[[Sequence[Path]], PagesToAdd]
_Found = TypeVar("_Found")


def fingerprint_of(index: int) -> str:
    """The made-up fingerprint of a made-up version."""
    return f"{index + 1:x}f2c41d85b7ae0c6" * 4


def with_their_changes(versions: Iterable[LoadedVersion]) -> tuple[LoadedVersion, ...]:
    """Versions that say what each one changed or lacks. A file's size stands for what is in it."""
    before: dict[str, bytes] | None = None
    earlier: dict[str, None] = {}
    told = []
    for version in versions:
        now = {path: str(size).encode() for path, size in version.files}
        changes = changes_between(before, now) if before is not None else ()
        told.append(replace(version, changes=changes, lacking=lacking_between(earlier, now)))
        before = now
        earlier |= dict.fromkeys(now)
    return tuple(told)


def open_snapshot(updates: int = 2, **changes: Any) -> OpenBackupSnapshot:
    """What reading an unlocked backup finds, made up."""
    versions = with_their_changes(
        LoadedVersion(
            index=index,
            name=f"update {index:02}" if index else "original",
            state="usable",
            words="newest you loaded" if index == updates else "",
            fingerprint=fingerprint_of(index),
            is_newest=index == updates,
            files=FILES[: index + 1],
        )
        for index in range(updates + 1)
    )
    facts: dict[str, Any] = {
        "phase": "open",
        "form": "folder",
        "documents": len(versions),
        "backup_id": ID,
        "signatures": "verified",
        "sealed": False,
        "versions": versions,
        "newest_works": True,
    }
    return OpenBackupSnapshot(**facts | changes)


def locked_snapshot(*sheets: CheckedSheet, **changes: Any) -> OpenBackupSnapshot:
    """What reading a locked backup finds, made up."""
    facts: dict[str, Any] = {
        "phase": "locked",
        "versions": (),
        "newest_works": False,
        "sheets": sheets,
    }
    return open_snapshot(**facts | changes)


def sheet(
    number: int,
    words: str = "",
    *,
    file: str | Path = "",
    needed: int = 2,
    total: int = 3,
    fault: SheetFault | None = None,
) -> CheckedSheet:
    """A made-up recovery sheet of 3, of which 2 are needed. One with a ``fault`` doesn't fit."""
    return CheckedSheet(
        file=Path(file) if file else None,
        kind="passphrase",
        number=number,
        needed=needed,
        total=total,
        fits=fault is None,
        words=words or f"Shard {number}",
        belongs_to=fingerprint_of(0) if fault is None else None,
        fault=fault,
    )


class MadeUp:
    """Reads what the test says, at once or when ``end`` is set. ``readings`` has what was asked."""

    def __init__(self, *found: OpenBackupSnapshot, held: bool = False) -> None:
        self.found = list(found)
        self.end, self.begun = Event(), Event()
        self.readings: list[BackupReading] = []
        self.at_work = self.most_at_work = 0
        if not held:
            self.end.set()

    def __call__(self, reading: BackupReading) -> OpenBackupSnapshot:
        self.readings.append(reading)
        self.at_work += 1
        self.begun.set()
        self.most_at_work = max(self.most_at_work, self.at_work)
        wait_for_the_test(self.end, "the reading")
        self.at_work -= 1
        return self.found.pop(0) if len(self.found) > 1 else self.found[0]


class HeldLook(Generic[_Found]):
    """A look at chosen files that ends only when the test says so."""

    def __init__(self, look: Callable[[Sequence[Path]], _Found]) -> None:
        self._look = look
        self.begun, self.end = Event(), Event()

    def __call__(self, paths: Sequence[Path]) -> _Found:
        self.begun.set()
        wait_for_the_test(self.end, "the look at the chosen files")
        return self._look(paths)

    async def begin(self) -> None:
        """Wait until the look has begun."""
        if not await asyncio.to_thread(self.begun.wait, PATIENCE):
            raise TimeoutError("Nothing was looked at")


class HeldChecks:
    """A look at the folder to save in that finds nothing wrong. ``hold`` holds it back."""

    def __init__(self, found: Any = None, *, at: str = "the folder") -> None:
        self._found, self._at = found, at
        self.begun, self.end = Event(), Event()
        self.end.set()

    def __call__(self, *_asked: Any) -> Any:
        self.begun.set()
        wait_for_the_test(self.end, f"the look at {self._at}")
        return self._found

    def hold(self) -> None:
        """Hold back every look from now on, until the test sets ``end``."""
        self.begun.clear()
        self.end.clear()

    async def begin(self) -> None:
        """Wait until a look has begun that is held back."""
        assert await asyncio.to_thread(self.begun.wait, PATIENCE), f"Nobody looked at {self._at}"


def held_signatures() -> AbstractContextManager[HeldLook[SignatureFile]]:
    return _held(signatures_in)


def held_sources() -> AbstractContextManager[HeldLook[BackupSource]]:
    return _held(source_from_files)


@contextmanager
def _held(check: Callable[[Sequence[Path]], _Found]) -> Iterator[HeldLook[_Found]]:
    look = HeldLook(check)
    with mock.patch.object(task_panel, check.__name__, look):
        try:
            yield look
        finally:
            look.end.set()


class OpenedBackup(OpenDialog):
    """An opened backup on screen."""

    screen: OpenDesk
    _queued: list[str]
    # What the papers showed, from before the first picture of the screen on.
    papers_so_far: list[PapersFacts]

    @property
    def tasks(self) -> TaskModels:
        return self.host.tasks

    @property
    def task(self) -> str | None:
        """The task on top. None while a dialog lies over it."""
        return self.desk.open_task

    async def options(self) -> None:
        await self.press("m")
        await self.wait_to_see("More options", "esc close")

    async def pick(self, question: str, *names: str) -> None:
        """Mark files and folders in the picker that is on screen, and take them."""
        await self.wait_to_see(question)
        for count, name in enumerate(names, start=1):
            await self.wait_to_see(name)
            await self.desk.light(name)
            await self.press("space")
            await self.wait_to_see(f"{count} marked")
        await self.press("enter")
        await self.back()

    async def back(self) -> None:
        """Wait until no dialog lies over the backup."""
        await self.desk.until(lambda: self.task is not None, "the opened backup")

    async def open(self, *names: str) -> None:
        await self.press("o")
        await self.pick("Open a backup", *names)

    async def read_from_text(self, text: str) -> None:
        """Open typed text instead, from the options that are on screen with that row lit."""
        await self.press("enter")
        await self.wait_to_see("Read the backup from", "Type its text")
        await self.click("Type its text")
        await self.wait_to_see("Type or paste the text", "ctrl+s open it")
        await self.type(text)
        await self.press("ctrl+s")
        await self.wait_to_see("More options", "typed text")

    async def nothing_at_work(self) -> None:
        """Wait until all work beside the UI has ended, for work that changes nothing in view."""
        await self.desk.until(
            lambda: all(worker.is_finished for worker in self.host.workers), "the end of the work"
        )

    async def only_one_at_work(self) -> None:
        """Wait until the only work beside the UI is what the test still holds back."""
        await self.desk.until(
            lambda: sum(not worker.is_finished for worker in self.host.workers) == 1,
            "the end of all other work",
        )

    def tell(self, *steps: OpenStep, number: int | None = None) -> None:
        """Tell the screen what a worker has read, of the open backup or that with ``number``."""
        number = self.host.opened_backup.number if number is None else number
        for step in steps:
            self.screen.post_message(OpenDesk.Told(number, step))

    def tell_unlocking(self, found: OpenBackupSnapshot) -> None:
        """Tell the screen that the worker unlocks the backup now. ``found`` is the locked one."""
        self.tell(Unlocks(self.host.opened_backup.reading(), found))

    @property
    def panel(self) -> str:
        """What is at the right of the slab "Backup"."""
        return self.screen.panel

    @property
    def papers(self) -> Drawing:
        """The picture of the papers, also when it shows what a backup needs."""
        return drawing(self.screen.query_one(Papers))

    @property
    def room_for_papers(self) -> Region:
        """Where on the screen the papers are drawn."""
        return self.screen.query_one(Papers).region

    def papers_from_now_on(self) -> list[PapersFacts]:
        """Everything the papers show from now on, also what is there for a moment only."""
        shown: list[PapersFacts] = []

        self.screen.watch(
            self.screen.query_one(Papers), "facts", lambda facts: shown.append(facts), init=False
        )
        return shown

    async def go_home(self) -> None:
        """Leave the backup for Home, where it stays open."""
        await self.press("escape")
        await self.wait_to_see("backups that live on paper")

    async def type_passphrase(self, words: str = PASSPHRASE) -> None:
        await self.press("p")
        await self.wait_to_see("Type the passphrase", "enter go on")
        await self.type(words)
        await self.press("enter")
        # A wrong one is asked for again, so another dialog can be there already.
        await self.wait_until_gone("Type the passphrase")

    async def paste(self, text: str) -> None:
        """Paste, as a terminal does it."""
        self.host.post_message(events.Paste(text))

    @property
    def lit_version(self) -> str:
        """The name of the lit version. Empty when none is."""
        item = self.screen.query_one(VersionList).highlighted_child
        return item.row.name if isinstance(item, VersionItem) else ""

    @property
    def chosen_version(self) -> str:
        """The name of the version that Restore restores."""
        snapshot = self.host.opened_backup.snapshot
        version = chosen_version(self.tasks.restore, snapshot) if snapshot is not None else None
        return version.name if version is not None else ""

    async def press_while_versions_come(self, first: str, *keys: str) -> None:
        """Press a key that fills the list of versions again, and the others while it does so."""
        self._queued.extend(keys)
        await self.press(first)
        await self.desk.until(lambda: not self._queued, "the versions to reload")

    async def go_to(self, key: str, task: OpenTask) -> None:
        await self.press(key)
        await self.desk.until(lambda: self.task == task, task)

    @property
    def lit_words(self) -> str:
        """What the lit row of the list with the focus reads. Empty without such a list."""
        focused = self.host.screen.focused
        lit = focused.highlighted_option if isinstance(focused, OptionList) else None
        return str(lit.prompt) if lit is not None else ""

    @property
    def something_has_the_focus(self) -> bool:
        focused = self.host.screen.focused
        return focused is not None and focused.region.area > 0


class TaskDesk(OpenedBackup):
    """A task whose pages are supplied by the test."""

    async def say_newest(self) -> None:
        await self.wait_to_see("Did you ever print")
        await self.press("n")
        await self.wait_to_see("You said")

    async def review_pages(self, title: str) -> None:
        await self.wait_to_see("Review pages  r")
        await self.press("r")
        await self.wait_to_see(title, "enter go")

    async def wait_for_ending(self, *words: str) -> None:
        await self.desk.until(lambda: self.ending is not None, "the ending")
        await self.wait_to_see(*words, "enter go")


_View = TypeVar("_View", bound=OpenedBackup)


def _all_can_join(paths: Sequence[Path]) -> PagesToAdd:
    """What looking at more pages finds when the backup is made up too."""
    return PagesToAdd(tuple(paths))


@asynccontextmanager
async def open_backup(
    folder: Path,
    *,
    task: OpenTask = "restore",
    view: type[_View] = OpenedBackup,
    read: Reader = read_backup,
    check: Checker | None = None,
    source: BackupSource | None = None,
    added: Sequence[Path] = (),
    read_folder: Callable[[Path], FolderListing] = list_folder,
    size: tuple[int, int] = (120, 36),
    host: Host | None = None,
    seen: SeenDesign | None = None,
    sketch: Callable[[str, str], PaperSketches] = sketch_papers,
) -> AsyncIterator[_View]:
    """Start the desk in ``folder`` and go to a task on an opened backup.

    ``source`` was opened before. Without ``check``, any new pages may join a made-up backup.
    """
    made_up = _all_can_join if isinstance(read, MadeUp) else check_pages
    host = host or Host()
    queued: list[str] = []

    def during_reload(_message: Message) -> None:
        # Wait for the gap between removing old version rows and highlighting the new ones.
        if queued and opened.screen.query_one(VersionList).choosing and not opened.lit_version:
            for key in queued:
                host.post_message(events.Key(key, None).set_sender(host))
            queued.clear()

    host.tasks = TaskModels.fresh(SettingsTaskState.from_current(DEFAULT_CONFIG_PATH))
    if added:
        folders = [path for path in added if path.is_dir()]
        host.tasks.add_files.input_dirs = folders
        host.tasks.add_files.input_paths = [path for path in added if path not in folders]
    if source is not None:
        host.opened_backup.load(source)
    with (
        chdir(folder),
        mock.patch.multiple(
            open_screen,
            read_backup=read,
            check_pages=check or made_up,
            sketch_papers=sketch,
        ),
        mock.patch.object(task_panel, "list_folder", read_folder),
    ):
        async with open_desk(host, size=size, watch=during_reload) as desk:
            opened = view(desk, host)
            opened._queued = queued
            opened.screen = OpenDesk(host.tasks, host.opened_backup, task, seen=seen)
            shown = opened.papers_so_far = [opened.screen.papers]
            host.watch(opened.screen, "papers", lambda facts: shown.append(facts), init=False)
            try:
                host.call_later(host.push_screen, opened.screen, opened.answers.append)
                # A dialog can lie over it at once, when what is open has a problem.
                await opened.wait_to_see("›", "Replace shards", "Backup")
                yield opened
            finally:
                # Cancelling the worker waits for the reader's thread to finish.
                if isinstance(read, MadeUp):
                    read.end.set()


def with_versions(*versions: Mapping[str, int], **changes: Any) -> OpenBackupSnapshot:
    """An opened backup whose versions, from the original on, have these files, by their size."""

    snapshot = open_snapshot(len(versions) - 1, **changes)
    made = (
        replace(version, files=tuple(files.items()))
        for version, files in zip(snapshot.versions, versions, strict=True)
    )
    return replace(snapshot, versions=with_their_changes(made))


def with_files(files: Mapping[str, int], *, updates: int = 2, **changes: Any) -> OpenBackupSnapshot:
    """An opened backup whose newest version has these files. Each update added the next one."""

    each = list(files.items())
    versions = (dict(each[: len(each) - later]) for later in range(updates, -1, -1))
    return with_versions(*versions, **changes)


BACKUP = b"a backup"
CODES, PAGES = 70, 8
_ON_A_PAGE = 9

# What reading a backup finds when codes are missing.
PAGES_MISSING = OpenProblem(
    "SOURCE_PAGES_MISSING",
    "Some pages are missing",
    "The backup needs every page.",
    (Way("add_files", "Add a better scan"), Way("type_text", "Type its text")),
)


def photo(number: int, *, codes: int | None = None) -> FileCodes:
    """A photo of a page. With ``codes``, only so many of its codes could be read."""
    start = _ON_A_PAGE * (number - 1)
    places = frozenset(range(start, min(CODES, start + _ON_A_PAGE))[:codes])
    found = DocumentCodes(BACKUP, CODES, places)
    signatures = frozenset({BACKUP} if number == PAGES else ())
    file = Path(f"/photos/photo-{number}.jpg")
    return FileCodes(file, len(places) + len(signatures), (found,), signatures=signatures)


def photos(
    *, without: Collection[int] = (), partly: dict[int, int] | None = None
) -> list[FileCodes]:
    """The photos of all pages. ``partly`` says how many codes could be read of some."""
    partly = partly or {}
    return [
        photo(number, codes=partly.get(number))
        for number in range(1, PAGES + 1)
        if number not in without
    ]


def one_pdf(codes: int = CODES) -> FileCodes:
    """A PDF with all pages. ``codes`` are those that could be read."""
    found = DocumentCodes(BACKUP, CODES, frozenset(range(codes)))
    return FileCodes(Path("/photos/backup.pdf"), codes, (found,), one_page=False)


def shard_in(file: Path, number: int, *, backup: bytes = BACKUP) -> FileCodes:
    """A file with one shard, as the shard names itself. It is for the backup it names."""
    named = CheckedSheet(
        file=file,
        kind="passphrase",
        number=number,
        needed=2,
        total=3,
        words=f"Shard {number} of another backup",
        fault="another_backup",
        backup_id=backup.hex(),
    )
    return FileCodes(file, 1, sheets=(named,))


def steps_of(files: Sequence[FileCodes], *, as_shards: bool = False) -> Iterator[ReadStep]:
    """The steps of reading these files one after the other."""
    yield Expected(tuple(found.file for found in files), as_shards)
    for found in files:
        yield Began(found.file)
        yield found
    if not as_shards:
        yield PagesRead((PageLayout(_ON_A_PAGE, _ON_A_PAGE),))


def things_in(picture: Drawing) -> list[Region]:
    """What lies beside each other in a picture of gathered papers, from left to right.

    A paper counts with the edges of those behind it. A free place is only a line, and does not
    count. Above and below, a place is given in half lines.
    """
    ground = picture.halves[-1][0]
    columns = [
        {y for y, row in enumerate(picture.halves) if row[x] != ground}
        | {2 * y for y, line in enumerate(picture.letters) if line[x] in "▌▐"}
        for x in range(len(picture.halves[0]))
    ]
    things = []
    for drawn, group in groupby(enumerate(columns), key=lambda column: bool(column[1])):
        if drawn:
            beside, lines = zip(*group, strict=True)
            rows = set().union(*lines)
            corners = (beside[0], min(rows), beside[-1] + 1, max(rows) + 1)
            things.append(Region.from_corners(*corners))
    return things


__all__ = [
    "BACKUP",
    "CODES",
    "Checker",
    "FILES",
    "HeldChecks",
    "HeldLook",
    "ID",
    "MadeUp",
    "OpenedBackup",
    "PAGES",
    "PAGES_MISSING",
    "Reader",
    "TaskDesk",
    "WRONG_PASSPHRASE",
    "fingerprint_of",
    "held_signatures",
    "held_sources",
    "locked_snapshot",
    "one_pdf",
    "open_backup",
    "open_snapshot",
    "photo",
    "photos",
    "shard_in",
    "sheet",
    "steps_of",
    "things_in",
    "with_files",
    "with_their_changes",
    "with_versions",
]
