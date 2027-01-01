"""Rebuild: one new backup of everything in the opened one, and what becomes of its passphrase."""

from __future__ import annotations

from functools import partial
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.reactive import reactive
from textual.widgets import Button, Label, Tree

from ethernity.app.desk.execution.attempt import Attempt
from ethernity.app.desk.execution.endings import StoryAct, place_name
from ethernity.app.desk.execution.job import RunJob
from ethernity.app.desk.execution.outcome import RunEnding
from ethernity.app.desk.file_rows import FileRow, format_size
from ethernity.app.desk.opening.open_backup import OpenBackupSnapshot
from ethernity.app.desk.panels.print_task import PrintPanel
from ethernity.app.desk.panels.rebuild_ending import RebuildStories
from ethernity.app.desk.panels.rebuild_facts import (
    BACKUP_NOT_READ,
    PAGES_NOT_COUNTED,
    RebuildCount,
    check_rebuild_folder,
    count_rebuild,
    documents_to_rebuild,
    left_out_note,
    newest_fingerprint,
    read_contents,
    rebuild_choices,
    rebuild_count_key,
    rebuild_preview,
    rebuild_readiness,
    rebuild_to_run,
    rebuilt_names,
    step_rebuild_choice,
)
from ethernity.app.desk.panels.restore_facts import FilesInside, files_inside
from ethernity.app.desk.preferences import SettingsTaskState
from ethernity.app.desk.printing.drawing import DrawPage
from ethernity.app.desk.printing.page_plan import PagePlan
from ethernity.app.desk.readiness import Readiness
from ethernity.app.desk.widgets.choices import ChoiceRow
from ethernity.app.desk.widgets.controls import FileTree
from ethernity.app.desk.widgets.parts import BarButton, Words, slab_head
from ethernity.app.desk.widgets.picker import Picker
from ethernity.app.desk.widgets.print_preview import PrintPreview
from ethernity.core.execution_control import ExecutionControl
from ethernity.jobs.rebuild.policy import RebuildSheets
from ethernity.jobs.rebuild.request import RebuildRequest
from ethernity.jobs.shared.backup_facts import RECOMMENDED_RECOVERY
from ethernity.jobs.shared.file_summary import format_count
from ethernity.jobs.shared.issues import JobIssue
from ethernity.jobs.shared.kept_size import KeptSize
from ethernity.jobs.shared.output_checks import planned_backup_output

if TYPE_CHECKING:
    from ethernity.app.desk.screens.opened import OpenDesk

_WITH_SHEETS = RebuildSheets(RECOMMENDED_RECOVERY)


