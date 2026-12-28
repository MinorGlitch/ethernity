"""Buttons, lists and choosers of the desk.

Rows and choices come in through reactives, as the types of ``tasks/``. What the user asks for goes
out as a message. No control changes a value itself: the screen passes the message on to the task,
and the task's new rows come back in.
"""

from __future__ import annotations

from collections.abc import Hashable, Iterator, Mapping, Sequence
from math import floor
from typing import Literal

from rich.console import Console, ConsoleOptions, RenderResult
from rich.style import Style
from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, VerticalScroll
from textual.content import Content
from textual.message import Message
from textual.reactive import reactive
from textual.renderables.bar import Bar
from textual.widgets import Button, Label, ListItem, ListView, ProgressBar, Tabs, Tree
from textual.widgets.tree import TreeNode

from ethernity.tasks.backup_snapshot import ChangeWords
from ethernity.tasks.choices import ChoiceRow
from ethernity.tasks.file_scan import PROBLEM_WORDS, FileRow, MarkState, format_size
from ethernity.tasks.file_summary import format_count
from ethernity.tasks.page_plan import DocumentRow
from ethernity.tasks.shown_text import shown_text

_MOVE = Binding.Group("move", compact=True)
_CHANGE = Binding.Group("change", compact=True)
_LOOK = Binding.Group("look at each document", compact=True)
_DESIGN = Binding.Group("design", compact=True)

# The bottom line names the keys in the order of BINDINGS, inherited ones first. FileTree and the
# value lists don't inherit theirs, so that they can start with what the list is for. These are the
# stock keys they still need. The others (shift with an arrow or space, ctrl with a page key) are
# left out: they jump between folders, open all of them at once, or scroll sideways.
_MOVE_KEYS = (
    Binding("up", "cursor_up", "up", group=_MOVE),
    Binding("down", "cursor_down", "down", group=_MOVE),
)
_PAGE_KEYS = (
    Binding("home", "scroll_home", "first", show=False),
    Binding("end", "scroll_end", "last", show=False),
    Binding("pageup", "page_up", "page up", show=False),
    Binding("pagedown", "page_down", "page down", show=False),
)
_CHANGE_KEYS = (
    Binding("left", "step(-1)", "less", group=_CHANGE),
    Binding("right", "step(1)", "more", group=_CHANGE),
)
_PICK_KEY = Binding("enter", "select_cursor", "choose", key_display="enter")

_MARKS: dict[MarkState, str] = {"yes": "✓", "part": "◐", "no": "·"}
# The columns to the right of a name, in cells: the size, a gap, and a bar or a reason.
_SIZE_WIDTH, _GAP, _BAR_WIDTH = 9, 2, 12
# Where something is chosen, what is known about a row stands right after the names. The names get
# this much room, and more when one is longer, as long as this much is left for the facts.
_USUAL_NAMES, _LEAST_FACTS = 32, 18
# The least room for the folder after a name: a gap, a letter and the sign that more was cut.
_LEAST_WORDS = 3
# The least width in which files are viewed with their bars.
_ROOM_FOR_BARS = 50


def words_label(words: str, classes: str | None = None) -> Label:
    """Words from a task as one line, letter by letter: no markup, no codes for the terminal."""

    return Label(shown_text(words), classes=classes, markup=False)


def _name(row: FileRow) -> Text:
    name = shown_text(row.name)
    return Text(f"{name}/" if row.folder else name)


