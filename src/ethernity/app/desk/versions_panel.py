"""The versions of an opened backup, and the question whether the newest one is the last."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, replace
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
from ethernity.tasks.backup_snapshot import (
    ChangeWords,
    LoadedVersion,
    NewestQuestion,
    OpenBackupSnapshot,
    OpenTask,
)
from ethernity.tasks.shown_text import shown_text

_LOOK = Binding.Group("version", compact=True)

RowLook = Literal["loaded", "newest", "gap", "making", "making-if", "maybe"]

# What a task makes after the newest version. Add files makes the next update.
_MADE: dict[OpenTask, str] = {
    "replace_recovery_docs": "new shards",
    "rebuild": "one new combined backup",
}


@dataclass(frozen=True, slots=True)
class VersionRow:
    """One line of the graph. ``index`` is None when it is not a version to choose.

    ``changes`` are how many files are new or changed, and ``since`` says from where on they are
    counted, where that is not the version right before it. ``lack`` says how many files of all
    earlier versions are not in it, so it stands after ``since`` and not under its words.
    """

    name: str
    words: str
    look: RowLook
    index: int | None = None
    last: bool = False
    changes: tuple[ChangeWords, ...] = ()
    lack: str = ""
    since: str = ""


def _says_lack(task: OpenTask, version: LoadedVersion) -> bool:
    return task == "restore" or (task == "rebuild" and version.is_newest)


def version_rows(
    snapshot: OpenBackupSnapshot, task: OpenTask, *, asks_newest: bool
) -> tuple[VersionRow, ...]:
    """What is loaded, from the original on, and what the task adds to it.

    What each update changed is for Restore, where the user goes from one to the next. What a
    version lacks is said there too, and in Rebuild for the newest one, which the new backup holds.
    """

    rows = [
        VersionRow(
            version.name,
            version.words,
            "newest" if version.is_newest else "gap" if version.fingerprint is None else "loaded",
            version.index if version.state == "usable" else None,
            changes=version.change_counts if task == "restore" else (),
            lack=version.lack if _says_lack(task, version) else "",
            since=version.since if task == "restore" else "",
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
        rows[-1] = replace(rows[-1], last=True)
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
        row = self.row
        below = [Label(row.since, classes="words")] if row.since else []
        if row.lack:
            below.append(Label(row.lack, classes="lack"))
        # Without anything to say, the line is there for the link to the next version.
        if row.words or not (row.changes or below):
            below.append(Label(shown_text(row.words), classes="words", markup=False))
        lines = len(below) + bool(row.changes)
        with Vertical(classes="rail"):
            yield Label(_RAILS[row.look])
            yield Label("" if row.last else "\n".join("│" * lines), classes="link")
        with Vertical(classes="version"):
            yield Label(shown_text(row.name), classes="name", markup=False)
            if row.changes:
                yield Horizontal(*self._change_labels(), classes="changes")
            yield from below

    def _change_labels(self) -> Iterator[Label]:
        for number, change in enumerate(self.row.changes):
            if number:
                yield Label(", ")
            yield Label(change.words, classes=f"-{change.change}")


class VersionList(ListView):
    """The graph. While ``choosing``, the lit version is the one that the task uses."""

    BINDINGS = [
        Binding("up", "cursor_up", "up", group=_LOOK),
        Binding("down", "cursor_down", "down", group=_LOOK),
    ]

    class Lit(Message):
        """The user went to this version."""

        def __init__(self, versions: VersionList, index: int) -> None:
            super().__init__()
            self.versions = versions
            self.index = index

        @property
        def control(self) -> VersionList:
            return self.versions

        @property
        def is_late(self) -> bool:
            """Whether the user went on to another version meanwhile, which has its own message."""

            return self.versions.last_told is not self

    rows: reactive[tuple[VersionRow, ...]] = reactive(())
    chosen: reactive[int | None] = reactive(None)
    choosing: reactive[bool] = reactive(False)

    # The last thing this list told. The screen hears it a little later.
    last_told: Lit | None = None
    # The version that is lit, or that will be once its row is there. While the rows are replaced
    # no row is lit, and a key that comes then steps from here.
    _wanted: int | None = None

    @property
    def lit_version(self) -> int | None:
        return self._version_of(self.highlighted_child)

    async def watch_rows(self, rows: tuple[VersionRow, ...]) -> None:
        async with self.batch():
            await self.clear()
            # A key can have lit a row while the old ones were on their way out.
            self.index = None
            await self.extend(VersionItem(row) for row in rows)
            # The user can be further than ``chosen``, which only follows when ``Lit`` was heard.
            self._light(self._wanted)
            if self.index is None:
                self._light(self.chosen)

    def watch_chosen(self, chosen: int | None) -> None:
        self._wanted = chosen
        self._light(chosen)

    def _light(self, version: int | None) -> None:
        # The rows of now, which are not the new ones yet while those are on their way.
        versions = [self._version_of(item) for item in self.query_children(VersionItem)]
        has_it = version is not None and version in versions
        self.index = versions.index(version) if has_it else None

    @staticmethod
    def _version_of(item: ListItem | None) -> int | None:
        return item.row.index if isinstance(item, VersionItem) else None

    def watch_choosing(self, choosing: bool) -> None:
        self.disabled = not choosing
        self.set_class(choosing, "-choosing")

    @on(events.Resize)
    def show_lit_version(self) -> None:
        # The list lights it before it knows how much room there is.
        if self.highlighted_child is not None:
            self.scroll_to_widget(self.highlighted_child, animate=False)

    # What the user does. ``Highlighted`` would not do: the list lights rows by itself too, and by
    # the time it comes the user can have gone to another task, where no version is lit.

    def action_cursor_up(self) -> None:
        self._step(-1)

    def action_cursor_down(self) -> None:
        self._step(1)

    def _step(self, by: int) -> None:
        """Go to the version above or below, counted in the rows that the list is to show.

        The rows on screen can be on their way out or in, with none of them lit. A step that is
        counted in those would start at an end of the list.
        """

        versions = [row.index for row in self.rows if row.index is not None]
        if not versions:
            return
        lit = self.lit_version if self.lit_version is not None else self._wanted
        if lit is not None and lit in versions:
            place = min(max(versions.index(lit) + by, 0), len(versions) - 1)
        else:
            place = 0 if by > 0 else len(versions) - 1
        self._light(versions[place])
        self._tell(versions[place])

    @on(ListView.Selected)
    def tell_clicked_version(self, event: ListView.Selected) -> None:
        event.stop()
        self._tell(self._version_of(event.item))

    def _tell(self, version: int | None) -> None:
        if version is not None:
            self._wanted = version
            self.last_told = self.Lit(self, version)
            self.post_message(self.last_told)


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