class RebuildPanel(PrintPanel[RebuildRequest, RebuildCount]):
    """What goes into the new backup, and what is printed.

    ``bare`` is True when the old backup has no sheets. Then the passphrase is printed in the new
    guide, and the user has to agree to that first. The answer applies to this version only.
    """

    BINDINGS = [
        Binding("a", "load_old_sheet", "load old shard"),
        Binding("g", "print_in_guide", "print in guide"),
    ]

    bare: reactive[bool] = reactive(False, toggle_class="-bare", bindings=True)
    agreed_for: reactive[str | None] = reactive(None, toggle_class="-agreed", bindings=True)
    old_sheets: reactive[str] = reactive("")

    contents: reactive[FilesInside] = reactive(FilesInside)
    file_words: reactive[str] = reactive("")
    left_out: reactive[str] = reactive("")
    size_words: reactive[str] = reactive("")

    def __init__(self, id: str | None = None) -> None:
        super().__init__(id=id)
        self._tree = FileTree(mode="viewing")
        self._preview = PrintPreview(planned=True)
        self._kept_size = KeptSize()

    def compose(self) -> ComposeResult:
        with Vertical(classes="contents"):
            with Vertical(classes="slab key"):
                yield slab_head("Key", Words().data_bind(words=RebuildPanel.old_sheets))
                yield Label("Your passphrase will be printed in the guide.", classes="printed")
                yield Label("That guide then opens the whole backup by itself.", classes="why")
                with Horizontal(classes="answer"):
                    yield Label("a", classes="letter")
                    yield Button("Load an old shard", classes="load")
                yield Label("then you get new shards", classes="then")
                with Horizontal(classes="answer print"):
                    yield Label("g", classes="letter")
                    yield Button("Print it in the guide", classes="agree")
                yield Label("You said it may be printed.", classes="agreed")
            with Vertical(classes="slab files"):
                yield slab_head(
                    "Files inside",
                    Words(classes="count").data_bind(words=RebuildPanel.file_words),
                    Words().data_bind(words=RebuildPanel.size_words),
                )
                yield self._tree
                yield Words(classes="below").data_bind(words=RebuildPanel.left_out)
        yield self._preview

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        """Offer the answers about the passphrase only while there is a question."""

        fits = {"load_old_sheet": self.bare, "print_in_guide": self.bare and not self.agreed_for}
        return fits.get(action, True) and super().check_action(action, parameters)

    def current_request(self) -> RebuildRequest:
        return self.desk.tasks.rebuild

    @property
    def _settings(self) -> SettingsTaskState:
        return self.desk.tasks.settings

    # What is on screen

    def watch_request(self) -> None:
        desk = self.desk
        state, snapshot = self.request, desk.opened.snapshot
        if snapshot is not None and snapshot.newest is not None:
            newest = snapshot.newest
            self.contents = files_inside(newest)
            self.file_words = f"{format_count(len(newest.files), 'file')}, "
            self.size_words = format_size(newest.size)
            self.left_out = left_out_note(snapshot)
            waiting = snapshot.sheet_count("passphrase")
            self.old_sheets = waiting.words if waiting is not None else "no old shards"
        if snapshot is None or newest_fingerprint(snapshot) != self.agreed_for:
            self.agreed_for = None
        if (usable := self._usable) is not None:
            self.layout_key = rebuild_count_key(state, usable, self._settings)
        if desk.opened.source is not None:
            state, folder = state.model_copy(), self._folder
            look = partial(check_rebuild_folder, state, folder)
            self.look_at_folder((folder, state.backup_folder), look, self.take_folder_issue)
        self.bare = self._usable is not None and self._sheets.passphrase_is_printed

    @property
    def _usable(self) -> OpenBackupSnapshot | None:
        """The opened backup, if it can be rebuilt."""

        snapshot = self.desk.opened.snapshot
        return snapshot if snapshot is not None and snapshot.refusal("rebuild") is None else None

    @property
    def _sheets(self) -> RebuildSheets:
        return self._usable.rebuild_sheets if self._usable is not None else _WITH_SHEETS

    @property
    def _plan(self) -> PagePlan:
        plan = self.count.plan if self.count is not None else None
        return plan or documents_to_rebuild(self.request)

    @property
    def _counts_again(self) -> bool:
        """Whether the pages were not counted, for a reason that can be gone by now."""

        count = self.count
        return self._usable is not None and count is not None and count.can_be_tried_again

    @property
    def _folder(self) -> Path:
        return self.request.output_dir or self.desk.folder

    @property
    def _readiness(self) -> Readiness:
        desk = self.desk
        return rebuild_readiness(
            desk.opened.snapshot,
            self.count,
            agreed_for=self.agreed_for,
            asks_newest=desk.opened.asks_newest("rebuild"),
            folder_check=self.folder_issue,
        )

    def show_bar(self) -> None:
        ready = self._readiness
        refusal = (ready.detail or "") if ready.kind == "wrong" else ""
        button = None
        if ready.way_out is None and self._counts_again:
            button = BarButton("Count again", "r", self.activate)
        self.show_actions(
            ready,
            button=button,
            folder_name=f"{place_name(planned_backup_output(self._folder).name)}/",
            place=self._folder,
            refusal=refusal,
            options=() if refusal else self.option_rows(),
        )

    # The passphrase

    def watch_bare(self, bare: bool) -> None:
        if bare:
            # The guide is the paper that this is about.
            self._preview.select("guide")

    @on(Button.Pressed, ".load")
    def load_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.action_load_old_sheet()

    @on(Button.Pressed, ".agree")
    def agree_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.action_print_in_guide()

    def action_load_old_sheet(self) -> None:
        self.post_message(self.SheetsAsked())

    def action_print_in_guide(self) -> None:
        if self.bare and self._usable is not None:
            self.agreed_for = newest_fingerprint(self._usable)
            self.show_bar()

    # The files

    def watch_contents(self, contents: FilesInside) -> None:
        # Many files are listed only once their folder is opened.
        self._tree.listed = {"": contents.rows} if contents.many else contents.listed

    @on(Tree.NodeExpanded)
    def list_folder(self, event: Tree.NodeExpanded[FileRow]) -> None:
        event.stop()
        folder = event.node.data.key if event.node.data is not None else ""
        if folder and folder not in self._tree.listed:
            self._tree.listed = {**self._tree.listed, folder: self.contents.listed.get(folder, ())}

    # The pages

    async def count_pages(
        self, state: RebuildRequest, snapshot: OpenBackupSnapshot
    ) -> RebuildCount:
        count = RebuildCount(problem=BACKUP_NOT_READ)
        with Attempt():
            async with self.desk.opened.turn:
                # Not ``rebuild_to_run``: that looks at every page for sheets, for the run.
                contents = await ExecutionControl().run_in_thread(partial(read_contents, state))
            count = RebuildCount(problem=PAGES_NOT_COUNTED)
            count = await ExecutionControl().run_in_thread(
                partial(count_rebuild, state, snapshot, contents, kept=self._kept_size)
            )
        return count

    def show_preview(self) -> None:
        counting = self._usable is not None and self.count is None
        state, sheets = self.request, self._sheets
        rows, documents = rebuild_preview(self._plan, sheets, counting=counting)
        self._preview.show_plan(rows, documents, _drawing(state, sheets))

    def change_folder(self) -> None:
        self.desk.ask(
            Picker("Save the backup in", takes="folders", chosen=self._folder), self.save_in
        )

    def option_rows(self) -> tuple[ChoiceRow, ...]:
        return rebuild_choices(self.request, self.desk.opened, self._settings)

    def step_option(self, key: str, step: int) -> JobIssue | None:
        with self.edit() as state:
            return step_rebuild_choice(state, key, step, self._settings)

    # The run

    async def last_look(self) -> RunJob | None:
        desk = self.desk
        state, snapshot, plan = self.request.validated_snapshot(), self._usable, self._plan
        if snapshot is None:
            return None
        # A reviewed set of shards can disappear before execution. Never authorize that
        # fallback, and pin a consented guide to the reviewed version.
        if self.agreed_for and self.agreed_for == newest_fingerprint(snapshot) and self.bare:
            state.allow_printed_passphrase = True
            state.expected_head_doc_hash = self.agreed_for
        folder = state.output_dir or desk.folder
        run = await self.look_once_more(
            partial(check_rebuild_folder, state, folder),
            self.take_folder_issue,
            partial(rebuild_to_run, state, folder),
        )
        return rebuild_job(run, snapshot, plan, desk) if run is not None else None

    def go_on_after(self, ending: RunEnding, act: StoryAct) -> None:
        if act == "choose_folder":
            self.change_folder()
        elif act == "larger_codes":
            self.more_options()


