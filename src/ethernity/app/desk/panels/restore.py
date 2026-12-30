"""Restore: the files of the chosen version, where they go, and what few people need."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from functools import partial
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, ClassVar, Literal

from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.reactive import reactive
from textual.widgets import ContentSwitcher, Input, Label, Tree

from ethernity.app.desk.execution.endings import StoryAct, place_name
from ethernity.app.desk.execution.job import RunJob
from ethernity.app.desk.execution.outcome import RunEnding
from ethernity.app.desk.file_rows import FileRow, format_size
from ethernity.app.desk.opening.backup_snapshot import ChangeWords
from ethernity.app.desk.opening.open_backup import (
    LoadedVersion,
    OpenBackupSnapshot,
)
from ethernity.app.desk.panels.restore_ending import RestoreStories
from ethernity.app.desk.panels.restore_facts import (
    FilesInside,
    changed_files,
    changes_inside,
    check_restore_folder,
    chosen_version,
    files_inside,
    find_files,
    lacking_note,
    new_restore_folder,
    restore_choices,
    restore_folder_in,
    restore_readiness,
    restore_to_run,
    step_restore_choice,
)
from ethernity.app.desk.panels.task import TaskPanel
from ethernity.app.desk.readiness import Readiness
from ethernity.app.desk.widgets.choices import ChoiceRow
from ethernity.app.desk.widgets.controls import FileTree
from ethernity.app.desk.widgets.dialogs import NO_CODES
from ethernity.app.desk.widgets.parts import (
    BackupFiles,
    FindInput,
    Words,
    slab_head,
)
from ethernity.app.desk.widgets.picker import Picker
from ethernity.jobs.restore.service import RestoreRequest
from ethernity.jobs.shared.file_summary import format_count
from ethernity.jobs.shared.issues import TaskIssue

if TYPE_CHECKING:
    from ethernity.app.desk.screens.opened import OpenDesk

# The folder that is used when the user chooses none, the one in use, and what is wrong with that.
_FolderLook = tuple[Path, Path, TaskIssue | None]


class InsideFiles(BackupFiles, inherit_bindings=False):
    """The files of a version, or, while ``flat``, those that were found."""

    BINDINGS = [
        Binding("enter", "locate", "show its folder", key_display="enter"),
        *FileTree.BINDINGS,
    ]

    # Whether the files are so many that they are searched and their folders opened.
    searched: reactive[bool] = reactive(False)

    def allow_focus(self) -> bool:
        """A list that is all in view needs no keys. They are for the versions then."""

        return super().allow_focus() and (self.searched or self.show_vertical_scrollbar)


class RestorePanel(TaskPanel):
    """Restore the version that is chosen in the slab "Backup"."""

    REVIEW_LABEL: ClassVar[str] = "Restore files"
    BINDINGS = [
        Binding("slash", "find", "find", key_display="/"),
        Binding("escape", "close_find", "close find", key_display="esc"),
    ]

    # ``backup`` is the number of the opened backup. ``opened_folders`` has the folders of
    # ``contents`` that were opened, when there are many files. All others are listed at once.
    backup: reactive[int | None] = reactive[int | None](None, init=False)
    version: reactive[LoadedVersion | None] = reactive(None, init=False)
    contents: reactive[FilesInside] = reactive(FilesInside, init=False, bindings=True)
    opened_folders: reactive[frozenset[str]] = reactive(frozenset, init=False)
    view: reactive[Literal["folders", "changes", "find"]] = reactive(
        "folders", init=False, bindings=True
    )
    sought: reactive[str] = reactive("", init=False)

    places: reactive[Mapping[str, str]] = reactive[Mapping[str, str]](dict)
    changes: reactive[Mapping[str, tuple[ChangeWords, ...]]] = reactive[
        Mapping[str, tuple[ChangeWords, ...]]
    ](dict)
    flat: reactive[bool] = reactive(False)
    above_files: reactive[str | None] = reactive(None)
    below_files: reactive[str] = reactive("")
    lacking_files: reactive[str] = reactive("")
    file_words: reactive[str] = reactive("")
    size_words: reactive[str] = reactive("")
    around: reactive[str] = reactive("")
    found_words: reactive[str] = reactive("")

    def __init__(self, id: str | None = None) -> None:
        super().__init__(id=id)
        self._tree = InsideFiles(mode="viewing")
        self._find = FindInput(placeholder="Part of a name", restrict=NO_CODES)
        # The folder that was used last when the user chose none.
        self._usual_folder: Path | None = None
        # The folder that was looked at last, and what is wrong with it.
        self._folder_check: tuple[Path, TaskIssue | None] | None = None

    @property
    def _state(self) -> RestoreRequest:
        """The task, also while another one is in front."""

        return self.desk.tasks.restore

    def compose(self) -> ComposeResult:
        with Vertical(classes="slab files"):
            yield slab_head(
                "Files inside",
                Words().data_bind(words=RestorePanel.file_words),
                Words(classes="size").data_bind(words=RestorePanel.size_words),
            )
            with ContentSwitcher(initial=None).data_bind(current=RestorePanel.above_files):
                yield Words(id="around").data_bind(words=RestorePanel.around)
                with Horizontal(id="find"):
                    yield Label("/", classes="slash")
                    yield self._find
                    yield Words().data_bind(words=RestorePanel.found_words)
            yield self._tree.data_bind(
                RestorePanel.flat,
                RestorePanel.changes,
                facts=RestorePanel.places,
            )
            yield Words(classes="below").data_bind(words=RestorePanel.below_files)
            yield Words(classes="below").data_bind(words=RestorePanel.lacking_files)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        """Offer only the keys that do something now."""

        fits = {
            "find": self.contents.many and self.view != "find",
            "close_find": self.view == "find",
        }
        return fits.get(action, True) and super().check_action(action, parameters)

    # The task

    def show_inputs(self) -> None:
        desk = self.desk
        snapshot = desk.opened.snapshot
        self.backup = desk.opened.number
        self.version = chosen_version(self._state, snapshot) if snapshot is not None else None
        if desk.opened.source is not None:
            state = self._state.model_copy()
            chosen = state.output_path if state.output_path != self._usual_folder else None
            look = partial(_look_at_folder, desk.folder, state)
            self.look_at_folder((desk.folder, chosen), look, self._take_folder)

    def show_bar(self) -> None:
        desk = self.desk
        ready = self._readiness
        path = self._state.output_path if desk.opened.source is not None else None
        self.show_actions(
            ready,
            folder_name=f"{place_name(path.name)}/" if path is not None else "",
            place=path.parent if path is not None else None,
            refusal=(ready.detail or "") if ready is not None and ready.kind == "wrong" else "",
            options=self.option_rows(),
        )
        unsigned = desk.opened.snapshot is not None and desk.opened.snapshot.unsigned
        self.below_files = (ready.detail or "") if unsigned and ready and not ready.blocks else ""
        self.lacking_files = lacking_note(self.version) if self.version is not None else ""

    @property
    def _readiness(self) -> Readiness | None:
        """Whether the files can be restored. None while nobody has looked at the folder."""

        desk = self.desk
        state, check = self._state, self._folder_check
        if self.version is None:
            return restore_readiness(state, desk.opened, None)
        if check is None or check[0] != state.output_path:
            return None
        return restore_readiness(state, desk.opened, check[1])

    # The folder

    def _take_folder(self, look: _FolderLook | None) -> None:
        if look is None:
            # What is known about the folder stays on screen until there is something newer.
            return
        self._usual_folder, used, issue = look
        self._state.take_default_folder(self._usual_folder)
        self._folder_checked(used, issue)
        self.review_again()

    def _folder_checked(self, path: Path, issue: TaskIssue | None) -> None:
        self._folder_check = (path, issue)
        self.show_bar()

    def change_folder(self) -> None:
        path = self._state.output_path
        folder = path.parent if path is not None else None
        self.desk.ask(
            Picker("Restore the files in", takes="folders", chosen=folder), self._restore_in
        )

    def _restore_in(self, paths: tuple[Path, ...] | None) -> None:
        if paths:
            self.choose_folder(paths[0])

    @work(group="choose", exclusive=True, description="Find a place in the chosen folder")
    async def choose_folder(self, chosen: Path) -> None:
        self._state.output_path = await asyncio.to_thread(restore_folder_in, chosen)
        self.show_task()

    # The run

    async def last_look(self) -> RunJob | None:
        desk = self.desk
        state, snapshot = self._state.model_copy(), desk.opened.snapshot
        if snapshot is None:
            return None
        path = state.output_path or desk.folder
        run = await self.look_once_more(
            partial(check_restore_folder, path),
            partial(self._folder_checked, path),
            partial(restore_to_run, state, snapshot),
        )
        return restore_job(run, state, snapshot, desk) if run is not None else None

    def go_on_after(self, ending: RunEnding, act: StoryAct) -> None:
        if act == "choose_folder":
            self.change_folder()

    # The files

    def watch_backup(self) -> None:
        """Forget what was open in the last backup, and that only its changes were listed.

        Another one can have been opened and read while another task was in front. An empty list
        in between makes the tree forget its open folders too.
        """

        self.version = None
        self.view = "folders"

    def watch_version(self, version: LoadedVersion | None) -> None:
        self.contents = files_inside(version) if version is not None else FilesInside()
        self.changes = changes_inside(version) if version is not None else {}
        self._tree.searched = self.contents.many
        # Going from one version to the next keeps the folders open that both have, and the list
        # of changes on.
        self.opened_folders = self.opened_folders.intersection(self.contents.listed)
        if self.view == "find":
            self.view = "folders"
        self._show_files()

    def watch_opened_folders(self) -> None:
        self._show_files()

    def watch_sought(self) -> None:
        self._show_files()

    def watch_view(self) -> None:
        self._show_files()

    def offers_changes(self, *, only: bool) -> bool:
        # A few files are all in view, and so is what is new or changed.
        has_list = self.contents.many and bool(self.changes)
        return has_list and self.view == ("folders" if only else "changes")

    def show_changes(self, *, only: bool) -> None:
        lit = self._tree.lit_row
        self.view = "changes" if only else "folders"
        if not only and lit is not None:
            # The folders around it can be closed, but the one at the top is always listed.
            around = [str(folder) for folder in PurePosixPath(lit.key).parents]
            self._tree.light_first((lit.key, *around))

    def _show_files(self) -> None:
        version = self.version
        # The original has no changes, so it shows its folders while the list of them is on.
        only_changes = self.offers_changes(only=False)
        self.flat = self.view == "find" or only_changes
        count = format_count(len(version.files), "file") if version is not None else ""
        if version is None:
            self.file_words = self.size_words = ""
        elif only_changes:
            self.file_words, self.size_words = f"{len(version.changes)} of {count}", ""
        else:
            self.file_words, self.size_words = f"{count}, ", format_size(version.size)
        if version is not None and self.view == "find":
            self.above_files = "find"
            found = find_files(version, self.sought)
            self.found_words = f"{len(found)} found"
            self._show_flat(found)
        elif version is not None and only_changes:
            self.above_files = "around"
            self._show_flat(changed_files(version))
        else:
            self._show_folders()

    def _show_flat(self, files: tuple[FileRow, ...]) -> None:
        self.places = {row.key: _folder_words(row) for row in files}
        self._tree.listed = {"": files}

    def _show_folders(self) -> None:
        contents = self.contents
        self.above_files = "around" if contents.many else None
        self.places = {}
        self._tree.listed = {
            folder: rows
            for folder, rows in contents.listed.items()
            if not folder or not contents.many or folder in self.opened_folders
        }

    @on(Tree.NodeExpanded)
    def open_folder(self, event: Tree.NodeExpanded[FileRow]) -> None:
        event.stop()
        if event.node.data is not None:
            self.opened_folders |= {event.node.data.key}

    @on(Tree.NodeHighlighted)
    def look_at_file(self, event: Tree.NodeHighlighted[FileRow]) -> None:
        event.stop()
        if (row := event.node.data) is not None:
            self.around = f"{row.key}/" if row.folder else _folder_words(row)

    def action_find(self) -> None:
        self._find.clear()
        self.sought = ""
        self.view = "find"
        self._find.focus()

    @on(Input.Changed)
    def look_for(self, event: Input.Changed) -> None:
        event.stop()
        self.sought = event.value

    def action_close_find(self) -> None:
        self.view = "folders"
        self._tree.focus()

    @on(BackupFiles.Located)
    def show_in_folder(self, event: BackupFiles.Located) -> None:
        event.stop()
        around = [str(folder) for folder in reversed(PurePosixPath(event.row.key).parents)][1:]
        self.opened_folders |= frozenset(around)
        self.view = "folders"
        self._tree.light_inside(around, event.row.key)
        self._tree.focus()

    # The options

    def option_rows(self) -> tuple[ChoiceRow, ...]:
        return restore_choices(self.desk.opened)

    def step_option(self, key: str, step: int) -> TaskIssue | None:
        issue = step_restore_choice(self.desk.opened, key, step)
        self.post_message(self.BackupChanged())
        return issue


def restore_job(
    run: RestoreRequest, state: RestoreRequest, snapshot: OpenBackupSnapshot, desk: OpenDesk
) -> RunJob:
    """What the run screen needs to restore these files. ``run`` is what ``restore_to_run`` made."""

    version = chosen_version(state, snapshot)
    return RunJob(
        task="restore",
        folder=desk.folder,
        state=run,
        stories=RestoreStories.of(state, snapshot, desk.opened.newest_answer),
        secrets=(run.passphrase,),
        restored=version.files if version is not None else (),
        told=frozenset({"RESTORE_UNSIGNED_ALLOWED"}),
        places=(run.output_path,) if run.output_path is not None else (),
        here=desk.here,
    )


def _look_at_folder(start: Path, state: RestoreRequest) -> _FolderLook:
    """Find the usual folder beside the backup, and look at the one that will be used.

    ``state`` is a copy of the task. Only the task knows if the user chose the folder it has.
    """

    usual = new_restore_folder(start)
    state.take_default_folder(usual)
    used = state.output_path or usual
    return usual, used, check_restore_folder(used)


def _folder_words(row: FileRow) -> str:
    folder, slash, _ = row.key.rpartition("/")
    return f"{folder}{slash}"


__all__ = ["RestorePanel", "restore_job"]
