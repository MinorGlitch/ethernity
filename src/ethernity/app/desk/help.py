"""Help. It opens from Home, or over a task and then goes back there."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import replace
from typing import Literal

from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.widgets import Footer, Markdown

from ethernity.app.desk.add_panel import AddPanel, NewFiles
from ethernity.app.desk.backup import Backup, KeyValues
from ethernity.app.desk.check_dialog import CheckDialog, TestList
from ethernity.app.desk.controls import DocumentList, FileTree, LoudButton, ValueList
from ethernity.app.desk.diagnostics import Diagnostics, ReadingPage
from ethernity.app.desk.dialogs import (
    AnswerButton,
    Confirm,
    DeskScreen,
    ErrorDetail,
    Masthead,
    OptionsDialog,
    PassphraseDialog,
    PassphraseInput,
    QuitDialog,
)
from ethernity.app.desk.fingerprint import FingerprintDialog, FingerprintInput
from ethernity.app.desk.home import HOME_TASKS, Home, TaskMenu
from ethernity.app.desk.kit import KindList, Kit
from ethernity.app.desk.open_desk import OpenDesk
from ethernity.app.desk.parts import (
    BackupDocuments,
    BackupFiles,
    FindInput,
    GoOnButton,
    PanelDocuments,
)
from ethernity.app.desk.paste import GuideText, PasteDialog
from ethernity.app.desk.picker import NameInput, NewFolderInput, PathInput, Picker
from ethernity.app.desk.rebuild_panel import RebuildPanel
from ethernity.app.desk.restore_panel import InsideFiles, RestorePanel
from ethernity.app.desk.run_screen import Answer, RunScreen, StepList
from ethernity.app.desk.settings import (
    NumberDialog,
    NumberInput,
    Settings,
    SettingsList,
)
from ethernity.app.desk.updates import LookDialog, NewsDialog, PanelButton, UpdateDialog
from ethernity.app.desk.versions_panel import VersionList
from ethernity.app.desk.ways import WayList
from ethernity.tasks.task_story import task_story
from ethernity.tasks.task_types import TaskKey
from ethernity.version import get_ethernity_version

_PAPERS = (
    ("Backup", "Your files, encrypted."),
    (
        "Update",
        "What changed since the original. Keep the original and the newest update. "
        "If an update has only the changes since the one before it, keep every update.",
    ),
    ("Recovery guide", "How to open the backup, and text to type if codes fail."),
    ("Recovery sheet", "A part of the key. Enough of them together open the backup."),
    ("Signing key sheet", "A part of the key that signs updates. It opens no backup."),
    ("Inventory", "A list of what was printed, to tick off."),
    ("Recovery kit", "A web page on paper that opens backups without this app."),
)
_BEFORE_STORING = (
    ("Print at 100%", "With 'fit to page' codes may not scan."),
    ("Test a page", "Scan a code from the paper before you put it away."),
    ("Keep the sheets apart", "Whoever has the pages and enough sheets can open the backup."),
    ("Note the fingerprint", "Kept in another place, it tells which backup is yours."),
)
_TROUBLES = (
    (
        "A sheet is lost",
        "While enough of them are left, they still open it. Replace sheets prints new ones.",
    ),
    ("A page won't scan", "Type its text from the recovery guide."),
    (
        "Someone has a sheet",
        "Make a new backup, then destroy the old pages. "
        "Replacing the sheets is not enough: the old ones still open the old pages.",
    ),
)

# Where the keys work, and who has them. What they do is told by the bindings themselves.
_PLACES: Sequence[tuple[str, Sequence[Sequence[BindingType]]]] = (
    ("Home", (TaskMenu.BINDINGS, Home.BINDINGS)),
    (
        "New backup",
        (
            FileTree.BINDINGS,
            BackupFiles.BINDINGS,
            FindInput.BINDINGS,
            KeyValues.BINDINGS,
            DocumentList.BINDINGS,
            BackupDocuments.BINDINGS,
            LoudButton.BINDINGS,
            GoOnButton.BINDINGS,
            Backup.BINDINGS,
        ),
    ),
    ("Recovery kit", (KindList.BINDINGS, Kit.BINDINGS)),
    ("An opened backup", (WayList.BINDINGS, VersionList.BINDINGS, OpenDesk.BINDINGS)),
    ("Restore", (InsideFiles.BINDINGS, RestorePanel.BINDINGS)),
    ("Add files", (NewFiles.BINDINGS, PanelDocuments.BINDINGS, AddPanel.BINDINGS)),
    ("Replace sheets", (PanelDocuments.BINDINGS,)),
    ("Rebuild", (PanelDocuments.BINDINGS, RebuildPanel.BINDINGS)),
    (
        "While it works, and the result",
        (Answer.BINDINGS, StepList.BINDINGS, RunScreen.BINDINGS),
    ),
    ("Testing the PDFs", (TestList.BINDINGS, CheckDialog.BINDINGS)),
    (
        "Choosing a file or folder",
        (
            FileTree.BINDINGS,
            Picker.BINDINGS,
            PathInput.BINDINGS,
            NewFolderInput.BINDINGS,
            NameInput.BINDINGS,
        ),
    ),
    (
        "Questions, and what you type",
        (
            AnswerButton.BINDINGS,
            PassphraseInput.BINDINGS,
            NumberInput.BINDINGS,
            FingerprintInput.BINDINGS,
            GuideText.BINDINGS,
            ErrorDetail.BINDINGS,
            PassphraseDialog.BINDINGS,
            NumberDialog.BINDINGS,
            FingerprintDialog.BINDINGS,
            PasteDialog.BINDINGS,
            OptionsDialog.BINDINGS,
            Confirm.BINDINGS,
            QuitDialog.BINDINGS,
        ),
    ),
    (
        "A new version",
        (PanelButton.BINDINGS, LookDialog.BINDINGS, UpdateDialog.BINDINGS, NewsDialog.BINDINGS),
    ),
    ("Help and diagnostics", (ReadingPage.BINDINGS, Diagnostics.BINDINGS)),
    ("Settings", (SettingsList.BINDINGS, Settings.BINDINGS)),
)


def _everywhere(app: App[object]) -> Sequence[Sequence[BindingType]]:
    """The keys of every list of values, of every task, and of the app."""

    tasks = [list(Binding.make_bindings(task.BINDINGS)) for task in (Backup, Kit, Settings)]
    told = [{(key.key, key.description) for key in keys} for keys in tasks]
    shared = [key for key in tasks[0] if all((key.key, key.description) in own for own in told)]
    return (
        ValueList.BINDINGS,
        shared,
        (Binding(app.COMMAND_PALETTE_BINDING, "app.command_palette", "commands"),),
        [
            replace(key, description=key.description.lower())
            for key in Binding.make_bindings(app.BINDINGS)
        ],
    )


def _table(rows: Iterable[tuple[str, str]]) -> str:
    """Two columns. Markdown wants a head for them, and the stylesheet hides it."""

    return "\n".join(["| | |", "| --- | --- |", *(f"| **{one}** | {two} |" for one, two in rows)])


def _story(task: TaskKey) -> str:
    first, second = task_story(task, None).lines
    # What opens a new backup hangs on its sheets, and New backup shows that.
    return first if task == "backup" else f"{first} {second}"


def _keys(
    lists: Iterable[Sequence[BindingType]], shown: Callable[[Binding], str]
) -> dict[str, dict[str, None]]:
    """Name each key once, with all it does in this place. The keys of a group are one key."""

    bindings = [binding for some in lists for binding in Binding.make_bindings(some)]
    grouped: dict[str, dict[str, None]] = {}
    for binding in bindings:
        if binding.group is not None:
            grouped.setdefault(binding.group.description, {})[shown(binding)] = None

    does: dict[str, dict[str, None]] = {}
    for binding in bindings:
        if binding.group is not None:
            words = binding.group.description
            key = "".join(grouped[words])
        else:
            words = binding.description
            key = shown(binding)
        does.setdefault(key, {})[words] = None
    return does


def _key_tables(app: App[object], shown: Callable[[Binding], str]) -> Iterable[str]:
    """A table for each place. What a key does everywhere is not told again."""

    everywhere = _keys(_everywhere(app), shown)
    yield f"### Everywhere\n\n{_table((key, ', '.join(does)) for key, does in everywhere.items())}"
    for place, lists in _PLACES:
        own = (
            (key, ", ".join(words for words in does if words not in everywhere.get(key, ())))
            for key, does in _keys(lists, shown).items()
        )
        yield f"### {place}\n\n{_table(row for row in own if row[1])}"


def _words(app: App[object], shown: Callable[[Binding], str]) -> str:
    return "\n\n".join(
        (
            "## What gets printed",
            _table(_PAPERS),
            "## What you can do",
            _table((row.name, _story(row.task)) for row in HOME_TASKS),
            "## Before you store it",
            _table(_BEFORE_STORING),
            "## When something is wrong",
            _table(_TROUBLES),
            "## Keys",
            *_key_tables(app, shown),
            f"Ethernity {get_ethernity_version() or 'dev'}",
        )
    )


class Help(DeskScreen[None]):
    """The help. ``leads`` says what the line of keys calls the place that esc goes to."""

    CSS_PATH = "settings.tcss"
    AUTO_FOCUS = "ReadingPage"
    BINDINGS = [
        Binding("escape", "leave('home')", "home", key_display="esc"),
        Binding("escape", "leave('back')", "back", key_display="esc"),
    ]

    def __init__(self, leads: Literal["home", "back"]) -> None:
        super().__init__()
        self.leads = leads

    def compose(self) -> ComposeResult:
        yield Masthead("Help")
        with ReadingPage(classes="page"):
            yield Markdown(_words(self.app, self.key_name), open_links=False)
        yield Footer(show_command_palette=False)

    def key_name(self, binding: Binding) -> str:
        """Call a key what the line of keys calls it, but write ctrl out."""

        return binding.key if "+" in binding.key else self.app.get_key_display(binding)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "leave" and parameters != (self.leads,):
            return False
        return super().check_action(action, parameters)

    def action_leave(self, _leads: str) -> None:
        self.dismiss()


__all__ = ["Help"]
