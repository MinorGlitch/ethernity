"""The parts that the screens of several tasks are made of."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from rich.cells import cell_len
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.content import Content
from textual.geometry import Size
from textual.message import Message
from textual.reactive import reactive
from textual.widget import Widget
from textual.widgets import Input, Label, Static

from ethernity.app.desk.controls import DocumentList, FileTree, LoudButton
from ethernity.app.desk.pictures import PageView
from ethernity.tasks.backup_facts import SheetQuorum
from ethernity.tasks.choices import ChoiceRow
from ethernity.tasks.file_scan import FileRow
from ethernity.tasks.file_summary import display_path, format_count
from ethernity.tasks.readiness import ReadinessKind
from ethernity.tasks.shown_text import shown_text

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


class BackupDocuments(DocumentList):
    BINDINGS = [
        Binding("s", "screen.next_paper", "paper size"),
        Binding("o", "screen.open_sample", "sample PDF"),
    ]


class PanelDocuments(DocumentList):
    """The PDFs that a task on an opened backup prints. One key takes the next paper size."""

    BINDINGS = [Binding("s", "next_paper", "paper size")]

    class PaperStepped(Message):
        """The user asks for the next paper size."""

    def action_next_paper(self) -> None:
        self.post_message(self.PaperStepped())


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

    class AllAsked(Message):
        """Whatever the user did here before has arrived."""

    flat: reactive[bool] = reactive(False, bindings=True)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action in ("open_folder", "locate"):
            return self.flat == (action == "locate")
        return super().check_action(action, parameters)

    @property
    def lit_row(self) -> FileRow | None:
        """The row under the cursor. An emptied tree still has its last cursor node."""

        node = self.cursor_node
        return node.data if node is not None and self.cursor_line >= 0 else None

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


class GoOnButton(LoudButton):
    BINDINGS = [Binding("w", "screen.change_folder", "change folder")]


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


def prints_slab(
    page: PageView, documents: DocumentList, *, design: Words, paper: Words
) -> Vertical:
    """What is printed: the design and the paper, one page of it, and the list of PDFs."""

    design.add_class("design")
    paper.add_class("paper")
    arrows = Label("‹", classes="arrow"), Label("›", classes="arrow")
    return Vertical(
        slab_head("Prints", arrows[0], design, arrows[1], paper),
        page,
        documents,
        classes="slab prints",
    )


__all__ = [
    "BackupDocuments",
    "BackupFiles",
    "FindInput",
    "GoOnButton",
    "NamedValue",
    "PanelDocuments",
    "READY_SIGNS",
    "SavePlace",
    "SheetCards",
    "Words",
    "changed_words",
    "prints_slab",
    "slab_head",
]
