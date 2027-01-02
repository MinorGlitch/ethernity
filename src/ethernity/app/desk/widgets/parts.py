"""The parts that the screens of several tasks are made of."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from rich.cells import cell_len
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.content import Content
from textual.geometry import Size
from textual.reactive import reactive
from textual.widget import Widget
from textual.widgets import Button, Input, Label, Static

from ethernity.app.desk.readiness import Readiness, ReadinessKind
from ethernity.app.desk.shown_text import shown_text
from ethernity.app.desk.widgets.choices import ChoiceRow
from ethernity.app.desk.widgets.controls import FileTree, LoudButton
from ethernity.jobs.shared.backup_facts import SheetQuorum
from ethernity.jobs.shared.file_summary import display_path, format_count

# How many sheets are drawn. When there are more, the last place says how many.
_CARDS = 5

# What stands before the words that say whether a task can go on.
READY_SIGNS: dict[ReadinessKind, str] = {
    "ready": "✓",
    "counting": "✓",
    "asks": "●",
    "wrong": "×",
}


class Words(Static):
    """Words that change in place. Without any, the place is not there."""

    words: reactive[str] = reactive("", layout=True)

    def render(self) -> Content:
        return Content(shown_text(self.words))

    def watch_words(self) -> None:
        self.set_class(not self.words, "-none")


class NamedValue(Words):
    """Words with a value after them. In little room the words give way, and the value stays."""

    value: reactive[str] = reactive("", layout=True)

    def render(self) -> Content:
        room = self.content_size.width - cell_len(self._ending)
        words = Content(shown_text(self.words))
        # When the value alone is too long for the room, the end of it gives way.
        return (words.truncate(room, ellipsis=True) if room > 1 else words) + self._ending

    def get_content_width(self, container: Size, viewport: Size) -> int:
        return cell_len(shown_text(self.words)) + cell_len(self._ending)

    @property
    def _ending(self) -> str:
        return f": {shown_text(self.value)}" if self.value else ""


class SavePlace(Static):
    """The folder that the backup's own folder is made in.

    A long path loses its middle. When its last name would suffer too, only that name is shown.
    """

    place: reactive[Path | None] = reactive(None)
    shown_folder: reactive[Path] = reactive(Path)
    refusal: reactive[str] = reactive("")

    def render(self) -> Content:
        if self.refusal:
            return Content(shown_text(self.refusal))
        if self.place is None or self.place == self.shown_folder:
            return Content("new folder here")
        room = max(self.content_size.width - len("in /"), 1)
        name = shown_text(self.place.name)
        path = display_path(shown_text(str(self.place)), max_chars=room)
        if not path.endswith(name):
            path = display_path(name, max_chars=room)
        return Content(f"in {path.rstrip('/')}/")


class SheetCards(Horizontal):
    """The recovery sheets: the ones that are needed bright, the spare ones dim."""

    quorum: reactive[SheetQuorum | None] = reactive(None, recompose=True)

    def compose(self) -> ComposeResult:
        if (quorum := self.quorum) is None:
            return
        drawn = quorum.total if quorum.total <= _CARDS else _CARDS - 1
        for number in range(1, drawn + 1):
            spare = number > quorum.required
            yield Label(str(number), classes="card -spare" if spare else "card")
        if quorum.total > drawn:
            yield Label(f"+{quorum.total - drawn}", classes="more-cards")


class BackupFiles(FileTree):
    """The files of the folder on show, or, while ``flat``, a list of files from many folders."""

    BINDINGS = [
        Binding("right", "open_folder", "open folder"),
        Binding("right", "locate", "show in folder"),
        Binding("slash", "screen.find", "find", key_display="/"),
        Binding("b", "screen.biggest(True)", "biggest"),
        Binding("b", "screen.biggest(False)", "back to folders"),
        Binding("a", "screen.add", "add"),
    ]

    class Located(FileTree.RowMessage):
        """The user wants to see this file in its folder."""

    flat: reactive[bool] = reactive(False, bindings=True)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action in ("open_folder", "locate"):
            return self.flat == (action == "locate")
        return super().check_action(action, parameters)

    def action_locate(self) -> None:
        if (row := self.lit_row) is not None:
            self.post_message(self.Located(self, row))

    def light_inside(self, folders: Iterable[str], key: str) -> None:
        """Open the folders around a row, from the outside in, and light the row."""

        for folder in folders:
            self.light(folder)
            self.action_open_folder()
            # Asking for the last line gives the rows inside their lines.
            if self.last_line < 0:
                return
        self.light(key)


class FindInput(Input):
    """Part of a name. The list below changes while the user types."""

    BINDINGS = [
        Binding("enter", "app.focus_next", "go to the list", key_display="enter"),
        Binding("down", "app.focus_next", "go to the list", show=False),
    ]


@dataclass(frozen=True, slots=True)
class BarButton:
    """The action offered now. A shortcut can be hidden while the user is typing."""

    label: str = ""
    letter: str = ""
    run: Callable[[], None] | None = field(default=None, repr=False)


class GoOnButton(LoudButton):
    BINDINGS = [Binding("w", "screen.change_folder", "change folder")]

    choice: reactive[BarButton] = reactive(BarButton())

    def watch_choice(self, choice: BarButton) -> None:
        self.words, self.shortcut = choice.label, choice.letter
        self.disabled = choice.run is None


class ReviewBar(Horizontal):
    """The destination, status and primary action shared by all six tasks."""

    def __init__(self, place: Widget, *, single_file: bool = False) -> None:
        self._arrow = Label("→", classes="to")
        self._sign = Words(classes="sign")
        self._ready = Words(classes="ready")
        self._destination = Words(classes="file-name" if single_file else "folder-name")
        self._compact = Words(classes="changed counted") if single_file else None
        self._options = NamedValue(classes="changed named" if single_file else "changed")
        self.button = GoOnButton()
        super().__init__(
            self._sign,
            self._ready,
            self._arrow,
            self._destination,
            place,
            *((self._compact,) if self._compact is not None else ()),
            self._options,
            self.button,
            classes="bar",
        )

    def destination(self, name: str, options: tuple[ChoiceRow, ...]) -> None:
        self._arrow.display = bool(name)
        self._destination.words = name
        self._options.words, self._options.value = changed_words(options)
        if self._compact is not None:
            self._compact.words, _ = changed_words(options, named=False)

    def show_readiness(self, ready: Readiness | None, refusal: str) -> None:
        kind = ready.kind if ready else None
        self._sign.words = READY_SIGNS[kind] if kind else ""
        self._ready.words = ready.words if ready else ""
        self.set_class(kind == "wrong", "-wrong")
        self.set_class(kind == "asks", "-asks")
        self.set_class(bool(refusal), "-refused")
        self.set_class(bool(ready and ready.way_out), "-way-out")

    @on(Button.Pressed, "GoOnButton")
    def go_on(self, event: Button.Pressed) -> None:
        event.stop()
        if (run := self.button.choice.run) is not None:
            run()


def changed_words(options: Iterable[ChoiceRow], *, named: bool = True) -> tuple[str, str]:
    """Name the only option that is not as usual, with its value, or say how many there are.

    Without ``named`` it also counts when there is only one.
    """

    changed = [row for row in options if row.changed]
    if named and len(changed) == 1:
        return changed[0].label, changed[0].value
    return f"{format_count(len(changed), 'option')} changed" if changed else "", ""


def slab_head(title: str, *facts: Widget) -> Horizontal:
    """The title of a slab, and what is known about it at its right."""

    name = Label(title, classes="slab-title")
    if not facts:
        return Horizontal(name, classes="slab-head")
    return Horizontal(name, Horizontal(*facts, classes="fact"), classes="slab-head")


__all__ = [
    "BackupFiles",
    "BarButton",
    "FindInput",
    "GoOnButton",
    "NamedValue",
    "READY_SIGNS",
    "ReviewBar",
    "SavePlace",
    "SheetCards",
    "Words",
    "changed_words",
    "slab_head",
]
