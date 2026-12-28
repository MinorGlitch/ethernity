"""Settings: what every task starts with. A change is saved at once."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from functools import partial
from pathlib import Path
from threading import Lock

from textual import on, work
from textual.app import App, ComposeResult, SystemCommand
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.reactive import reactive
from textual.widgets import Footer, Input, Label, ListView

from ethernity.app.desk.commands import ScreenCommands
from ethernity.app.desk.controls import DetailedValueList, DocumentItem, DocumentList, ValueRow
from ethernity.app.desk.dialogs import (
    NO_CODES,
    Confirm,
    DeskDialog,
    Masthead,
    RefusalLine,
    TaskScreen,
)
from ethernity.app.desk.parts import Words
from ethernity.app.desk.picker import Picker
from ethernity.app.desk.pictures import Document, PageView
from ethernity.app.output_paths import open_folder
from ethernity.page_sizes import paper_size_display_name
from ethernity.render.types import ShardPosition
from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.choices import CANNOT_STEP, ChoiceRow
from ethernity.tasks.file_summary import display_path
from ethernity.tasks.models import DocumentKind, TaskIssue
from ethernity.tasks.page_plan import DocumentRow, document_rows, documents_to_make
from ethernity.tasks.page_sketch import PrintedDocument, page_sketch
from ethernity.tasks.palettes import TERMINAL_CAN_BE_ASKED
from ethernity.tasks.saved_defaults import state_from_saved_defaults
from ethernity.tasks.settings import (
    PICKED_SETTINGS,
    TYPED_SETTINGS,
    SavedSettings,
    SettingsFile,
    SettingsTaskState,
    read_settings_file,
    save_settings,
)
from ethernity.tasks.shown_text import shown_text
from ethernity.tasks.task_types import TaskKey, TaskState, require_state

_FOLDER_QUESTIONS = {
    "backup_output_dir": "Save new backups in",
    "recover_output": "Restore to",
    "backup_base_dir": "Keep the paths of a backup from",
    "add_files_base_dir": "Keep the paths of an update from",
}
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


class SettingsSaves:
    """The saves of one app. They go on when the screen that began them is left.

    ``one_at_a_time`` keeps two of them from ending in the wrong order. The rest is only changed
    on the UI thread. ``last`` is what was asked for last, on whichever screen. It is set before
    that save begins, and what became of an earlier one no longer counts. ``screen`` is the
    Settings screen that is open now, or None. It is told how the last save ended, also under a
    dialog.
    """

    def __init__(self) -> None:
        self.one_at_a_time = Lock()
        self.last: SettingsTaskState | None = None
        self.screen: Settings | None = None

    def write(self, app: App[object], asked: SettingsTaskState) -> None:
        """Save ``asked`` if it is still what was asked for last. Call it from a thread."""

        with self.one_at_a_time:
            if asked is not self.last:
                return
            saved = save_settings(asked)
        # Not as a message: a screen takes none once it is left.
        app.call_from_thread(self._take_saved, app, asked, saved)

    def _take_saved(self, app: App[object], asked: SettingsTaskState, saved: SavedSettings) -> None:
        """Tell how saving ``asked`` went, also when the screen was left meanwhile.

        A later change is unsaved until its own save ends, whatever became of this one.
        """

        for note in saved.notes:
            _tell(app, note)
        if asked is not self.last:
            return
        if saved.problem is None:
            app.post_message(TaskScreen.SettingsChanged(saved.settings.model_copy(deep=True)))
        # The user may have left, and may be back in Settings by now.
        if self.screen is not None and self.screen.is_running:
            self.screen.show_saved(saved)
        elif saved.problem is not None:
            _tell(app, saved.problem.message)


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
        if isinstance(row, ValueRow) and row.choice.key in TYPED_SETTINGS:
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
        self, question: str, limits: str, *, now: str, store: Callable[[str], TaskIssue | None]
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
            yield Footer(show_command_palette=False)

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


class Settings(TaskScreen):
    """The settings that every task starts with.

    They are read from the file when this opens. It may have been changed elsewhere, or have a
    mistake, and then the app has the built-in settings while the good values are in the file.
    After each change the app gets a copy, first as unsaved, and once more when it is in the file.
    """

    CSS_PATH = "settings.tcss"
    AUTO_FOCUS = "SettingsList"
    COMMANDS = {ScreenCommands}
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

    design_words: reactive[str] = reactive("")
    documents: reactive[tuple[DocumentRow, ...]] = reactive(())
    lit_document: reactive[DocumentKind] = reactive[DocumentKind]("backup", init=False)
    page: reactive[Document | None] = reactive(None)

    def __init__(
        self, read_states: Callable[[], Mapping[TaskKey, TaskState]], saves: SettingsSaves
    ) -> None:
        super().__init__(read_states)
        self.saves = saves

    @property
    def app_settings(self) -> SettingsTaskState:
        return require_state(self.read_states()["settings"], SettingsTaskState)

    def compose(self) -> ComposeResult:
        yield Masthead("Settings")
        path = shown_text(display_path(self.app_settings.file_path, max_chars=110))
        yield Label(path, classes="where", markup=False)
        with Horizontal(classes="panels"):
            with Vertical(classes="slab"):
                with Horizontal(classes="slab-head"):
                    yield Label("Settings", classes="slab-title")
                    yield Words(classes="slab-fact").data_bind(words=Settings.state_words)
                yield Words(classes="problem").data_bind(words=Settings.problem)
                yield SettingsList().data_bind(Settings.rows)
            with Vertical(classes="slab prints"):
                with Horizontal(classes="slab-head"):
                    yield Label("Prints", classes="slab-title")
                    yield Words(classes="slab-fact").data_bind(words=Settings.design_words)
                yield PageView().data_bind(document=Settings.page)
                yield DocumentList().data_bind(Settings.documents)
        yield Footer(show_command_palette=False)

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
        # Closing takes a moment, and a save that fails during it has to be told on Home.
        self.saves.screen = None
        self.dismiss()

    # The file

    def on_mount(self) -> None:
        # Before the read begins, so that no save ends unnoticed during it.
        self.saves.screen = self
        self.read_file(self.app_settings.config_path)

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
        known = self.app_settings
        if known.save_pending:
            # An earlier change could not be saved. It still counts.
            self.settings = known.model_copy(deep=True, update=options)
            self._show_state("These settings are not saved yet.")
            return
        self.settings = file.settings
        if file.problem is not None:
            self._show_state(file.problem.message)
        elif file.settings.values != known.values:
            self._tell_app(file.settings)

    def _tell_app(self, settings: SettingsTaskState) -> None:
        # Straight to the app, the way the end of a save is told. On the way up from this screen
        # the word of a save that began came after the word that it had ended, when it ended
        # fast, and the app took saved settings for unsaved.
        self.app.post_message(TaskScreen.SettingsChanged(settings.model_copy(deep=True)))

    def _save(self, settings: SettingsTaskState) -> None:
        asked = settings.not_saved_yet()
        self.saves.last = asked
        self.settings = asked
        self._tell_app(asked)
        self.write_file(asked)

    @work(thread=True, group="save", description="Save the settings")
    def write_file(self, asked: SettingsTaskState) -> None:
        """Save what was asked for last. It goes on when the screen is left."""

        self.saves.write(self.app, asked)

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
        self, change: Callable[[SettingsTaskState], SettingsTaskState | TaskIssue]
    ) -> TaskIssue | None:
        """Change the settings and save them, or say why not."""

        if self.settings is None:
            return None
        changed = change(self.settings)
        if isinstance(changed, SettingsTaskState):
            self._save(changed)
            return None
        return changed

    def _change_or_tell(
        self, change: Callable[[SettingsTaskState], SettingsTaskState | TaskIssue]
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

    @on(DocumentList.DesignStepped)
    def step_design(self, event: DocumentList.DesignStepped) -> None:
        step = event.step
        self._change_or_tell(lambda settings: settings.stepped("render_style", step))

    @on(SettingsList.NumberAsked)
    def ask_for_number(self, event: SettingsList.NumberAsked) -> None:
        if self.settings is None:
            return
        key = event.choice.key

        def store(typed: str) -> TaskIssue | None:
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
        elif key in PICKED_SETTINGS and self.settings is not None:
            words = self.settings.folder_words(key)
            picker = Picker(
                _FOLDER_QUESTIONS[key],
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

    def commands(self) -> Iterable[SystemCommand]:
        if self.settings is None:
            return
        for group in self.settings.changed_groups():
            yield SystemCommand(
                f"Put back: {group}",
                "These settings go back to how they were at first",
                partial(self.put_group_back, group),
            )
        if self.settings.changed_groups():
            yield SystemCommand(
                "Put everything back", "Asks first", self.action_put_everything_back
            )
        # The palette reads both texts as markup, so the path itself must not be in them.
        yield SystemCommand(
            "Copy the path of the settings file", "It goes to the clipboard", self.action_copy_path
        )
        yield SystemCommand("Show the settings file", "Opens its folder", self.action_show_file)

    def action_copy_path(self) -> None:
        self.app.copy_to_clipboard(str(self.app_settings.file_path))
        # Whether the terminal took it is not known.
        self.notify("Sent to the clipboard.")

    def action_show_file(self) -> None:
        self.open_folder_of_file(self.app_settings.file_path.parent)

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
        self._show_prints()

    @property
    def printing(self) -> BackupTaskState:
        """A new backup with these settings. While one is wrong, the app has settings that work."""

        settings = self.settings
        if settings is None or settings.errors():
            settings = self.app_settings
        return state_from_saved_defaults(BackupTaskState, {}, settings)

    def _show_prints(self) -> None:
        backup = self.printing
        paper = paper_size_display_name(backup.paper_size)
        self.design_words = f"{backup.design.title()} {paper}"
        self.documents = document_rows(documents_to_make(backup))
        self._show_page(backup)

    @on(ListView.Highlighted)
    def look_at_document(self, event: ListView.Highlighted) -> None:
        if isinstance(event.item, DocumentItem):
            self.lit_document = event.item.document.kind

    def watch_lit_document(self) -> None:
        self._show_page(self.printing)

    def _show_page(self, backup: BackupTaskState) -> None:
        kinds = {document.kind for document in documents_to_make(backup).documents}
        kind = self.lit_document if self.lit_document in kinds else "backup"
        facts = backup.facts()
        quorum = {"sheet": facts.recovery, "signing_sheet": facts.signing_recovery}.get(kind)
        sheet = None
        if quorum is not None:
            sheet = ShardPosition(index=1, total=quorum.total, threshold=quorum.required)
        self.draw_page(backup.design, backup.paper_size, PrintedDocument(kind, sheet=sheet))

    @work(group="page", exclusive=True, description="Read how a page looks")
    async def draw_page(self, design: str, paper_size: str, printed: PrintedDocument) -> None:
        page = await asyncio.to_thread(page_sketch, design, paper_size, printed)
        self.page = Document(kind=printed.kind, page=page, name=page.title, pages=None)


__all__ = ["Settings", "SettingsSaves"]
