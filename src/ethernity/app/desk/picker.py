"""The dialog that asks for files, for a folder, or for a place to save a file."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.content import Content
from textual.reactive import reactive
from textual.suggester import Suggester
from textual.widgets import Button, ContentSwitcher, Input, Label, Static, Tree
from textual.worker import Worker

from ethernity.app.desk.controls import FileTree
from ethernity.app.desk.dialogs import NO_CODES, DeskDialog
from ethernity.app.desk.key_row import KeyRow
from ethernity.app.path_selection import complete_picker_path, picker_root, resolve_picker_path
from ethernity.tasks.file_scan import (
    NOT_A_FOLDER,
    PROBLEM_WORDS,
    FileRow,
    FolderListing,
    MarkLookup,
    absolute_path,
    add_mark,
    list_folder,
    name_problem,
    remove_mark,
)
from ethernity.tasks.file_summary import display_path
from ethernity.tasks.shown_text import shown_text

Takes = Literal["files", "folders", "either", "save"]

# What a folder can stop being as soon as it can be read.
_NOT_READ = (PROBLEM_WORDS["unreadable"], PROBLEM_WORDS["missing"])

_NEEDS_FOLDER = ("type_path", "new_folder", "take_shown", "go_up")


@dataclass(frozen=True, slots=True)
class Refusal:
    """Why something can't be done, and what may help. ``key`` is of the row it is about."""

    words: str
    advice: str = ""
    key: str = ""


class FolderLine(Static):
    """The folder on show. A long path loses its middle, never its end."""

    folder: reactive[Path] = reactive(Path)

    def render(self) -> Content:
        path = shown_text(str(self.folder))
        room = max(self.content_size.width - 1, 1)
        return Content(f"{display_path(path, max_chars=room).rstrip('/')}/")


class MarkCount(Static):
    """How many are marked."""

    marked: reactive[tuple[Path, ...]] = reactive((), layout=True)

    def render(self) -> Content:
        return Content(f"{len(self.marked)} marked" if self.marked else "")


class RefusalLines(Vertical):
    """Two lines below the list, there only when there is something to say."""

    refusal: reactive[Refusal | None] = reactive(None, recompose=True)
    empty: reactive[bool] = reactive(False, recompose=True)

    def compose(self) -> ComposeResult:
        if self.refusal is None and self.empty:
            yield Label("Nothing is in this folder.", classes="advice")
        if self.refusal is not None:
            yield Label(shown_text(self.refusal.words), classes="refused", markup=False)
            if self.refusal.advice:
                yield Label(shown_text(self.refusal.advice), classes="advice", markup=False)


class KeyButton(Button, can_focus=False):
    """What a key does, to click on. The dialog has the binding for the key.

    The key is named only while it works: an entry field takes it for a letter.
    """

    key_works: reactive[bool] = reactive(True, layout=True)

    def __init__(self, key: str, words: str, action: str) -> None:
        super().__init__(action=f"screen.{action}")
        self._key = key
        self._words = shown_text(words)

    def watch_key_works(self) -> None:
        words = Content(self._words)
        self.label = Content.assemble((self._key, "bold"), " ", words) if self.key_works else words


class PathSuggester(Suggester):
    """Completes a typed path, one folder at a time."""

    def __init__(self, folder: Path, *, include_files: bool) -> None:
        super().__init__(use_cache=False, case_sensitive=True)
        self.folder = folder
        self.include_files = include_files

    async def get_suggestion(self, value: str) -> str | None:
        try:
            found = await asyncio.to_thread(
                complete_picker_path, value, self.folder, include_files=self.include_files
            )
        except (OSError, RuntimeError, ValueError):
            return None
        # A name with a code in it would send that to the terminal, so it is not offered.
        return found if found == shown_text(found) else None


class PathInput(Input):
    BINDINGS = [
        Binding("enter", "submit", "go there", key_display="enter"),
        Binding("tab", "cursor_right", "complete"),
    ]


class NewFolderInput(Input):
    BINDINGS = [Binding("enter", "submit", "make it", key_display="enter")]


class NameInput(Input):
    BINDINGS = [Binding("enter", "submit", "save", key_display="enter")]


