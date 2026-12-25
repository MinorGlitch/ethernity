"""The versions of an opened backup, and the question whether the newest one is the last."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.reactive import reactive
from textual.widgets import Label, ListItem, ListView

from ethernity.app.desk.parts import Words
from ethernity.app.desk.ways import Way, WayList
from ethernity.tasks.backup_snapshot import NewestQuestion, OpenBackupSnapshot, OpenTask
from ethernity.tasks.shown_text import shown_text

_LOOK = Binding.Group("version", compact=True)

RowLook = Literal["loaded", "newest", "gap", "making", "making-if", "maybe"]

# What a task makes after the newest version. Add files makes the next update.
_MADE: dict[OpenTask, str] = {
    "replace_recovery_docs": "new sheets",
    "rebuild": "one new combined backup",
}


@dataclass(frozen=True, slots=True)
class VersionRow:
    """One line of the graph. ``index`` is None when it is not a version to choose."""

    name: str
    words: str
    look: RowLook
    index: int | None = None
    last: bool = False


def version_rows(
    snapshot: OpenBackupSnapshot, task: OpenTask, *, asks_newest: bool
) -> tuple[VersionRow, ...]:
    """What is loaded, from the original on, and what the task adds to it."""

    rows = [
        VersionRow(
            version.name,
            version.words,
            "newest" if version.is_newest else "gap" if version.fingerprint is None else "loaded",
            version.index if version.state == "usable" else None,
        )
        for version in snapshot.versions
    ]
    following = snapshot.next_update
    if following is not None and snapshot.why_not(task) is None:
        if task == "add_files" and asks_newest:
            rows.append(VersionRow(following, "making this", "making-if"))
            rows.append(VersionRow(following, "printed before?", "maybe"))
        elif task == "add_files":
            rows.append(VersionRow(following, "making this", "making"))
        elif task in _MADE:
            rows.append(VersionRow(_MADE[task], "", "making"))
    if rows:
        last = rows[-1]
        rows[-1] = VersionRow(last.name, last.words, last.look, last.index, last=True)
    return tuple(rows)


_RAILS: dict[RowLook, str] = {
    "loaded": "◆",
    "newest": "◆",
    "gap": "◇",
    "making": "◆",
    "making-if": "├──◇",
    "maybe": "╰╌╌◌",
}


class VersionItem(ListItem):
    """A version, or what the task makes, with the line to the one below."""

    def __init__(self, row: VersionRow) -> None:
        super().__init__(classes=f"-{row.look}", disabled=row.index is None)
        self.row = row

    def compose(self) -> ComposeResult:
        with Vertical(classes="rail"):
            yield Label(_RAILS[self.row.look])
            yield Label("" if self.row.last else "│", classes="link")
        with Vertical(classes="version"):
            yield Label(shown_text(self.row.name), classes="name", markup=False)
            yield Label(shown_text(self.row.words), classes="words", markup=False)


class VersionList(ListView):
    """The graph. While ``choosing``, the lit version is the one that the task uses."""

    BINDINGS = [
        Binding("up", "cursor_up", "up", group=_LOOK),
        Binding("down", "cursor_down", "down", group=_LOOK),
    ]

    class Lit(Message):
        """The user went to this version."""

        def __init__(self, index: int) -> None:
            super().__init__()
            self.index = index

    rows: reactive[tuple[VersionRow, ...]] = reactive(())
    chosen: reactive[int | None] = reactive(None)
    choosing: reactive[bool] = reactive(False)

    async def watch_rows(self, rows: tuple[VersionRow, ...]) -> None:
        # Nobody chose a version by loading a backup, so the new rows are lit without a word.
        with self.prevent(ListView.Highlighted):
            async with self.batch():
                await self.clear()
                await self.extend(VersionItem(row) for row in rows)
                self.index = self._place_of(self.chosen)

    def watch_chosen(self, chosen: int | None) -> None:
        with self.prevent(ListView.Highlighted):
            self.index = self._place_of(chosen)

    def watch_choosing(self, choosing: bool) -> None:
        self.disabled = not choosing
        self.set_class(choosing, "-choosing")

    def _place_of(self, version: int | None) -> int | None:
        places = (place for place, row in enumerate(self.rows) if row.index == version)
        return None if version is None else next(places, None)

    @on(events.Resize)
    def show_lit_version(self) -> None:
        # The list lights it before it knows how much room there is.
        if self.highlighted_child is not None:
            self.scroll_to_widget(self.highlighted_child, animate=False)

    @on(ListView.Highlighted)
    def tell_version(self, event: ListView.Highlighted) -> None:
        event.stop()
        if isinstance(event.item, VersionItem) and event.item.row.index is not None:
            self.post_message(self.Lit(event.item.row.index))


class NewestPanel(Vertical):
    """The question whether a newer update was printed, or what the user answered."""

    question: reactive[NewestQuestion | None] = reactive(None)
    answer: reactive[str] = reactive("")

    words: reactive[str] = reactive("")
    detail: reactive[str] = reactive("")
    ways: reactive[tuple[Way, ...]] = reactive(())

    def compose(self) -> ComposeResult:
        yield Words(classes="question").data_bind(words=NewestPanel.words)
        yield Words(classes="detail").data_bind(words=NewestPanel.detail)
        yield Words(classes="answered").data_bind(words=NewestPanel.answer)
        with Horizontal(classes="answers"):
            yield WayList(open_question=True).data_bind(NewestPanel.ways)

    def watch_question(self, question: NewestQuestion | None) -> None:
        self.words = question.words if question is not None else ""
        self.detail = question.detail if question is not None else ""


__all__ = ["NewestPanel", "VersionItem", "VersionList", "VersionRow", "version_rows"]