class FileTree(Tree[FileRow], inherit_bindings=False):
    """Files and folders, to mark, to view or to choose from.

    ``rows`` is the top level. ``inside`` has the rows of each folder that was listed, by the key of
    the folder. A folder opens when its rows first come in, unless the user closed it before; after
    that the user decides. Stock ``Tree.NodeExpanded`` tells the screen which folder to list. New
    rows don't move what the user looks at, also when the row under the cursor is not in view. When
    it is, the list moves only as far as it must to keep it there.

    ``facts`` has a few words about a row, by its key, such as "2 PDFs". They take the place of the
    number of files. Where something is chosen, the problem of a row takes the place of both.
    ``changes`` has what is new or changed about a row, by its key, and stands after them.
    What is known about a file is the folder it is in, when the files of many folders are listed.
    That gives way to a long name. The number of files in a folder does not.

    Code that opens or closes a folder uses ``action_open_folder`` and ``action_close_folder``. The
    ``expand`` and ``collapse`` of a node don't tell the tree what the user wants before the next
    rows come in.
    """

    ICON_NODE = "▸ "
    ICON_NODE_EXPANDED = "▾ "
    COMPONENT_CLASSES = {
        "file-tree--marked",
        "file-tree--unmarked",
        "file-tree--quiet",
        "file-tree--folder",
        "file-tree--off",
        "file-tree--reason",
        "file-tree--refused",
        "file-tree--gone",
        "file-tree--new",
        "file-tree--changed",
        "file-tree--size",
        "file-tree--bar",
        "file-tree--rest",
        "file-tree--lit",
        "file-tree--lit-reason",
    }
    BINDINGS = [
        Binding("space", "mark", "mark"),
        *_MOVE_KEYS,
        Binding("enter", "choose", "choose", key_display="enter"),
        Binding("right", "open_folder", "open folder"),
        Binding("left", "close_folder", "close folder", show=False),
        *_PAGE_KEYS,
    ]

    class RowMessage(Message):
        """Something the user asks for one row."""

        def __init__(self, tree: FileTree, row: FileRow) -> None:
            super().__init__()
            self.tree = tree
            self.row = row

        @property
        def control(self) -> FileTree:
            return self.tree

    class Marked(RowMessage):
        """The user asks to mark this row, or to take its mark away."""

    class Chosen(RowMessage):
        """The user chose this row."""

    rows: reactive[tuple[FileRow, ...]] = reactive(())
    inside: reactive[Mapping[str, tuple[FileRow, ...]]] = reactive(dict)
    facts: reactive[Mapping[str, str]] = reactive(dict)
    changes: reactive[Mapping[str, tuple[ChangeWords, ...]]] = reactive(dict)
    mode: reactive[Literal["marking", "viewing", "choosing"]] = reactive("marking", bindings=True)

    def __init__(
        self,
        *,
        mode: Literal["marking", "viewing", "choosing"] = "marking",
        id: str | None = None,
        classes: str | None = None,
        disabled: bool = False,
    ) -> None:
        super().__init__("", id=id, classes=classes, disabled=disabled)
        self.show_root = False
        self.show_guides = False
        self.auto_expand = False
        self.guide_depth = 3
        # For each folder that was ever open: whether it was when last seen. A folder that is not
        # in here opens by itself when its rows come in.
        self._was_open: dict[str, bool] = {}
        self._longest_name = 0
        self.set_reactive(FileTree.mode, mode)
        self.set_class(mode == "choosing", "-choosing")

    # Rows

    def watch_rows(self) -> None:
        self._show_rows()

    def watch_inside(self) -> None:
        self._show_rows()

    def watch_facts(self) -> None:
        self._draw_again()

    def watch_changes(self) -> None:
        self._draw_again()

    def watch_mode(self) -> None:
        self.set_class(self.mode == "choosing", "-choosing")
        self._draw_again()

    def _draw_again(self) -> None:
        for node in self._nodes_below(self.root):
            node.refresh()

    def light(self, key: str) -> None:
        """Move the cursor to the row with this key, and show it. Without such a row it stays."""

        for node in self._nodes_below(self.root):
            if node.data is not None and node.data.key == key:
                self.move_cursor(node)

    def light_first(self, keys: Sequence[str]) -> None:
        """Light the first of these rows that is listed. One in a closed folder is not."""

        # Asking for the last line gives the rows their lines. Those in a closed folder have none.
        if self.last_line < 0:
            return
        listed = {
            node.data.key
            for node in self._nodes_below(self.root)
            if node.data is not None and node.line >= 0
        }
        if (key := next((key for key in keys if key in listed), None)) is not None:
            self.light(key)

    def _show_rows(self) -> None:
        nodes = list(self._nodes_below(self.root))
        rows = list(self._rows_below(self.rows))
        if [_place(node) for node in nodes] == [(row.key, parent) for row, parent in rows]:
            for node, (row, _) in zip(nodes, rows, strict=True):
                if node.data != row:
                    node.data = row
                    node.allow_expand = row.folder
                    node.set_label(_name(row))
                    node.refresh()
        else:
            self._rebuild(nodes)
        self._measure_names()

    def _measure_names(self) -> None:
        """Find where the facts can stand below each other. That can move them on every row."""

        before = self._longest_name
        self._longest_name = max(
            (
                _depth(node) * self.guide_depth + _name(node.data).cell_len
                for node in self._nodes_below(self.root)
                if node.data is not None
            ),
            default=0,
        )
        if self._longest_name != before:
            self._draw_again()

    def _rebuild(self, nodes: list[TreeNode[FileRow]]) -> None:
        """List all rows anew. The cursor, the open folders and the place in the list stay.

        A lit row that was in view stays in view, also when the place has to move for that.
        """

        row, cursor, top = self._row, self.cursor_line, self.scroll_offset.y
        height = self.scrollable_content_region.height
        in_view = [self.get_node_at_line(line) for line in range(top, top + self.size.height)]
        self._note_open_folders(nodes)
        self.unselect()
        self.clear()
        self._add_rows(self.root, self.rows)
        # The last line is asked for first: it gives the new rows their lines.
        if self.last_line < 0:
            return
        lines = {
            node.data.key: node.line
            for node in self._nodes_below(self.root)
            if node.data is not None and node.line >= 0
        }
        # The first row in view that is still there tells how far the list has moved.
        moved = next(
            (
                lines[node.data.key] - line
                for line, node in enumerate(in_view, top)
                if node is not None and node.data is not None and node.data.key in lines
            ),
            0,
        )
        beside = min(max(cursor + moved, 0), self.last_line)
        self.cursor_line = beside if row is None else lines.get(row.key, beside)
        place = top + moved
        if top <= cursor < top + height:
            # The lit row can have moved further than the first one in view. It stays in view.
            place = min(max(place, self.cursor_line - height + 1), self.cursor_line)
        if place != top:
            self.scroll_to(y=place, animate=False)

    def _note_open_folders(self, nodes: list[TreeNode[FileRow]]) -> None:
        """Remember which folders the user closed, also of those that are not listed now.

        An open one that went away is forgotten. If it comes back without its rows it is closed, so
        that opening it asks for them.
        """

        here = {node.data.key: node.is_expanded for node in nodes if node.data is not None}
        closed = {key for key, was_open in self._was_open.items() if not here.get(key, was_open)}
        self._was_open = {key: True for key, is_open in here.items() if is_open}
        self._was_open.update(dict.fromkeys(closed, False))

    def _add_rows(self, parent: TreeNode[FileRow], rows: tuple[FileRow, ...]) -> None:
        for row in rows:
            within = self.inside.get(row.key, ())
            if within:
                self._was_open.setdefault(row.key, True)
            is_open = self._was_open.get(row.key, False)
            node = parent.add(_name(row), row, expand=is_open, allow_expand=row.folder)
            self._add_rows(node, within)

    def _rows_below(
        self, rows: tuple[FileRow, ...], parent: str | None = None
    ) -> Iterator[tuple[FileRow, str | None]]:
        for row in rows:
            yield row, parent
            yield from self._rows_below(self.inside.get(row.key, ()), row.key)

    def _nodes_below(self, parent: TreeNode[FileRow]) -> Iterator[TreeNode[FileRow]]:
        for node in parent.children:
            yield node
            yield from self._nodes_below(node)

    # What the user does

    @property
    def _row(self) -> FileRow | None:
        """The row under the cursor. An emptied tree still remembers its last cursor node."""

        node = self.cursor_node
        return node.data if node is not None and self.cursor_line >= 0 else None

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "mark":
            return self.mode == "marking"
        if action == "choose":
            return self.mode == "choosing"
        return True

    def action_mark(self) -> None:
        if self._row is not None:
            # The cursor can be out of view. Nobody should mark a row without seeing it.
            self.scroll_to_line(self.cursor_line, animate=False)
            self.post_message(self.Marked(self, self._row))

    def action_choose(self) -> None:
        """Choose the row under the cursor. One that is out of view is only shown.

        Choosing can close the dialog, so nobody would see what was chosen.
        """

        top = self.scroll_offset.y
        if self._row is None:
            return
        if top <= self.cursor_line < top + self.scrollable_content_region.height:
            self.post_message(self.Chosen(self, self._row))
        else:
            self.scroll_to_line(self.cursor_line, animate=False)

    @on(Tree.NodeSelected)
    def _row_clicked(self, event: Tree.NodeSelected[FileRow]) -> None:
        event.stop()
        if self.mode == "marking":
            self.action_mark()
        elif self.mode == "choosing":
            self.action_choose()

    @on(Tree.NodeExpanded)
    def _folder_opened(self, event: Tree.NodeExpanded[FileRow]) -> None:
        if event.node.data is not None:
            self._was_open[event.node.data.key] = True

    def action_open_folder(self) -> None:
        node = self.cursor_node
        if self._row is not None and node is not None and node.allow_expand:
            # NodeExpanded says this too, but the folder can be closed and filled before it does.
            self._was_open[self._row.key] = True
            node.expand()

    def action_close_folder(self) -> None:
        """Close the folder. On a file, or a closed folder, go to the folder around it."""

        node = self.cursor_node
        if self._row is None or node is None:
            return
        if node.allow_expand and node.is_expanded:
            node.collapse()
        elif node.parent is not None and not node.parent.is_root:
            self.move_cursor(node.parent)

    # Drawing

    def get_label_width(self, node: TreeNode[FileRow]) -> int:
        """A row is cut to the width there is, so the tree never needs to scroll sideways."""

        return 1

    def render_label(self, node: TreeNode[FileRow], base_style: Style, style: Style) -> Text:
        row = node.data
        if row is None:
            return super().render_label(node, base_style, style)
        if self.mode == "choosing":
            return self._choosing_row(node, row, style)
        if self.mode == "viewing" and self.scrollable_content_region.width < _ROOM_FOR_BARS:
            return self._narrow_row(node, row, style)

        words = self._words_style(row, style, lit=node is self.cursor_node)
        off = self._part("off", style)
        left = Text("  ", style)
        if self._is_refused(row):
            left.append("× ", self._part("refused", style))
        elif self.mode == "marking":
            sign = "unmarked" if row.marked == "no" else "marked"
            left.append(f"{_MARKS[row.marked]} ", self._part(sign, style))
        arrow = self._part("off" if row.problem else "bar", style)
        name = super().render_label(node, arrow, words)
        if not row.folder:
            name = Text.assemble(("  ", style), name)
        fact = self._fact(row)
        about = Text(f" {fact}" if fact and fact != shown_text(row.problem or "") else "", off)
        changes = self._changes(row, style)
        right = self._right_columns(row, style, words)

        room = self.scrollable_content_region.width - _depth(node) * self.guide_depth
        room -= left.cell_len + changes.cell_len + right.cell_len
        if not row.folder:
            about = _cut_words(about, room - name.cell_len)
        room -= about.cell_len
        name.truncate(max(room, 1), overflow="ellipsis")
        gap = Text(" " * max(room - name.cell_len, 0), style)
        return Text.assemble(left, name, about, changes, gap, right)

    def _changes(self, row: FileRow, style: Style) -> Text:
        """What is new or changed, with a gap before it."""

        words = Text(style=self._part("off", style))
        for number, found in enumerate(self.changes.get(row.key, ())):
            words.append(", " if number else "  ")
            words.append(found.words, self._part(found.change, style))
        return words

    def _fact(self, row: FileRow) -> str:
        """What is known about a row, or else how many files are in it."""

        count = "" if row.count is None else format_count(row.count, "file")
        return shown_text(self.facts.get(row.key, count))

    def _narrow_row(self, node: TreeNode[FileRow], row: FileRow, style: Style) -> Text:
        """Only the name and the size, for a tree that is too narrow for the bars."""

        size = Text(f"  {'' if row.size is None else format_size(row.size)} ", style)
        look = self._part("folder" if row.folder else "size", style)
        name = Text(f"  {_name(row).plain}", look)
        room = self.scrollable_content_region.width - _depth(node) * self.guide_depth
        name.truncate(max(room - size.cell_len, 1), overflow="ellipsis", pad=True)
        return Text.assemble(name, size)

    def _choosing_row(self, node: TreeNode[FileRow], row: FileRow, style: Style) -> Text:
        """The name, what is known about it, and the size of a file."""

        lit = node is self.cursor_node and self.has_focus
        off = self._part("lit" if lit else "off" if row.problem else "quiet", style)
        reason = self._part("lit-reason", style) if lit and row.problem else off
        if row.folder and row.problem == PROBLEM_WORDS["unreadable"]:
            name = Text.assemble(("× ", reason), _name(row))
        else:
            arrow = off if lit or row.problem else self._part("bar", style)
            name = super().render_label(node, arrow, style)
        if not row.folder:
            name = Text.assemble(("  ", style), name)
        name.style = off if row.problem and not lit else style

        width = self.scrollable_content_region.width
        size = "" if row.size is None else format_size(row.size)
        right = Text(f"{size:>{_SIZE_WIDTH}}{' ' * _GAP}", off)
        facts_at = min(
            max(_USUAL_NAMES, self._longest_name + 2 * _GAP),
            width - right.cell_len - _LEAST_FACTS,
        )
        names = max(facts_at - _depth(node) * self.guide_depth, 1)
        name.truncate(max(names - _GAP, 1), overflow="ellipsis")
        name.append(" " * max(names - name.cell_len, 0), style)

        fact = Text(shown_text(row.problem) if row.problem else self._fact(row), reason)
        room = max(width - facts_at - right.cell_len, 0)
        fact.truncate(room, overflow="ellipsis", pad=True)
        return Text.assemble(name, fact, right)

    def _is_refused(self, row: FileRow) -> bool:
        """Whether this is marked but can't be taken, so that the task can't go on with it."""

        return self.mode == "marking" and row.marked == "yes" and row.problem is not None

    def _words_style(self, row: FileRow, style: Style, *, lit: bool) -> Style:
        if self._is_refused(row):
            is_gone = row.problem == PROBLEM_WORDS["missing"]
            return self._part("gone" if is_gone else "refused", style)
        if row.problem:
            return self._part("off", style)
        if self.mode == "marking" and row.marked == "no" and not lit:
            return self._part("quiet", style)
        if self.mode == "viewing" and row.folder:
            return self._part("folder", style)
        return style

    def _right_columns(self, row: FileRow, style: Style, words: Style) -> Text:
        """The size, and beside it the reason, the bar or nothing."""

        refused = self._is_refused(row)
        words = self._part("size", style if refused else words)
        size = "" if row.size is None else format_size(row.size)
        if row.problem:
            part = self._part("refused" if refused else "reason", style)
            reason = Text(shown_text(row.problem), part)
            if reason.cell_len <= _BAR_WIDTH:
                before = Text(f"{size:>{_SIZE_WIDTH}}{' ' * _GAP}", words)
            else:
                # A long reason takes the place of the size.
                before = Text(" " * (_SIZE_WIDTH + _GAP + _BAR_WIDTH - reason.cell_len), words)
            after = " " * (max(_BAR_WIDTH - reason.cell_len, 0) + 1)
            return Text.assemble(before, reason, (after, style))
        filled = 0 if row.share is None else max(1, round(row.share * _BAR_WIDTH))
        rest = 0 if row.share is None else _BAR_WIDTH - filled
        return Text.assemble(
            (f"{size:>{_SIZE_WIDTH}}", words),
            (" " * _GAP, style),
            ("━" * filled, self._part("bar", style)),
            ("━" * rest, self._part("rest", style)),
            (" " * (_BAR_WIDTH - filled - rest + 1), style),
        )

    def _part(self, part: str, style: Style) -> Style:
        """The look that the style sheet gives to one part of a row."""

        return style + self.get_component_rich_style(f"file-tree--{part}", partial=True)