class Picker(DeskDialog[tuple[Path, ...]]):
    """Ask for files, a folder, or a place to save a file.

    It closes with the paths, with ``()`` for the answer ``nothing``, or with None when the user
    left it. For "save" that is one path, which may be a file that is there already: the screen
    that opened the dialog decides about it.

    - ``takes`` is what counts as an answer. A folder that is only opened never does.
    - ``several`` lets the user mark more than one. Not for "save".
    - ``start`` is the folder to begin in. ``chosen`` is what is chosen now: it is lit.
    - ``name`` is the file name to begin with, for "save".
    - ``nothing`` names the answer that nothing is chosen, such as "Automatic".
    - ``read_folder`` lists one folder. Its rows can have a problem such as "loaded".
    - ``describe`` tells a few words about a file or folder, such as "2 PDFs".

    ``read_folder`` and ``describe`` run beside the UI, and only for a folder that is open.
    """

    AUTO_FOCUS = "FileTree"
    VERTICAL_BREAKPOINTS = [(0, "-usual"), (45, "-tall")]
    BINDINGS = [
        Binding("enter", "take_marked", "choose", key_display="enter"),
        Binding("tab", "next_part", "next"),
        Binding("slash", "type_path", "type a path", show=False),
        Binding("n", "new_folder", "new folder", show=False),
        Binding("full_stop", "take_shown", "this folder", show=False),
        Binding("u", "go_up", "folder above", show=False),
        Binding("x", "take_nothing", "none", show=False),
        Binding("escape", "stop_typing", "back", key_display="esc"),
        Binding("escape", "dismiss(None)", "close", key_display="esc"),
    ]

    folder: reactive[Path] = reactive(Path)
    rows: reactive[tuple[FileRow, ...]] = reactive(())
    inside: reactive[dict[str, tuple[FileRow, ...]]] = reactive(dict)
    facts: reactive[dict[str, str]] = reactive(dict)
    marked: reactive[tuple[Path, ...]] = reactive(())
    refusal: reactive[Refusal | None] = reactive(None)
    empty: reactive[bool] = reactive(False)
    # What stands above the list: the folder, or a field for a path or for a new name.
    line: reactive[Literal["shown", "path", "new"]] = reactive("shown", bindings=True)
    keys_work: reactive[bool] = reactive(True)

    def __init__(
        self,
        question: str,
        *,
        takes: Takes = "either",
        several: bool = False,
        start: Path | None = None,
        chosen: Path | None = None,
        name: str = "",
        nothing: str = "",
        read_folder: Callable[[Path], FolderListing] = list_folder,
        describe: Callable[[Path], str | None] | None = None,
    ) -> None:
        super().__init__()
        self.question = question
        self.takes = takes
        self.several = several
        self.nothing = nothing
        self._chosen = None if chosen is None else absolute_path(chosen)
        self._start = start if self._chosen is None else self._chosen.parent
        self._read_folder = read_folder
        self._describe = describe
        self._tree = FileTree(mode="marking" if several else "choosing")
        self._path = PathInput(id="path", restrict=NO_CODES)
        self._new = NewFolderInput(
            id="new", placeholder="Name of the new folder", restrict=NO_CODES
        )
        self._file_name = NameInput(_typable(name), placeholder="File name", restrict=NO_CODES)
        self._typed_look: Worker[None] | None = None

    def compose(self) -> ComposeResult:
        with Vertical(classes="box"):
            with Horizontal(classes="head"):
                yield Label(shown_text(self.question), classes="ask", markup=False)
                yield MarkCount(classes="fact").data_bind(Picker.marked)
            with ContentSwitcher(initial="shown").data_bind(current=Picker.line):
                yield FolderLine(id="shown").data_bind(Picker.folder)
                yield self._path
                yield self._new
            yield self._tree.data_bind(Picker.rows, Picker.inside, Picker.facts)
            yield RefusalLines().data_bind(Picker.refusal, Picker.empty)
            if self.takes == "save":
                with Horizontal(classes="save-as"):
                    yield Label("Save as")
                    yield self._file_name
            with Horizontal(classes="keys"):
                for key, words, action in (
                    ("/", "Type a path", "type_path"),
                    ("n", "New folder", "new_folder"),
                    (".", "This folder", "take_shown"),
                    ("u", "Folder above", "go_up"),
                    ("x", self.nothing, "take_nothing"),
                ):
                    if self._fits(action):
                        yield KeyButton(key, words, action).data_bind(key_works=Picker.keys_work)
            yield KeyRow()

    def compute_keys_work(self) -> bool:
        return not isinstance(self.focused, Input)

    def on_mount(self) -> None:
        if self.takes == "save":
            self.set_focus(self._file_name)
        self.start_reading()

    def _fits(self, action: str) -> bool:
        """Whether an action belongs to what is asked, and to what is going on."""

        typing = self.line != "shown"
        fits = {
            "take_marked": self.several and not typing,
            "next_part": self.takes == "save" and not typing,
            "new_folder": self.takes in ("folders", "save"),
            "take_shown": self.takes in ("folders", "either") and not self.several,
            "take_nothing": bool(self.nothing),
            "stop_typing": typing,
            "dismiss": not typing,
        }
        return fits.get(action, True)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action in _NEEDS_FOLDER and not self._knows_folder():
            return False
        return self._fits(action) and super().check_action(action, parameters)

    def _knows_folder(self) -> bool:
        """Whether the folder to begin in was found. Until then there is nothing to answer with."""

        return self.folder.is_absolute()

    # Folders

    @work(group="folders", exclusive=True, description="Read the folder to begin in")
    async def start_reading(self) -> None:
        self.folder = await asyncio.to_thread(_first_folder, self._start)
        # A path can be typed from here on. Its list comes in behind it and leaves it alone.
        await self._show(self.folder, lit=self._chosen, ends_typing=False)

    @work(group="folders", exclusive=True, description="Read another folder")
    async def show_folder(self, folder: Path, lit: Path | None = None) -> None:
        await self._show(folder, lit=lit)

    async def _show(
        self, folder: Path, *, lit: Path | None = None, ends_typing: bool = True
    ) -> bool:
        """List another folder. One that can't be read changes nothing, and False comes back.

        What was being typed belongs to the folder before, so it ends, unless this is the first
        list of the folder that is shown already.
        """

        listing = await asyncio.to_thread(self._read_folder, folder)
        if listing.problem is not None:
            self.refusal = _not_usable(f"{folder.name}/", listing.problem)
            return False
        if not folder.is_relative_to(self.folder):
            # Otherwise folders that are open now can stay in the list, and need their rows.
            self.inside, self.facts = {}, {}
        self.folder = folder
        self.rows = self._usable(listing.rows)
        self.empty = not self.rows
        self.refusal = None
        if (row := self._first_to_light(lit)) is not None:
            self._tree.light(row.key)
        if ends_typing and self.line != "shown":
            self._stop_typing()
        self.add_facts(self.rows)
        return True

    def _first_to_light(self, lit: Path | None) -> FileRow | None:
        """The row at ``lit``, or else the first one that can be an answer or leads to one."""

        wanted = next((row for row in self.rows if row.key == str(lit)), None)
        return wanted or next((row for row in self.rows if self._leads_on(row)), None)

    def _leads_on(self, row: FileRow) -> bool:
        follows_links = not self.several
        return row.problem is None or (follows_links and row.problem == PROBLEM_WORDS["link"])

    @on(Tree.NodeExpanded)
    def open_folder(self, event: Tree.NodeExpanded[FileRow]) -> None:
        if event.node.data is not None:
            self.read_inside(event.node.data)

    @work(group="inside", description="Read a folder in the list")
    async def read_inside(self, row: FileRow) -> None:
        around = self.folder
        listing = await asyncio.to_thread(self._read_folder, Path(row.key))
        if not self.folder.is_relative_to(around):
            return
        # Whether it can be opened is only known now. Any other problem, such as "loaded", stays.
        self._change_rows(
            lambda other: (
                replace(other, problem=listing.problem)
                if other.key == row.key and other.problem in (None, *_NOT_READ)
                else other
            )
        )
        if listing.problem is not None:
            self.refusal = _not_usable(f"{row.name}/", listing.problem, row.key)
            return
        rows = self._usable(listing.rows)
        self.inside = {**self.inside, row.key: rows}
        self.facts = {**self.facts, **({} if rows else {row.key: PROBLEM_WORDS["empty"]})}
        self.add_facts(rows)

    @work(group="facts", description="Find out more about the files in the list")
    async def add_facts(self, rows: tuple[FileRow, ...]) -> None:
        if self._describe is not None:
            found = await asyncio.to_thread(_facts_about, rows, self._describe)
            self.facts = {**self.facts, **found}

    def _usable(self, rows: Iterable[FileRow]) -> tuple[FileRow, ...]:
        """The rows as this question sees them: which are marked, and which can't be an answer."""

        lookup = MarkLookup(self.marked)
        return tuple(
            replace(
                row,
                marked=lookup.state(Path(row.key)),
                problem=NOT_A_FOLDER
                if self.takes == "folders" and not row.folder and row.problem is None
                else row.problem,
            )
            for row in rows
        )

    def _change_rows(self, change: Callable[[FileRow], FileRow]) -> None:
        self.rows = tuple(map(change, self.rows))
        self.inside = {key: tuple(map(change, rows)) for key, rows in self.inside.items()}

    def action_next_part(self) -> None:
        self.focus_next()

    def action_go_up(self) -> None:
        self.show_folder(self.folder.parent, lit=self.folder)

    # Answers

    @on(FileTree.Chosen)
    def choose(self, event: FileTree.Chosen) -> None:
        row, path = event.row, Path(event.row.key)
        if row.problem == PROBLEM_WORDS["link"]:
            self.take_path(path)
        elif self.takes == "save" and row.folder:
            self.show_folder(path)
        elif self.takes == "save":
            self.take_name(path)
        elif row.folder and (self.takes == "files" or row.problem == PROBLEM_WORDS["unreadable"]):
            self._tree.action_open_folder()
        elif row.problem is not None:
            self.refusal = _not_usable(_row_name(row), row.problem, row.key)
        else:
            self.dismiss((path,))

    @on(Tree.NodeHighlighted)
    def forget_refusal(self, event: Tree.NodeHighlighted[FileRow]) -> None:
        row, refusal = event.node.data, self.refusal
        if row is not None and refusal is not None and refusal.key != row.key:
            self.refusal = None

    def action_take_shown(self) -> None:
        self.dismiss((self.folder,))

    def action_take_nothing(self) -> None:
        self.dismiss(())

    # Marks

    @on(FileTree.Marked)
    def change_mark(self, event: FileTree.Marked) -> None:
        row, path = event.row, Path(event.row.key)
        if row.folder and self.takes == "files":
            self._tree.action_open_folder()
        elif row.marked == "yes":
            self.leave_out(path)
        elif row.problem is not None:
            self.refusal = _not_usable(_row_name(row), row.problem, row.key)
        else:
            self.marked = add_mark(self.marked, path)

    @work(group="marks", description="Take a mark away")
    async def leave_out(self, path: Path) -> None:
        # Leaving one file out of a marked folder reads that folder. Marks can change meanwhile.
        try:
            while True:
                before = self.marked
                after = await asyncio.to_thread(remove_mark, before, path)
                if self.marked == before:
                    self.marked = after
                    return
        except OSError:
            self.refusal = Refusal("The folder around it can't be read any more.")

    def watch_marked(self) -> None:
        lookup = MarkLookup(self.marked)
        self._change_rows(lambda row: replace(row, marked=lookup.state(Path(row.key))))

    def action_take_marked(self) -> None:
        if self._is_at_work("marks"):
            return
        if self.marked:
            self.dismiss(self.marked)
        else:
            self._tree.action_choose()

    def _is_at_work(self, group: str) -> bool:
        return any(worker.group == group and not worker.is_finished for worker in self.workers)

    # Typing

    def action_type_path(self) -> None:
        self._path.suggester = PathSuggester(self.folder, include_files=self.takes != "folders")
        self._path.value = _typable(str(self.folder))
        self.line = "path"
        self._path.focus()

    def action_new_folder(self) -> None:
        self._forget_typed_path()
        self._new.clear()
        self.line = "new"
        self._new.focus()

    def action_stop_typing(self) -> None:
        self._forget_typed_path()
        self.refusal = None
        self._stop_typing()

    def _forget_typed_path(self) -> None:
        """Stop the look at a typed path. Any other folder that is being read still comes."""

        if self._typed_look is not None:
            self._typed_look.cancel()

    def _stop_typing(self) -> None:
        self.line = "shown"
        self._tree.focus()

    @on(Input.Changed)
    def forget_wrong_words(self, event: Input.Changed) -> None:
        event.stop()
        self.refusal = None

    @on(Input.Submitted, "PathInput")
    def path_typed(self, event: Input.Submitted) -> None:
        event.stop()
        self._typed_look = self.take_path(event.value)

    @work(group="folders", exclusive=True, description="Look at a typed path or a link")
    async def take_path(self, place: str | Path) -> None:
        """Go to words that were typed, or to where the link at a path leads."""

        try:
            path, kind = await asyncio.to_thread(_look_at, place, self.folder)
        except (OSError, RuntimeError, ValueError) as error:
            self.refusal = Refusal(_why(error))
            return
        saving = self.takes == "save"
        if kind == "folder":
            await self._show(path)
        elif saving and kind != "nothing":
            await self._take_name(path)
        elif kind != "file":
            self.refusal = Refusal("There is nothing at this path.")
        elif self.takes == "folders":
            self.refusal = Refusal("This is a file. Choose a folder.")
        elif self.several:
            self.marked = add_mark(self.marked, path)
            await self._show(path.parent, lit=path)
        else:
            self.dismiss((path,))

    @on(Input.Submitted, "NewFolderInput")
    def folder_named(self, event: Input.Submitted) -> None:
        event.stop()
        name = event.value.strip()
        problem = name_problem(name)
        if problem is not None:
            self.refusal = Refusal(problem)
        elif not self._is_at_work("new folder"):
            self.make_folder(self.folder / name)

    @work(group="new folder", description="Make a folder")
    async def make_folder(self, folder: Path) -> None:
        try:
            await asyncio.to_thread(os.mkdir, folder)
        except FileExistsError:
            self.refusal = Refusal("There is already something with this name.")
        except OSError:
            self.refusal = Refusal("No folder can be made here.")
        else:
            self.show_folder(folder.parent, lit=folder)

    # The name to save under

    @work(group="folders", exclusive=True, description="Take over the name of a file")
    async def take_name(self, path: Path) -> None:
        await self._take_name(path)

    async def _take_name(self, path: Path) -> None:
        if path.parent == self.folder or await self._show(path.parent, lit=path):
            self._file_name.value = _typable(path.name)
            self.line = "shown"
            self._file_name.focus()

    @on(Input.Submitted, "NameInput")
    def name_typed(self, event: Input.Submitted) -> None:
        event.stop()
        if not self._knows_folder():
            return
        name = event.value.strip()
        problem = name_problem(name)
        if "/" in name or name.startswith("~"):
            self.take_path(name)
        elif problem is not None:
            self.refusal = Refusal(problem)
        else:
            self.save_as(self.folder / name)

    @work(group="folders", exclusive=True, description="Look at the place to save")
    async def save_as(self, path: Path) -> None:
        if await asyncio.to_thread(os.path.isdir, path):
            self.refusal = Refusal("This is the name of a folder. Type another name.")
        else:
            self.dismiss((path,))


