"""Open a backup in a folder of the test's own, and use it the way a person does."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager, chdir
from pathlib import Path
from threading import Event
from typing import Any

from textual import events
from textual.widget import Widget
from textual.widgets import OptionList

from ethernity.app.desk.app import TaskModels
from ethernity.app.desk.open_desk import PANELS, OpenDesk
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.tasks.backup_files import PagesToAdd, check_pages
from ethernity.tasks.backup_reader import read_backup
from ethernity.tasks.backup_snapshot import (
    BackupReading,
    BackupSource,
    LoadedVersion,
    OpenBackupSnapshot,
    OpenProblem,
    OpenTask,
    WayOn,
)
from ethernity.tasks.file_scan import FolderListing, list_folder
from ethernity.tasks.recovery_inputs import CheckedSheet
from ethernity.tasks.settings import SettingsTaskState
from tests.support.desk import open_desk
from tests.support.desk_dialogs import Host, OpenDialog
from tests.unit.small_backups import PASSPHRASE

ID = "8d44f12960c1b7aa"
FILES = (("legal/will-2026.pdf", 4_900), ("accounts.kdbx", 11_300), ("recovery-codes.txt", 1_400))
WRONG_PASSPHRASE = OpenProblem(
    "PASSPHRASE_DID_NOT_OPEN",
    "This didn't open the backup",
    "You typed 23 words. Ethernity makes 12, 15, 18, 21 or 24. "
    "Check the passphrase for a typo or a missing word. "
    "If it is right, the original backup may be missing from what you loaded.",
    (WayOn("change_passphrase", "Change the passphrase"), WayOn("add_files", "Add the pages")),
)

Reader = Callable[[BackupReading], OpenBackupSnapshot]
Checker = Callable[[Sequence[Path]], PagesToAdd]


def fingerprint_of(index: int) -> str:
    """The made-up fingerprint of a made-up version."""
    return f"{index + 1:x}f2c41d85b7ae0c6" * 4


def open_snapshot(updates: int = 2, **changes: Any) -> OpenBackupSnapshot:
    """What reading an unlocked backup finds, made up."""
    versions = tuple(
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
    facts: dict[str, Any] = {"phase": "locked", "versions": (), "newest_works": False}
    return open_snapshot(**facts | {"sheets": sheets} | changes)


def sheet(number: int, words: str = "", *, fits: bool = True, file: str = "") -> CheckedSheet:
    """A made-up recovery sheet of 3, of which 2 are needed."""
    return CheckedSheet(
        file=Path(file) if file else None,
        kind="passphrase",
        number=number,
        needed=2,
        total=3,
        fits=fits,
        words=words or f"Sheet {number}",
        belongs_to=fingerprint_of(0) if fits else None,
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
        self.end.wait(10)
        self.at_work -= 1
        return self.found.pop(0) if len(self.found) > 1 else self.found[0]


class OpenBackupDesk(OpenDialog):
    """An opened backup on screen."""

    screen: OpenDesk

    @property
    def tasks(self) -> TaskModels:
        return self.host.tasks

    @property
    def task(self) -> str | None:
        """The task on top. None while a dialog lies over it."""
        return self.desk.open_task

    async def pick(self, question: str, *names: str) -> None:
        """Mark files and folders in the picker that is on screen, and take them."""
        await self.wait_to_see(question)
        for count, name in enumerate(names, start=1):
            await self.wait_to_see(name)
            await self.press("home")
            for _ in range(30):
                if self.lit == name:
                    break
                await self.press("down")
            else:
                raise AssertionError(f"{name!r} is not in the list. Screen:\n{self.desk.text}")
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


def _all_can_join(paths: Sequence[Path]) -> PagesToAdd:
    """What looking at more pages finds when the backup is made up too."""
    return PagesToAdd(tuple(paths))


@asynccontextmanager
async def open_backup(
    folder: Path,
    *,
    task: OpenTask = "restore",
    read: Reader = read_backup,
    check: Checker | None = None,
    source: BackupSource | None = None,
    panels: Mapping[OpenTask, type[Widget]] | None = None,
    read_folder: Callable[[Path], FolderListing] = list_folder,
    size: tuple[int, int] = (120, 36),
    host: Host | None = None,
) -> AsyncIterator[OpenBackupDesk]:
    """Start the desk in ``folder`` and go to a task on an opened backup.

    ``source`` was opened before. ``panels`` stand in for those of the tasks. ``check`` looks at
    more pages. Without one, all of them can join a made-up backup.
    """
    made_up = _all_can_join if isinstance(read, MadeUp) else check_pages
    host = host or Host()
    host.tasks = TaskModels.fresh(SettingsTaskState.from_current(DEFAULT_CONFIG_PATH))
    if source is not None:
        host.opened_backup.load(source)
    with chdir(folder):
        async with open_desk(host, size=size) as desk:
            opened = OpenBackupDesk(desk, host)
            opened.screen = OpenDesk(
                host.task_states,
                host.opened_backup,
                task,
                read=read,
                check=check or made_up,
                read_folder=read_folder,
                panels={**PANELS, **(panels or {})},
            )
            host.call_later(host.push_screen, opened.screen, opened.answers.append)
            # A dialog can lie over it at once, when what is open has a problem.
            await opened.wait_to_see("›", "Replace sheets", "Backup")
            yield opened


__all__ = [
    "FILES",
    "ID",
    "WRONG_PASSPHRASE",
    "Checker",
    "MadeUp",
    "OpenBackupDesk",
    "fingerprint_of",
    "locked_snapshot",
    "open_backup",
    "open_snapshot",
    "sheet",
]
