"""The slab "Backup": what is open, whether it can be read, and which versions are in it."""

from __future__ import annotations

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.reactive import reactive
from textual.widgets import Label

from ethernity.app.desk.controls import PageProgress
from ethernity.app.desk.parts import Words
from ethernity.app.desk.task_panel import DeskFacts
from ethernity.app.desk.versions_panel import NewestPanel, VersionList, VersionRow, version_rows
from ethernity.app.desk.ways import Way, WayList
from ethernity.tasks.file_summary import format_count
from ethernity.tasks.open_backup import BackupSource, NewestQuestion, OpenBackupSnapshot


class History(VerticalScroll):
    """The versions and the question about the newest one. New lines bring the end into view."""

    def watch_virtual_size(self) -> None:
        self.scroll_end(animate=False)


class SourcePanel(Vertical):
    """The slab at the left, the same for all four tasks."""

    facts: reactive[DeskFacts | None] = reactive(None)
    ways: reactive[tuple[Way, ...]] = reactive(())

    status: reactive[str] = reactive("")
    source_name: reactive[str] = reactive("")
    found: reactive[str] = reactive("")
    rows: reactive[tuple[VersionRow, ...]] = reactive(())
    version: reactive[int | None] = reactive(None)
    choosing: reactive[bool] = reactive(False)
    left_out: reactive[str] = reactive("")
    left_out_detail: reactive[str] = reactive("")
    note: reactive[str] = reactive("")
    question: reactive[NewestQuestion | None] = reactive(None)
    answer: reactive[str] = reactive("")

    def __init__(self) -> None:
        super().__init__(classes="slab source")

    def compose(self) -> ComposeResult:
        with Horizontal(classes="slab-head"):
            yield Label("Backup", classes="slab-title")
            with Horizontal(classes="fact"):
                yield Words(classes="status").data_bind(words=SourcePanel.status)
        yield Words(classes="source-name").data_bind(words=SourcePanel.source_name)
        yield Words(classes="found").data_bind(words=SourcePanel.found)
        with History(can_focus=False):
            yield VersionList().data_bind(
                SourcePanel.rows, SourcePanel.choosing, chosen=SourcePanel.version
            )
            yield Words(classes="left-out").data_bind(words=SourcePanel.left_out)
            yield Words(classes="left-out-detail").data_bind(words=SourcePanel.left_out_detail)
            yield Words(classes="note").data_bind(words=SourcePanel.note)
            yield NewestPanel().data_bind(
                SourcePanel.question, SourcePanel.answer, SourcePanel.ways
            )

    def watch_facts(self, facts: DeskFacts | None) -> None:
        if facts is None:
            return
        snapshot, source = facts.snapshot, facts.source
        self.status = _status_words(facts)
        self.source_name = _name_of(source) if source is not None else "Nothing is open yet"
        self.found = _found_words(snapshot)
        # The version first: the list lights it when it gets the rows.
        self.version = facts.version if facts.task == "restore" else None
        self.choosing = facts.task == "restore" and facts.phase == "open"
        self.rows = (
            version_rows(snapshot, facts.task, asks_newest=facts.asks_newest)
            if snapshot is not None
            else ()
        )
        self.set_class(not self.rows, "-no-versions")
        left_out = snapshot.left_out if snapshot is not None else None
        self.left_out = left_out.words if left_out is not None else ""
        self.left_out_detail = left_out.detail if left_out is not None else ""
        self.note = _note(facts)
        asks = snapshot is not None and facts.asks_newest
        self.question = snapshot.newest_question(facts.task) if snapshot and asks else None
        needs = snapshot is not None and snapshot.needs_newest(facts.task)
        self.answer = (facts.opened.answer_words or "") if needs else ""
        good = facts.phase == "open" and snapshot is not None and not snapshot.unsigned
        self.set_class(good, "-good")
        self.set_class(facts.phase == "failed" or _has_problem(snapshot), "-wrong")


class OpeningPanel(Vertical):
    """In place of a task while nothing is open: the ways to open a backup."""

    ways: reactive[tuple[Way, ...]] = reactive(())

    def compose(self) -> ComposeResult:
        with Vertical(classes="slab"):
            with Horizontal(classes="slab-head"):
                yield Label("Open a backup", classes="slab-title")
            with Vertical(classes="middle"):
                yield Label("Where are its pages?", classes="what")
                yield Label(
                    "Scans or PDFs, in a folder or as files. "
                    "Without them, the text of the recovery guide works too.",
                    classes="why",
                )
                yield WayList().data_bind(OpeningPanel.ways)


class ReadingPanel(Vertical):
    """In place of a task while the backup is being read."""

    ways: reactive[tuple[Way, ...]] = reactive(())
    unlocking: reactive[bool] = reactive(False)

    what: reactive[str] = reactive("")
    why: reactive[str] = reactive("")

    def compose(self) -> ComposeResult:
        with Vertical(classes="slab"):
            with Horizontal(classes="slab-head"):
                yield Label("Opening", classes="slab-title")
            with Vertical(classes="middle"):
                yield Words(classes="what").data_bind(words=ReadingPanel.what)
                yield Words(classes="why").data_bind(words=ReadingPanel.why)
                yield PageProgress()
                yield WayList().data_bind(ReadingPanel.ways)

    def watch_unlocking(self, unlocking: bool) -> None:
        self.what = "Unlocking the backup" if unlocking else "Reading the pages"
        self.why = (
            "This is slow on purpose, so that nobody can try many passphrases. "
            "It can take 15 seconds."
            if unlocking
            else "Every code on them is looked at. Many pages take a while."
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


def _has_problem(snapshot: OpenBackupSnapshot | None) -> bool:
    return snapshot is not None and snapshot.problem is not None


def _status_words(facts: DeskFacts) -> str:
    if facts.snapshot is None:
        return "reading" if facts.phase == "reading" else ""
    return "not readable" if facts.phase == "failed" else facts.snapshot.status


def _found_words(snapshot: OpenBackupSnapshot | None) -> str:
    """What is known of a backup that is still locked."""

    if snapshot is None or snapshot.phase != "locked":
        return ""
    return f"■  {format_count(snapshot.documents, 'backup document')} found"


def _note(facts: DeskFacts) -> str:
    if facts.phase == "locked":
        return "Its versions and files show once it is unlocked."
    if facts.phase in ("reading", "failed"):
        return "Its versions and files show once it is read."
    foreign = facts.snapshot.foreign_documents if facts.snapshot is not None else 0
    return f"{format_count(foreign, 'document')} of another backup, not used" if foreign else ""


__all__ = ["OpeningPanel", "ReadingPanel", "RefusedPanel", "SourcePanel"]