def _cut_words(words: Text, room: int) -> Text:
    """As much of the words as there is room for. Less than a letter of them says nothing."""

    if room < _LEAST_WORDS:
        return Text()
    words.truncate(room, overflow="ellipsis")
    return words


def _place(node: TreeNode[FileRow]) -> tuple[str | None, str | None]:
    """The key of a row, and that of the folder it is in."""

    parent = node.parent.data if node.parent is not None else None
    return node.data.key if node.data is not None else None, parent.key if parent else None


def _depth(node: TreeNode[FileRow]) -> int:
    """How many folders are around a row."""

    depth = 0
    while node.parent is not None and not node.parent.is_root:
        node, depth = node.parent, depth + 1
    return depth


async def _refill(view: ListView, items: Sequence[ListItem], index: int) -> None:
    """Replace the rows of a list that may have the focus, and light one of them.

    The index is for the nearest row above or below that is not disabled.
    """

    usable = [place for place, item in enumerate(items) if not item.disabled]
    nearest = min(usable, key=lambda place: abs(place - index), default=None)
    async with view.batch():
        await view.clear()
        # A key can have lit a row while the old ones were on their way out.
        view.index = None
        await view.extend(items)
        view.index = nearest


def _keep_late_news(view: ListView, event: ListView.Highlighted) -> None:
    """Tell the screen only about the row that is lit now, not about one before it.

    While the rows are replaced, for a moment nothing is lit. ``prevent`` is no way to keep that
    quiet: Textual hands it on with other messages, and so to the keys of the user.
    """

    if event.item is not view.highlighted_child:
        event.stop()


