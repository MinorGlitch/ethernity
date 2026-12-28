"""Replace the sheets of an opened backup on the desk: made-up pages, and a run without a core."""

from __future__ import annotations

import errno
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Event
from typing import Any
from unittest import mock

from ethernity.app.desk.replace_panel import ReplacePanel
from ethernity.app.desk.run_screen import RunScreen
from ethernity.tasks.backup_snapshot import BackupSource, OpenBackupSnapshot
from ethernity.tasks.models import (
    CreatedDocument,
    TaskExecutionResult,
    TaskValidation,
)
from ethernity.tasks.replace_recovery_docs import (
    CountedSheets,
    NewSheets,
    ReplaceRecoveryDocsTaskState,
    check_new_sheets_folder,
)
from ethernity.tasks.run_ending import RunEnding
from ethernity.workflows.shared.events import emit_finalizing, emit_phase
from tests.support.opened_backup import MadeUp, OpenedBackup, Pages, open_backup, open_snapshot
from tests.support.waiting import wait_for_the_test

NEW_SHARDS_FOLDER = "replacement-recovery-docs"


def made_up_shard_count(_state: ReplaceRecoveryDocsTaskState, sheets: NewSheets) -> CountedSheets:
    """What counting finds for the usual design, made up at once."""
    return CountedSheets(sheets.plan(1))


class HeldShardCount:
    """A count that ends only when the test says so."""

    def __init__(self) -> None:
        self.end = Event()

    def __call__(self, state: ReplaceRecoveryDocsTaskState, sheets: NewSheets) -> CountedSheets:
        wait_for_the_test(self.end, "the count")
        return made_up_shard_count(state, sheets)


def shards_saved_at_once(state: ReplaceRecoveryDocsTaskState) -> TaskExecutionResult:
    """A run that saves three files in no time. They are no PDFs, so nothing may open them."""
    assert state.output_dir is not None
    state.output_dir.mkdir()
    paths = tuple(state.output_dir / f"shard-{number}.pdf" for number in (1, 2, 3))
    for path in paths:
        path.write_bytes(b"a shard")
    return TaskExecutionResult(
        status="succeeded",
        message="made",
        output_paths=paths,
        documents=tuple(CreatedDocument(path=path, kind="sheet", pages=1) for path in paths),
    )


def shards_refused_at_the_end(state: ReplaceRecoveryDocsTaskState) -> TaskExecutionResult:
    """A run that gets as far as saving, where the disk refuses the folder."""
    emit_phase(phase="prepare", label="Raw label of the core")
    emit_finalizing()
    raise PermissionError(errno.EACCES, "Permission denied", str(state.output_dir))


class ReplaceDesk(OpenedBackup):
    """An opened backup with Replace sheets in front."""

    pages: Pages

    @property
    def state(self) -> ReplaceRecoveryDocsTaskState:
        return self.host.tasks.replace_recovery_docs

    @property
    def ending(self) -> RunEnding | None:
        screen = self.host.screen
        return screen.ending if isinstance(screen, RunScreen) else None

    async def last_look(self) -> None:
        """Go on to the last look, and wait until the run can be started or refused."""
        await self.wait_to_see("Review pages  r")
        await self.press("r")
        await self.wait_to_see("Go back", "enter go")

    async def options(self) -> None:
        await self.press("m")
        await self.wait_to_see("More options", "esc close")


class _Panel(ReplacePanel):
    """The panel with what the test gives it to look at the folder and to count."""

    options: dict[str, Any]

    def __init__(self, id: str) -> None:
        super().__init__(id, **self.options)


@asynccontextmanager
async def open_replace(
    folder: Path,
    *found: OpenBackupSnapshot,
    source: BackupSource | None = None,
    answered: bool = True,
    check_folder: Callable[[Path], Any] = check_new_sheets_folder,
    count: Callable[[ReplaceRecoveryDocsTaskState, NewSheets], CountedSheets] = made_up_shard_count,
    run: Callable[[ReplaceRecoveryDocsTaskState], TaskExecutionResult] = shards_saved_at_once,
    **options: Any,
) -> AsyncIterator[ReplaceDesk]:
    """Replace the sheets of a made-up backup that lies in ``folder``.

    ``answered`` says that no newer update was printed, which is asked first. ``run`` stands in for
    the core, which would find no pages.
    """

    given = {"check_folder": check_folder, "count": count}
    panel = type("Panel", (_Panel,), {"options": given})
    state, pages = ReplaceRecoveryDocsTaskState, Pages()
    with (
        mock.patch.object(state, "assess_source", lambda _state: pages.look()),
        mock.patch.object(state, "prepare_review", lambda _state: None, create=True),
        mock.patch.object(state, "validate_task", lambda _state: TaskValidation(sections=())),
        mock.patch.object(state, "execute", run),
    ):
        async with open_backup(
            folder,
            task="replace_recovery_docs",
            read=MadeUp(*found or (open_snapshot(),)),
            source=source or BackupSource("folder", (folder / "backup-8d44f129",)),
            panels={"replace_recovery_docs": panel},
            **options,
        ) as opened:
            desk = ReplaceDesk(opened.desk, opened.host)
            desk.screen, desk.pages = opened.screen, pages
            if answered:
                await desk.wait_to_see("Did you ever print")
                await desk.press("n")
                await desk.wait_to_see("You said")
            yield desk


__all__ = [
    "NEW_SHARDS_FOLDER",
    "HeldShardCount",
    "ReplaceDesk",
    "open_replace",
    "made_up_shard_count",
    "shards_refused_at_the_end",
    "shards_saved_at_once",
]
