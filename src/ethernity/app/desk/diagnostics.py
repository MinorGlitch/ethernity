"""Backup diagnostics: what the new backup will hold, for whoever looks for a mistake in it."""

from __future__ import annotations

from functools import partial

from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.reactive import reactive
from textual.widgets import Label

from ethernity.app.desk.dialogs import DeskScreen, Masthead
from ethernity.app.desk.key_row import KeyRow
from ethernity.core.execution_control import ExecutionControl
from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.backup_debug import blocks_without_secrets
from ethernity.tasks.models import TaskDiagnosticBlock
from ethernity.tasks.settings import SettingsTaskState
from ethernity.tasks.shown_text import shown_lines

_SCROLL = Binding.Group("scroll", compact=True)


def can_look_inside(backup: BackupTaskState, settings: SettingsTaskState) -> bool:
    """Whether the settings allow it and there is something to look at. This reads no file."""

    return settings.setting_value("ui_show_internals") is True and backup.diagnostics_available()


def _look_inside(backup: BackupTaskState) -> tuple[TaskDiagnosticBlock, ...]:
    """Read the files, and keep what holds no secret."""

    return blocks_without_secrets(backup.diagnostics())


class ReadingPage(VerticalScroll):
    """A long text. The bottom line names the keys that move it."""

    BINDINGS = [
        Binding("up", "scroll_up", "up", group=_SCROLL),
        Binding("down", "scroll_down", "down", group=_SCROLL),
    ]


class DiagnosticText(ReadingPage):
    """The blocks, one below the other."""

    blocks: reactive[tuple[TaskDiagnosticBlock, ...] | None] = reactive(None, recompose=True)

    def compose(self) -> ComposeResult:
        if self.blocks is None:
            yield Label("Reading the files…", classes="note")
            return
        for block in self.blocks:
            yield Label(block.title, classes="heading", markup=False)
            yield Label(shown_lines(block.content), classes="block", markup=False)


class Diagnostics(DeskScreen[None]):
    """What a new backup of these files would hold. It writes nothing and shows no secret.

    The files are read once, for a copy of the task as it was when this opened.
    """

    CSS_PATH = "settings.tcss"
    AUTO_FOCUS = "DiagnosticText"
    BINDINGS = [Binding("escape", "dismiss", "back", key_display="esc")]

    blocks: reactive[tuple[TaskDiagnosticBlock, ...] | None] = reactive(None)

    def __init__(self, backup: BackupTaskState) -> None:
        super().__init__()
        self._backup = backup.model_copy(deep=True)

    def compose(self) -> ComposeResult:
        yield Masthead("Backup diagnostics")
        yield DiagnosticText(classes="page").data_bind(Diagnostics.blocks)
        yield KeyRow()

    def on_mount(self) -> None:
        self.read_files()

    @work(exclusive=True, description="Look into the new backup")
    async def read_files(self) -> None:
        self.blocks = await ExecutionControl().run_in_thread(partial(_look_inside, self._backup))


__all__ = ["Diagnostics", "ReadingPage", "can_look_inside"]