def _new_index(old: Sequence[Hashable], new: Sequence[Hashable], index: int | None) -> int:
    """Where the lit row is among the new ones. Without it, the same place in the list."""

    if index is None or index >= len(old):
        return 0
    return new.index(old[index]) if old[index] in new else index


class ValueRow(ListItem):
    """A name and its value, with arrows for the one before and after it."""

    class RowMessage(Message):
        """Something the user asks for one value."""

        def __init__(self, row: ValueRow) -> None:
            super().__init__()
            self.row = row
            self.choice = row.choice

        @property
        def control(self) -> ValueRow:
            return self.row

    class Changed(RowMessage):
        """The user asks for the next value (``step`` is 1) or the one before (-1)."""

        def __init__(self, row: ValueRow, step: int) -> None:
            super().__init__(row)
            self.step = step

    class Picked(RowMessage):
        """The user wants to set this value in its dialog."""

    choice: reactive[ChoiceRow] = reactive(
        ChoiceRow(key="", label="", value="", changed=False, can_go_down=False, can_go_up=False),
        recompose=True,
    )

    def __init__(self, choice: ChoiceRow) -> None:
        super().__init__()
        self.choice = choice

    def compose(self) -> ComposeResult:
        row = self.choice
        yield words_label(row.label, "name")
        yield Label("●", classes="dot")
        yield Label(" ‹ ", classes="less" if row.can_go_down else "less -off")
        yield words_label(row.value, "value")
        yield Label(" › ", classes="more" if row.can_go_up else "more -off")
        yield words_label(row.hint or "", "hint")

    def watch_choice(self, choice: ChoiceRow) -> None:
        self.set_class(choice.changed, "-changed")
        self.set_class(choice.kind == "pick", "-pick")
        self.set_class(choice.value.isdecimal(), "-number")

    def can_step(self, step: int) -> bool:
        return self.choice.can_go_up if step > 0 else self.choice.can_go_down

    @on(events.Click, ".less")
    def _less_clicked(self) -> None:
        if self.can_step(-1):
            self.post_message(self.Changed(self, -1))

    @on(events.Click, ".more")
    def _more_clicked(self) -> None:
        if self.can_step(1):
            self.post_message(self.Changed(self, 1))