def _first_folder(start: Path | None) -> Path:
    try:
        return absolute_path(picker_root(() if start is None else (absolute_path(start),)))
    except OSError:
        # It is behind a folder that can't be read. Listing it says so.
        return absolute_path(start or Path.home())


def _look_at(
    place: str | Path, folder: Path
) -> tuple[Path, Literal["folder", "file", "new", "nothing"]]:
    if isinstance(place, Path):
        path = Path(os.path.realpath(place))
    else:
        path = resolve_picker_path(place, folder)
    if path.is_dir():
        return path, "folder"
    if path.is_file():
        return path, "file"
    return path, "new" if path.parent.is_dir() else "nothing"


def _why(error: OSError | RuntimeError | ValueError) -> str:
    if isinstance(error, ValueError):
        return str(error)
    if isinstance(error, RuntimeError):
        return "There is no such home folder."
    return "This path can't be opened."


def _not_usable(name: str, problem: str, key: str = "") -> Refusal:
    if problem == PROBLEM_WORDS["unreadable"]:
        advice = "You may not have the right to read it. Change that, or copy it elsewhere."
        return Refusal(f"{name} {problem}.", advice, key)
    return Refusal(f"{name} can't be used: {problem}", "", key)


def _row_name(row: FileRow) -> str:
    return f"{row.name}/" if row.folder else row.name


def _facts_about(
    rows: tuple[FileRow, ...], describe: Callable[[Path], str | None]
) -> dict[str, str]:
    found = ((row.key, describe(Path(row.key))) for row in rows)
    return {key: words for key, words in found if words is not None}


def _typable(words: str) -> str:
    """The words for an entry field, or nothing when they have a code in them."""

    return words if words == shown_text(words) else ""


__all__ = ["Picker", "Refusal"]
