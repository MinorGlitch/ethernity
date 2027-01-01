"""Settings: what every task starts with. A change is saved at once."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from dataclasses import replace
from functools import partial
from pathlib import Path

from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.command import DiscoveryHit, Hit, Hits, Provider
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.reactive import reactive
from textual.widgets import Input, Label

from ethernity.app.desk.palettes import TERMINAL_CAN_BE_ASKED
from ethernity.app.desk.preferences import (
    SETTINGS,
    SavedSettings,
    SettingsFile,
    SettingsTaskState,
    read_settings_file,
)
from ethernity.app.desk.printing.drawing import backup_drawing
from ethernity.app.desk.printing.page_plan import document_rows, documents_to_make
from ethernity.app.desk.shown_text import shown_text
from ethernity.app.desk.task_types import TaskModels
from ethernity.app.desk.widgets.choices import CANNOT_STEP, ChoiceRow
from ethernity.app.desk.widgets.controls import DetailedValueList, ValueRow
from ethernity.app.desk.widgets.dialogs import (
    NO_CODES,
    Confirm,
    DeskDialog,
    Masthead,
    RefusalLine,
    TaskScreen,
)
from ethernity.app.desk.widgets.key_row import KeyRow
from ethernity.app.desk.widgets.parts import Words
from ethernity.app.desk.widgets.picker import Picker
from ethernity.app.desk.widgets.print_preview import PrintPreview
from ethernity.app.output_paths import open_folder
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.defaults import request_from_saved_defaults
from ethernity.jobs.shared.file_summary import display_path
from ethernity.jobs.shared.issues import JobIssue

_SHOW_FILE = ChoiceRow(
    key="show_file",
    label="Show the file",
    value="open folder",
    kind="pick",
    changed=False,
    can_go_down=False,
    can_go_up=False,
)
_PUT_BACK = replace(
    _SHOW_FILE, key="everything_back", label="Put everything back", hint="Asks first"
)
_NOTHING_TO_PUT_BACK = replace(_PUT_BACK, value="nothing changed", hint=None, kind="step")
_USUAL_STATE = "saved as you change them"


def _tell(app: App[object], words: str) -> None:
    """Say it on whichever screen is on top. Settings itself may have been left by then."""

    app.notify(shown_text(words), severity="warning", markup=False)


class SettingsList(DetailedValueList):
    """The settings. A number can be typed too."""

    BINDINGS = [
        Binding("enter", "type_number", "type a number", key_display="enter"),
        Binding("enter", "select_cursor", "choose", key_display="enter"),
    ]

    class NumberAsked(Message):
        """The user wants to type a number for a setting."""

        def __init__(self, choice: ChoiceRow) -> None:
            super().__init__()
            self.choice = choice

    class AllAsked(Message):
        """Whatever the user did here before has arrived."""

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "type_number":
            return self._lit_number() is not None
        return super().check_action(action, parameters)

    def action_type_number(self) -> None:
        if (choice := self._lit_number()) is not None:
            self.post_message(self.NumberAsked(choice))

    def tell_when_all_is_asked(self) -> None:
        # A change goes from its row to the list to the screen, and this must not overtake it.
        (self.highlighted_child or self).post_message(self.AllAsked())

    def _lit_number(self) -> ChoiceRow | None:
        row = self.highlighted_child
        if (
            isinstance(row, ValueRow)
            and (setting := SETTINGS.get(row.choice.key))
            and setting.numbers
        ):
            return row.choice
        return None


class NumberInput(Input):
    BINDINGS = [Binding("enter", "submit", "take it", key_display="enter")]


class NumberDialog(DeskDialog[None]):
    """Ask for a number. ``store`` takes it, or says why it can't. Then it stays to be mended."""

    AUTO_FOCUS = "NumberInput"
    BINDINGS = [Binding("escape", "dismiss", "close", key_display="esc")]

    typed: reactive[str] = reactive("")
    refusal: reactive[str] = reactive("")

    def __init__(
        self, question: str, limits: str, *, now: str, store: Callable[[str], JobIssue | None]
    ) -> None:
        super().__init__()
        self.question = question
        self.limits = limits
        self.now = now
        self._store = store
        self.set_reactive(NumberDialog.typed, now)

    @property
    def just_typed(self) -> str:
        return "" if self.typed in ("", self.now) else "a number"

    def compose(self) -> ComposeResult:
        with Vertical(classes="box"):
            yield Label(self.question, classes="ask")
            yield Label(self.limits, classes="reason")
            yield NumberInput(self.now, restrict=NO_CODES)
            yield RefusalLine().data_bind(words=NumberDialog.refusal)
            yield KeyRow()

    @on(Input.Changed)
    def note_typed(self, event: Input.Changed) -> None:
        self.typed = event.value
        self.refusal = ""

    @on(Input.Submitted)
    def take(self, event: Input.Submitted) -> None:
        if (issue := self._store(event.value)) is None:
            self.dismiss()
        else:
            again = issue.message == self.limits
            self.refusal = "This is not such a number." if again else issue.message


