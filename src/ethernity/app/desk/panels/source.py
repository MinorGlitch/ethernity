"""The slab "Backup": what is open, whether it can be read, and which versions are in it."""

from __future__ import annotations

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.reactive import reactive
from textual.widgets import Label

from ethernity.app.desk.opening.backup_snapshot import BackupSource, OpenBackupSnapshot, Way
from ethernity.app.desk.opening.open_backup import OpenBackup, OpenTask
from ethernity.app.desk.panels.versions import VersionList, version_rows
from ethernity.app.desk.widgets.parts import Words
from ethernity.app.desk.widgets.ways import WayList
from ethernity.jobs.shared.file_summary import format_count


class History(VerticalScroll):
    """The versions and the question about the newest one. New lines bring the end into view."""

    def watch_virtual_size(self) -> None:
        self.scroll_end(animate=False)


class NewestPanel(Vertical):
    """The area that gets focus when the newest version needs an answer."""


class SourcePanel(Vertical):
    """The slab at the left, the same for all four tasks."""

    ways: reactive[tuple[Way, ...]] = reactive(())

    def __init__(self) -> None:
        super().__init__(classes="slab source")
        self._status = Words(classes="status")
        self._source_name = Words(classes="source-name")
        self._found = Words(classes="found")
        self._versions = VersionList()
        self._left_out = Words(classes="left-out")
        self._left_out_detail = Words(classes="left-out-detail")
        self._note = Words(classes="note")
        self._question = Words(classes="question")
        self._detail = Words(classes="detail")
        self._answered = Words(classes="answered")

    def compose(self) -> ComposeResult:
        with Horizontal(classes="slab-head"):
            yield Label("Backup", classes="slab-title")
            with Horizontal(classes="fact"):
                yield self._status
        yield self._source_name
        yield self._found
        with History(can_focus=False):
            yield self._versions
            yield self._left_out
            yield self._left_out_detail
            yield self._note
            with NewestPanel():
                yield self._question
                yield self._detail
                yield self._answered
                with Horizontal(classes="answers"):
                    yield WayList(open_question=True).data_bind(SourcePanel.ways)

    def show_source(
        self, opened: OpenBackup, task: OpenTask, version: int | None, asks: bool
    ) -> None:
        snapshot, source = opened.snapshot, opened.source
        self._status.words = _status_words(opened)
        self._source_name.words = _name_of(source) if source is not None else "Nothing is open yet"
        self._found.words = _found_words(snapshot)
        # The version first: the list lights it when it gets the rows.
        self._versions.chosen = version
        self._versions.choosing = task == "restore" and opened.phase == "open"
        self._versions.rows = (
            version_rows(snapshot, task, asks_newest=asks) if snapshot is not None else ()
        )
        self.set_class(not self._versions.rows, "-no-versions")
        left_out = snapshot.left_out if snapshot is not None else None
        self._left_out.words = left_out.words if left_out is not None else ""
        self._left_out_detail.words = left_out.detail if left_out is not None else ""
        self._note.words = _note(opened)
        question = snapshot.newest_question(task) if snapshot and asks else None
        self._question.words = question.words if question is not None else ""
        self._detail.words = question.detail if question is not None else ""
        needs = snapshot is not None and snapshot.needs_newest(task)
        self._answered.words = (opened.answer_words or "") if needs else ""
        good = opened.phase == "open" and snapshot is not None and not snapshot.unsigned
        self.set_class(good, "-good")
        self.set_class(
            opened.phase == "failed" or (snapshot is not None and snapshot.problem is not None),
            "-wrong",
        )


class RefusedPanel(Vertical):
    """In place of a task that can't use this backup: the reason."""

    reason: reactive[str] = reactive("")
    ways: reactive[tuple[Way, ...]] = reactive(())

    def compose(self) -> ComposeResult:
        with Vertical(classes="slab"):
            with Horizontal(classes="slab-head"):
                yield Label("Not with this backup", classes="slab-title")
            with Vertical(classes="middle"):
                yield Words(classes="what").data_bind(words=RefusedPanel.reason)
                yield Label("The other tasks are in the first line.", classes="why")
                yield WayList().data_bind(RefusedPanel.ways)


def _name_of(source: BackupSource) -> str:
    if len(source.paths) != 1:
        return source.name
    name = source.paths[0].name
    return f"{name}/" if source.form == "folder" else name


def _status_words(opened: OpenBackup) -> str:
    if opened.snapshot is None:
        return "reading" if opened.phase == "reading" else ""
    return "not readable" if opened.phase == "failed" else opened.snapshot.status


def _found_words(snapshot: OpenBackupSnapshot | None) -> str:
    """What is known of a backup that is still locked."""

    if snapshot is None or snapshot.phase != "locked":
        return ""
    return f"■  {format_count(snapshot.documents, 'backup document')} found"


def _note(opened: OpenBackup) -> str:
    if opened.phase == "locked":
        return "Its versions and files show once it is unlocked."
    if opened.phase in ("reading", "failed"):
        return "Its versions and files show once it is read."
    foreign = opened.snapshot.foreign_documents if opened.snapshot is not None else 0
    return f"{format_count(foreign, 'document')} of another backup, not used" if foreign else ""


__all__ = ["RefusedPanel", "SourcePanel"]