def rebuild_job(
    run: RebuildRequest, snapshot: OpenBackupSnapshot, plan: PagePlan, desk: OpenDesk
) -> RunJob:
    """What the run screen needs to look at this backup once more and to make it."""

    sheets = snapshot.rebuild_sheets
    return RunJob(
        task="rebuild",
        folder=desk.folder,
        state=run,
        stories=RebuildStories.of(run, snapshot, plan),
        secrets=(run.inputs.passphrase,),
        plan=plan,
        draw=_drawing(run, sheets),
        told=frozenset({"REBUILD_STALE_SOURCE_ACCEPTED"}),
        names=rebuilt_names(sheets),
        here=desk.here,
        needed=0 if sheets.recovery is None else sheets.recovery.required,
        tested=partial(_files_to_test, snapshot),
    )


def _files_to_test(snapshot: OpenBackupSnapshot) -> list[tuple[str, int]]:
    """The name and the size of every file of the backup, the largest first."""

    newest = snapshot.newest
    files = () if newest is None else newest.files
    return sorted(((PurePosixPath(path).name, size) for path, size in files), key=_by_size)


def _by_size(file: tuple[str, int]) -> tuple[int, str]:
    return -file[1], file[0]


def _drawing(state: RebuildRequest, sheets: RebuildSheets) -> DrawPage:
    """What draws a PDF of this backup, with the design and the paper of now."""

    return DrawPage(
        state.design,
        state.paper_size,
        "rebuild",
        recovery=sheets.recovery or RECOMMENDED_RECOVERY,
        signing=sheets.signing_key or RECOMMENDED_RECOVERY,
        guide_holds_passphrase=sheets.passphrase_is_printed,
    )


__all__ = ["RebuildPanel", "rebuild_job"]