class ValueList(ListView, inherit_bindings=False):
    """Values to change with left and right. A text between the rows is a heading, "" a gap."""

    BINDINGS = [*_CHANGE_KEYS, *_MOVE_KEYS, _PICK_KEY, *_PAGE_KEYS]

    rows: reactive[tuple[ChoiceRow | str, ...]] = reactive(())

    async def watch_rows(
        self, old: tuple[ChoiceRow | str, ...], rows: tuple[ChoiceRow | str, ...]
    ) -> None:
        before = [row if isinstance(row, str) else (row.key,) for row in old]
        after = [row if isinstance(row, str) else (row.key,) for row in rows]
        choices = [row for row in rows if not isinstance(row, str)]
        if before == after and len(self) == len(rows):
            for item, choice in zip(self.query(ValueRow), choices, strict=True):
                item.choice = choice
        else:
            items = [_heading(row) if isinstance(row, str) else ValueRow(row) for row in rows]
            await _refill(self, items, _new_index(before, after, self.index))
        self.refresh_bindings()

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        """Offer only the keys that do something on the lit row."""

        row = self.highlighted_child
        if action == "step":
            return isinstance(row, ValueRow) and row.choice.kind == "step"
        if action == "select_cursor":
            return isinstance(row, ValueRow) and row.choice.kind == "pick"
        return True

    def action_step(self, step: int) -> None:
        row = self.highlighted_child
        if isinstance(row, ValueRow) and row.can_step(step):
            self.post_message(ValueRow.Changed(row, step))

    @on(ListView.Highlighted)
    def _other_row_lit(self, event: ListView.Highlighted) -> None:
        _keep_late_news(self, event)
        self.refresh_bindings()

    @on(ListView.Selected)
    def _row_selected(self, event: ListView.Selected) -> None:
        if isinstance(event.item, ValueRow) and event.item.choice.kind == "pick":
            self.post_message(ValueRow.Picked(event.item))


