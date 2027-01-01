"""The desk in a process of its own, in the middle of a write that ends when the test says so.

``python desk_terminal_write_app.py <folder> <rendering | saving | idle>``. It backs up
``input.txt`` of the folder to its ``out``, on the usual screens. It makes the file ``started``
when it writes, and waits for the file ``release``. When it was told to end, it makes the file
``ending``, and before that ``told-by-signal`` or ``told-by-server``. The server of the browser
mode tells it only when it has stopped itself, and then waits for it.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from threading import Event
from unittest import mock

from textual import events, on
from textual.widgets import Button, Tree

from ethernity.app.bootstrap import run_app
from ethernity.app.desk.app import DeskApp
from ethernity.app.desk.home import Home
from ethernity.app.desk.screens.backup import Backup
from ethernity.app.desk.screens.run import Answer
from ethernity.app.desktop_session import DesktopShutdownRequested
from ethernity.core.execution_control import begin_final_write
from ethernity.jobs.backup import service
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.shared.backup_facts import BackupResult
from ethernity.jobs.shared.documents import CreatedDocument
from ethernity.jobs.shared.events import Phase, report
from ethernity.publication import (
    create_sibling_staging_dir,
    discard_staging_directory,
    promote_staged_directory,
)

# Outlast the parent's shutdown deadline, even when it waits for two signals.
_LOOKS_AGAIN_AFTER, _LONGEST_WAIT = 0.02, 120.0


def staged_backup(_request: BackupRequest) -> BackupResult:
    """Save one file, the way the real backup does."""
    place = DIRECTORY / "out" / "backup-test"
    staging = create_sibling_staging_dir(place)
    try:
        (staging / "sheet.pdf").write_text("shard", encoding="utf-8")
        if PHASE == "saving":
            begin_final_write()
        _wait_for_release()
        promote_staged_directory(staging, place)
    finally:
        # A saved backup has moved away from here, so there is nothing left to remove.
        discard_staging_directory(staging)
    sheet = place / "sheet.pdf"
    return mock.Mock(
        spec=BackupResult,
        qr_path=sheet,
        output_paths=(sheet,),
        documents=(CreatedDocument(sheet, "sheet", 1),),
        recovery_check_paths=(sheet,),
        doc_hash=None,
    )


def _wait_for_release() -> None:
    (DIRECTORY / "started").touch()
    release, never = DIRECTORY / "release", Event()
    for _ in range(int(_LONGEST_WAIT / _LOOKS_AGAIN_AFTER)):
        if release.exists():
            return
        # Each report redraws the screen and notices a cancelled run, as real work does.
        for phase in (Phase.RENDER, Phase.VERIFY):
            report(phase)
        never.wait(_LOOKS_AGAIN_AFTER)
    # The desk handles task errors and can then exit normally.
    (DIRECTORY / "write-timed-out").touch()
    raise TimeoutError("The test did not release the write")


class WriteDesk(DeskApp):
    """The desk. It goes from Home into the run by itself."""

    def __init__(self) -> None:
        super().__init__()
        self.tasks.backup = BackupRequest(
            input_paths=[DIRECTORY / "input.txt"], output_dir=DIRECTORY / "out"
        )

    def on_ready(self) -> None:
        if PHASE == "idle":
            (DIRECTORY / "started").touch()
        else:
            self.screen.post_message(Home.Opened("backup"))

    @on(DesktopShutdownRequested)
    def tell_the_test(self, event: DesktopShutdownRequested) -> None:
        # The server never asks to cancel the write.
        (DIRECTORY / ("told-by-signal" if event.cancel_write else "told-by-server")).touch()
        (DIRECTORY / "ending").touch()

    @on(Tree.NodeHighlighted)
    def review(self) -> None:
        if isinstance(self.screen, Backup):
            self.screen.action_review()

    @on(events.DescendantFocus)
    def start(self, event: events.DescendantFocus) -> None:
        if isinstance(event.widget, Answer) and event.widget.act == "create":
            # The button takes no press so soon. This is what a later one sends.
            self.screen.post_message(Button.Pressed(event.widget))


def seen_terminal() -> str:
    """What this process sees of its terminal. A test that fails tells it."""
    sizes = []
    for stream in (0, 1, 2):
        try:
            sizes.append("{} x {}".format(*os.get_terminal_size(stream)))
        except OSError as error:
            sizes.append(str(error))
    left = {name: os.environ.get(name) for name in ("COLUMNS", "LINES")}
    return f"its three streams have {', '.join(sizes)}, its environment has {left}"


def run_staged_write(app: WriteDesk) -> None:
    with mock.patch.object(service, "create_backup", staged_backup):
        run_app(app)


if __name__ == "__main__":
    DIRECTORY, PHASE = Path(sys.argv[1]), sys.argv[2]
    (DIRECTORY / "terminal").write_text(seen_terminal(), encoding="utf-8")
    run_staged_write(WriteDesk())
