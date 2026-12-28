"""Open New backup in a folder of the test's own, and use it the way a person does."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from contextlib import asynccontextmanager, chdir
from dataclasses import replace
from functools import wraps
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from typing import Any, ParamSpec
from unittest import mock

from textual import on
from textual.app import ComposeResult
from textual.widgets import Label

from ethernity.app.desk.app import TaskModels
from ethernity.app.desk.backup import Backup
from ethernity.app.desk.controls import LoudButton
from ethernity.app.desk.dialogs import DeskScreen, TaskScreen
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.file_scan import measure_inputs
from ethernity.tasks.models import TaskIssue
from ethernity.tasks.output_checks import check_save_folder
from ethernity.tasks.page_plan import BackupCount, backup_count_key, count_backup, documents_to_make
from ethernity.tasks.settings import SettingsTaskState
from tests.support.desk import Desk, open_desk
from tests.support.desk_dialogs import Host, OpenDialog
from tests.support.waiting import wait_for_the_test

Asked = ParamSpec("Asked")


def made_up_backup_count(state: BackupTaskState, *, pages: int = 14) -> BackupCount:
    """What counting finds, made up at once: ``pages`` for the backup and 1 for all others."""
    key = backup_count_key(state)
    if not state.marked:
        return BackupCount(key=key)
    plan = documents_to_make(state)
    documents = tuple(
        replace(document, pages=pages if document.kind == "backup" else 1)
        for document in plan.documents
    )
    return BackupCount(
        key=key, measure=measure_inputs(state.marked), plan=replace(plan, documents=documents)
    )


def on_the_desk(test: Callable[Asked, Awaitable[None]]) -> Callable[Asked, None]:
    """Run an async test."""

    @wraps(test)
    def run(*args: Asked.args, **kwargs: Asked.kwargs) -> None:
        async def play() -> None:
            await test(*args, **kwargs)

        asyncio.run(play())

    return run


class HeldBackupCount:
    """Counts that end only when the test says so. Each says how many files it was for.

    With ``count``, each finds what that does.
    """

    def __init__(self, count: Callable[[BackupTaskState], BackupCount] | None = None) -> None:
        self._count = count
        self.states: list[BackupTaskState] = []
        self._ends: list[Event] = []
        self._all = False

    def __call__(self, state: BackupTaskState) -> BackupCount:
        end = Event()
        self.states.append(state)
        self._ends.append(end)
        if not self._all:
            wait_for_the_test(end, "the count of the pages")
        if self._count is not None:
            return self._count(state)
        return made_up_backup_count(state, pages=100 + len(state.marked))

    def finish(self, number: int) -> None:
        self._ends[number].set()

    def finish_all(self) -> None:
        """Let all counts end, and later ones at once."""
        self._all = True
        for end in self._ends:
            end.set()


class HeldFolderCheck:
    """A look at the save folder that takes until the test lets it end.

    With ``only``, looking at any other folder takes no time.
    """

    def __init__(self, only: Path | None = None) -> None:
        self.end = Event()
        self._only = only

    def __call__(self, folder: Path) -> TaskIssue | None:
        if self._only in (None, folder):
            wait_for_the_test(self.end, "the look at the save folder")
        return check_save_folder(folder)


class BackupHost(Host):
    """The desk. It keeps what New backup asks of the app."""

    def __init__(self) -> None:
        super().__init__()
        self.tasks = TaskModels.fresh(SettingsTaskState.from_current(DEFAULT_CONFIG_PATH))
        self.reviews = 0
        self.asked_for_help = 0

    @on(TaskScreen.RunAsked)
    def note_review(self, message: TaskScreen.RunAsked) -> None:
        # The app would open the last look. These tests stay on New backup.
        message.prevent_default()
        self.reviews += 1

    @on(TaskScreen.HelpAsked)
    def note_help(self, message: TaskScreen.HelpAsked) -> None:
        message.prevent_default()
        self.asked_for_help += 1


class Elsewhere(DeskScreen[None]):
    """Another screen, to go to and come back from."""

    BINDINGS = [("escape", "dismiss", "back")]

    def compose(self) -> ComposeResult:
        yield Label("Another place")


class NewBackup(OpenDialog):
    """New backup on screen."""

    host: BackupHost

    @property
    def state(self) -> BackupTaskState:
        """What the app would back up now."""
        return self.host.tasks.backup

    @property
    def marked(self) -> set[str]:
        return {path.name for path in self.state.marked}

    async def light(self, name: str) -> None:
        """Go down the list to a file or folder. It has to be there."""
        await self.press("home")
        for _ in range(50):
            if self.lit == name:
                return
            await self.press("down")
        raise AssertionError(f"{name!r} is not in the list. Screen:\n{self.desk.text}")

    async def mark(self, *names: str) -> None:
        """Mark files and folders, or take their marks away, and wait for it."""
        for name in names:
            before = self.state.marked
            await self.light(name)
            await self.press("space")
            await self.desk.until(
                lambda before=before: self.state.marked != before, f"the mark of {name!r}"
            )

    async def click_again(self, words: str) -> None:
        """Click on the loud button once more. Just after a click it takes no other one."""
        button = self.host.screen.query_one(LoudButton)
        await self.desk.until(lambda: not button.has_class("-active"), "the button to come up")
        await self.click(words)

    async def wait_for_counts_at_work(self, number: int) -> None:
        """Wait until so many counts are not over yet. One for old files is over when its answer
        has come, whatever the desk does with that."""
        await self.desk.until(
            lambda: (
                sum(
                    worker.group == "count" and not worker.is_finished
                    for worker in self.host.workers
                )
                == number
            ),
            f"{number} counts at work",
        )

    async def go_to(self, screen: DeskScreen[None]) -> None:
        self.host.call_later(self.host.push_screen, screen)
        await self.desk.until(lambda: self.host.screen is screen, "the other screen")

    def line_with(self, words: str) -> str:
        """The first line on screen with these words in it."""
        return next((line for line in self.desk.text.splitlines() if words in line), "")


@asynccontextmanager
async def open_new_backup(
    folder: Path,
    *,
    marked: Iterable[Path] = (),
    save_in: Path | None = None,
    keep_paths_from: Path | None = None,
    count: Callable[[BackupTaskState], BackupCount] | None = made_up_backup_count,
    check_folder: Callable[[Path], TaskIssue | None] = check_save_folder,
    open_pdfs: Callable[[tuple[Path, ...]], None] | None = None,
    size: tuple[int, int] = (120, 36),
) -> AsyncIterator[NewBackup]:
    """Start the desk in ``folder`` and open New backup.

    Without a ``count`` the screen counts as it does for a user.
    """
    host = BackupHost()
    for path in marked:
        host.tasks.backup.mark(path)
    host.tasks.backup.output_dir = save_in
    host.tasks.backup.set_base_dir(keep_paths_from)
    more: dict[str, Any] = {"count": count, "open_pdfs": open_pdfs}
    more = {name: act for name, act in more.items() if act is not None}
    with (
        chdir(folder),
        TemporaryDirectory() as cache,
        # Samples are kept there. Without this it is the cache of whoever runs the tests.
        mock.patch("ethernity.app.desk.backup.user_cache_dir_path", return_value=Path(cache)),
    ):
        async with open_desk(host, size=size) as desk:
            opened = NewBackup(desk, host)
            screen = Backup(host.task_states, check_folder=check_folder, **more)
            host.call_later(host.push_screen, screen, opened.answers.append)
            await desk.until(lambda: host.screen is screen, "New backup")
            await desk.until(lambda: opened.lit is not None, "the files")
            yield opened


__all__ = [
    "BackupHost",
    "Desk",
    "Elsewhere",
    "HeldBackupCount",
    "HeldFolderCheck",
    "NewBackup",
    "count_backup",
    "on_the_desk",
    "open_new_backup",
    "made_up_backup_count",
]