class DetailedValueList(ValueList, inherit_bindings=False):
    """For Options and Settings: it also shows what each choice does and which ones were changed."""

    BINDINGS = [*_MOVE_KEYS, *_CHANGE_KEYS, _PICK_KEY, *_PAGE_KEYS]


def _heading(words: str) -> ListItem:
    return ListItem(words_label(words), classes="heading", disabled=True)


class DocumentItem(ListItem):
    """The name of a document, how much of the pile it is, and its pages."""

    document: reactive[DocumentRow] = reactive(
        DocumentRow(kind="backup", name="", pages=None), recompose=True
    )
    all_pages: reactive[int] = reactive(0, recompose=True)

    def __init__(self, document: DocumentRow, all_pages: int) -> None:
        super().__init__(classes=f"doc-{document.kind.replace('_', '-')}")
        self.document = document
        self.all_pages = all_pages

    def compose(self) -> ComposeResult:
        row = self.document
        yield Label("■", classes="dot")
        if row.chip:
            with Horizontal(classes="name"):
                yield words_label(row.name, "before")
                yield words_label(row.chip, "chip")
        else:
            yield words_label(row.name, "name")
        if row.pages is not None:
            bar = ProgressBar(self.all_pages, show_percentage=False, show_eta=False)
            bar.progress = row.pages
            yield bar
        pages = "…" if row.counting else ""
        yield Label(pages if row.pages is None else str(row.pages), classes="count")