class SettingsCommands(Provider):
    """Keep groups in screen order and include changes loaded while the palette is open."""

    async def discover(self) -> AsyncIterator[DiscoveryHit]:
        screen = self.screen
        if not isinstance(screen, Settings) or screen.settings is None:
            return
        groups = screen.settings.changed_groups()
        for group in groups:
            yield DiscoveryHit(
                f"Put back: {group}",
                partial(screen.put_group_back, group),
                help="These settings go back to how they were at first",
            )
        if groups:
            yield DiscoveryHit(
                "Put everything back", screen.action_put_everything_back, help="Asks first"
            )
        # The palette reads both texts as markup, so the path itself must not be in them.
        yield DiscoveryHit(
            "Copy the path of the settings file",
            screen.action_copy_path,
            help="It goes to the clipboard",
        )
        yield DiscoveryHit(
            "Show the settings file", screen.action_show_file, help="Opens its folder"
        )

    async def search(self, query: str) -> Hits:
        matcher = self.matcher(query)
        async for command in self.discover():
            if command.text and (score := matcher.match(command.text)) > 0:
                yield Hit(
                    score, matcher.highlight(command.text), command.command, help=command.help
                )


class Settings(TaskScreen):
    """The settings that every task starts with.

    They are read from the file when this opens. It may have been changed elsewhere, or have a
    mistake, and then the app has the built-in settings while the good values are in the file.
    After each change the app gets a copy, first as unsaved, and once more when it is in the file.
    """

    CSS_PATH = "styles/settings.tcss"
    AUTO_FOCUS = "SettingsList"
    COMMANDS = {SettingsCommands}
    HORIZONTAL_BREAKPOINTS = [(0, "-usual"), (150, "-wide")]
    BINDINGS = [
        Binding("tab", "app.focus_next", "next"),
        Binding("b", "put_wrong_values_back", "put the wrong value back"),
        Binding("s", "save_again", "save again"),
        Binding("escape", "leave", "home", key_display="esc"),
        Binding("question_mark", "help", "help", key_display="?"),
    ]

    # None until the file is read.
    settings: reactive[SettingsTaskState | None] = reactive(None, bindings=True)
    problem: reactive[str] = reactive("")
    state_words: reactive[str] = reactive(_USUAL_STATE)
    rows: reactive[tuple[ChoiceRow | str, ...]] = reactive(())

    def __init__(self, tasks: TaskModels, apply: Callable[[SettingsTaskState], None]) -> None:
        super().__init__(tasks)
        self._apply = apply
        self._preview = PrintPreview(compact=True)

    def compose(self) -> ComposeResult:
        yield Masthead("Settings")
        path = shown_text(display_path(self.tasks.settings.file_path, max_chars=110))
        yield Label(path, classes="where", markup=False)
        with Horizontal(classes="panels"):
            with Vertical(classes="slab"):
                with Horizontal(classes="slab-head"):
                    yield Label("Settings", classes="slab-title")
                    yield Words(classes="slab-fact").data_bind(words=Settings.state_words)
                yield Words(classes="problem").data_bind(words=Settings.problem)
                yield SettingsList().data_bind(Settings.rows)
            yield self._preview
        yield KeyRow()

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "put_wrong_values_back":
            return self.settings is not None and bool(self.settings.errors())
        if action == "save_again":
            return self.settings is not None and self.settings.save_pending and bool(self.problem)
        return super().check_action(action, parameters)

    def action_leave(self) -> None:
        self.query_one(SettingsList).tell_when_all_is_asked()

    @on(SettingsList.AllAsked)
    def leave(self) -> None:
        self.dismiss()

    # The file

    def on_mount(self) -> None:
        self.read_file(self.tasks.settings.config_path)

    @work(group="read", exclusive=True, description="Read the settings file")
    async def read_file(self, path: Path | None) -> None:
        read = partial(
            read_settings_file,
            path,
            in_terminal=not self.app.is_web,
            terminal_theme=TERMINAL_CAN_BE_ASKED,
        )
        self._take_file(await asyncio.to_thread(read))

    def _take_file(self, file: SettingsFile) -> None:
        # Only the file has them all: the user's own themes are not looked for before.
        options = {"options": file.settings.options}
        if self.settings is not None:
            # The last save ended during the read, and what it told is newer than ``file``.
            self.settings = self.settings.model_copy(update=options)
            return
        known = self.tasks.settings
        if known.save_pending:
            # An earlier change could not be saved. It still counts.
            self.settings = known.model_copy(deep=True, update=options)
            self._show_state("These settings are not saved yet.")
            return
        self.settings = file.settings
        if file.problem is not None:
            self._show_state(file.problem.message)
        elif file.settings.values != known.values:
            self._apply(file.settings)

    def _save(self, settings: SettingsTaskState) -> None:
        pending = settings.not_saved_yet()
        self.settings = pending
        self._apply(pending)

    def show_saved(self, saved: SavedSettings) -> None:
        self.settings = saved.settings
        self._show_state("" if saved.problem is None else saved.problem.message)

    def _show_state(self, problem: str) -> None:
        self.problem = problem
        if self.settings is not None and self.settings.errors():
            self.state_words = "can't be saved"
        else:
            self.state_words = "not saved" if problem else "saved"
        self.refresh_bindings()

    def action_save_again(self) -> None:
        if self.settings is not None:
            self._save(self.settings)

    # Changes

    def _change(
        self, change: Callable[[SettingsTaskState], SettingsTaskState | JobIssue]
    ) -> JobIssue | None:
        """Change the settings and save them, or say why not."""

        if self.settings is None:
            return None
        changed = change(self.settings)
        if isinstance(changed, SettingsTaskState):
            self._save(changed)
            return None
        return changed

    def _change_or_tell(
        self, change: Callable[[SettingsTaskState], SettingsTaskState | JobIssue]
    ) -> None:
        issue = self._change(change)
        if issue is None or issue is CANNOT_STEP:
            return
        wrong = self.settings is not None and self.settings.errors()
        _tell(self.app, "Put the wrong value back first. b does that." if wrong else issue.message)

    @on(ValueRow.Changed)
    def step(self, event: ValueRow.Changed) -> None:
        key, step = event.choice.key, event.step
        self._change_or_tell(lambda settings: settings.stepped(key, step))

    @on(PrintPreview.Step)
    def step_design(self, event: PrintPreview.Step) -> None:
        step = event.step
        self._change_or_tell(lambda settings: settings.stepped("render_style", step))

    @on(SettingsList.NumberAsked)
    def ask_for_number(self, event: SettingsList.NumberAsked) -> None:
        if self.settings is None:
            return
        key = event.choice.key

        def store(typed: str) -> JobIssue | None:
            return self._change(lambda settings: settings.with_number(key, typed))

        self.ask(
            NumberDialog(
                event.choice.label,
                self.settings.number_words(key),
                now=self.settings.edit_value(key),
                store=store,
            )
        )

    @on(ValueRow.Picked)
    def pick(self, event: ValueRow.Picked) -> None:
        key = event.choice.key
        if key == "everything_back":
            self.action_put_everything_back()
        elif key == "show_file":
            self.action_show_file()
        elif self.settings is not None and (setting := SETTINGS.get(key)) and setting.folder:
            question, words = setting.folder
            picker = Picker(
                question,
                takes="folders",
                chosen=self.settings.path_value(key),
                nothing=words[0].upper() + words[1:],
            )
            self.ask(picker, partial(self._take_folder, key))

    def _take_folder(self, key: str, paths: tuple[Path, ...] | None) -> None:
        if paths is not None:
            folder = paths[0] if paths else None
            self._change_or_tell(lambda settings: settings.with_folder(key, folder))

    def action_put_wrong_values_back(self) -> None:
        self._change_or_tell(SettingsTaskState.with_wrong_values_back)

    def action_put_everything_back(self) -> None:
        self.ask(
            Confirm(
                "Put every setting back?",
                "All of them go back to how they were when Ethernity was new. "
                "That is saved at once.",
                yes="Put back",
                no="Keep them",
            ),
            self._put_everything_back,
        )

    def _put_everything_back(self, sure: bool | None) -> None:
        if sure:
            self._change_or_tell(SettingsTaskState.with_everything_back)

    def put_group_back(self, group: str) -> None:
        self._change_or_tell(lambda settings: settings.with_group_back(group))

    # Commands

    def action_copy_path(self) -> None:
        self.app.copy_to_clipboard(str(self.tasks.settings.file_path))
        # Whether the terminal took it is not known.
        self.notify("Sent to the clipboard.")

    def action_show_file(self) -> None:
        self.open_folder_of_file(self.tasks.settings.file_path.parent)

    @work(thread=True, group="folder", description="Open the folder of the settings file")
    def open_folder_of_file(self, folder: Path) -> None:
        """The thread goes on when this screen closes, so the app is told what went wrong."""

        app = self.app
        try:
            open_folder(folder)
        except (OSError, RuntimeError, ValueError):
            _tell(app, "The folder can't be opened.")

    # What is on screen

    def watch_settings(self, settings: SettingsTaskState | None) -> None:
        if settings is None:
            return
        count = settings.changed_count()
        self.rows = (
            *settings.choice_rows(),
            "",
            "The settings file",
            _SHOW_FILE,
            replace(_PUT_BACK, value=f"{count} changed") if count else _NOTHING_TO_PUT_BACK,
        )

        # Show a new backup with these defaults. If the file is invalid, use the app's defaults.
        if settings.errors():
            settings = self.tasks.settings
        backup = request_from_saved_defaults(
            BackupRequest, {}, settings.values, settings.config_path
        )
        plan = documents_to_make(backup)
        self._preview.show_plan(
            document_rows(plan),
            plan.documents,
            backup_drawing(backup, label="title"),
        )


__all__ = ["Settings"]