class DocumentList(ListView):
    """The documents of a pile. Left and right ask for the design before or after this one."""

    BINDINGS = [
        Binding("up", "cursor_up", "up", group=_LOOK),
        Binding("down", "cursor_down", "down", group=_LOOK),
        Binding("left", "step_design(-1)", "previous design", group=_DESIGN),
        Binding("right", "step_design(1)", "next design", group=_DESIGN),
    ]

    class DesignStepped(Message):
        """The user asks for the next design (``step`` is 1) or the one before (-1)."""

        def __init__(self, documents: DocumentList, step: int) -> None:
            super().__init__()
            self.documents = documents
            self.step = step

        @property
        def control(self) -> DocumentList:
            return self.documents

    documents: reactive[tuple[DocumentRow, ...]] = reactive(())

    async def watch_documents(
        self, old: tuple[DocumentRow, ...], documents: tuple[DocumentRow, ...]
    ) -> None:
        before = [(row.kind, row.name) for row in old]
        after = [(row.kind, row.name) for row in documents]
        all_pages = sum(row.pages or 0 for row in documents)
        if before == after and len(self) == len(documents):
            for item, row in zip(self.query(DocumentItem), documents, strict=True):
                item.document = row
                item.all_pages = all_pages
        else:
            items = [DocumentItem(row, all_pages) for row in documents]
            await _refill(self, items, _new_index(before, after, self.index))

    @on(ListView.Highlighted)
    def _other_document_lit(self, event: ListView.Highlighted) -> None:
        _keep_late_news(self, event)

    def action_step_design(self, step: int) -> None:
        self.post_message(self.DesignStepped(self, step))


class Scroller(VerticalScroll):
    """A place that tells the line of keys whether there is more in it than is in view."""

    above: reactive[bool] = reactive(False, bindings=True)
    below: reactive[bool] = reactive(False, bindings=True)

    def watch_scroll_y(self, old_value: float, new_value: float) -> None:
        super().watch_scroll_y(old_value, new_value)
        self._look_for_more()

    def watch_virtual_size(self) -> None:
        # What is in it can grow while the place itself keeps its size.
        self._look_for_more()

    def on_resize(self) -> None:
        self._look_for_more()

    def _look_for_more(self) -> None:
        self.above = self.scroll_y > 0
        self.below = self.scroll_y < self.max_scroll_y


class Overflow(Scroller):
    """A place that takes the keys only while there is more in it than fits."""

    def allow_focus(self) -> bool:
        return self.show_vertical_scrollbar and super().allow_focus()


class DocTabs(Tabs, can_focus=False):
    """The tasks in the header. They are clicked; each has its own key on the screen."""


class LoudButton(Button):
    """The one button that takes a task further. ``shortcut`` is the key that does the same.

    The screen has the binding for that key. The button only shows it.
    """

    BINDINGS = [Binding("enter", "press", "continue", key_display="enter")]

    words: reactive[str] = reactive("")
    shortcut: reactive[str] = reactive("")

    def __init__(
        self,
        words: str = "",
        *,
        shortcut: str = "",
        id: str | None = None,
        classes: str | None = None,
        disabled: bool = False,
    ) -> None:
        super().__init__("", id=id, classes=classes, disabled=disabled)
        self.words = words
        self.shortcut = shortcut

    def watch_words(self) -> None:
        self._write_label()

    def watch_shortcut(self) -> None:
        self._write_label()

    def _write_label(self) -> None:
        words = Content(shown_text(self.words))
        key = Content.from_markup("  [dim not bold]$key[/]", key=shown_text(self.shortcut))
        self.label = words + key if self.shortcut else words


# Less than any step of a bar. It keeps a whole cell whole when the sum came out a hair short.
_HAIR = 1e-9


class _SolidBar(Bar):
    """A bar of whole cells. A cell is filled when all of it is done.

    The stock bar has half cells, and counts in them only when it knew its width as it was told
    how far the work is. Drawn solid, the same progress filled a cell more or a cell less.
    """

    HALF_BAR_LEFT = BAR = HALF_BAR_RIGHT = "█"

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        start, end = self.highlight_range
        self.highlight_range = (start, floor(end + _HAIR))
        return super().__rich_console__(console, options)


class PageProgress(ProgressBar):
    """A stock progress bar, drawn as a solid block."""

    BAR_RENDERABLE = _SolidBar

    def __init__(
        self, total: float | None = None, *, id: str | None = None, classes: str | None = None
    ) -> None:
        super().__init__(total, show_percentage=False, show_eta=False, id=id, classes=classes)
