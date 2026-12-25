"""Restore: the files of the chosen version, where they go, and what few people need."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from functools import partial
from pathlib import Path, PurePosixPath
from typing import ClassVar, Literal

from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.reactive import reactive
from textual.widgets import ContentSwitcher, Input, Label, Tree

from ethernity.app.desk.controls import FileTree
from ethernity.app.desk.dialogs import NO_CODES, DeskDialog
from ethernity.app.desk.parts import BackupFiles, FindInput, Words, changed_words, slab_head
from ethernity.app.desk.picker import Picker
from ethernity.app.desk.run_screen import RunJob
from ethernity.app.desk.task_panel import (
    BarFacts,
    DeskFacts,
    Review,
    TaskPanel,
    list_backups,
)
from ethernity.tasks.backup_files import describe_backup_files
from ethernity.tasks.choices import ChoiceRow
from ethernity.tasks.endings import StoryAct, place_name
from ethernity.tasks.endings.restore import RestoreStories
from ethernity.tasks.file_scan import FileRow, format_size
from ethernity.tasks.file_summary import format_count
from ethernity.tasks.models import TaskIssue
from ethernity.tasks.open_backup import (
    LoadedVersion,
    OpenBackupSnapshot,
)
from ethernity.tasks.readiness import Readiness
from ethernity.tasks.restore import (
    FilesInside,
    RestoreTaskState,
    check_restore_folder,
    chosen_version,
    files_inside,
    files_to_restore,
    find_files,
    new_restore_folder,
    restore_choices,
    restore_folder_in,
    restore_readiness,
    restore_to_run,
    step_restore_choice,
)
from ethernity.tasks.run_ending import RunEnding
from ethernity.tasks.task_types import require_state

_BUTTON = "Restore files"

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
    """Restore the version that is chosen in the slab "Backup".

    ``check_folder`` finds out in a worker whether the files can be saved.
    """

    HAS_OPTIONS: ClassVar[bool] = True
    BINDINGS = [
        Binding("slash", "find", "find", key_display="/"),
        Binding("escape", "close_find", "close find", key_display="esc"),
    ]

    # ``opened_folders`` has the folders of ``contents`` that were opened, when there are many
    # files. All others are listed at once.
    version: reactive[LoadedVersion | None] = reactive(None, init=False)
    contents: reactive[FilesInside] = reactive(FilesInside, init=False, bindings=True)
    opened_folders: reactive[frozenset[str]] = reactive(frozenset, init=False)
    view: reactive[Literal["folders", "find"]] = reactive("folders", init=False, bindings=True)
    sought: reactive[str] = reactive("", init=False)

    rows: reactive[tuple[FileRow, ...]] = reactive(())
    inside: reactive[Mapping[str, tuple[FileRow, ...]]] = reactive[
        Mapping[str, tuple[FileRow, ...]]
    ](dict)
    places: reactive[Mapping[str, str]] = reactive[Mapping[str, str]](dict)
    flat: reactive[bool] = reactive(False)
    above_files: reactive[str | None] = reactive(None)
    below_files: reactive[str] = reactive("")
    file_words: reactive[str] = reactive("")
    size_words: reactive[str] = reactive("")
    around: reactive[str] = reactive("")
    found_words: reactive[str] = reactive("")

    def __init__(
        self,
        id: str | None = None,
        *,
        check_folder: Callable[[Path], TaskIssue | None] = check_restore_folder,
    ) -> None:
        super().__init__(id=id)
        self._check_folder = check_folder
        self._tree = InsideFiles(mode="viewing")
        self._find = FindInput(placeholder="Part of a name", restrict=NO_CODES)
        # The folder that was used last when the user chose none.
        self._usual_folder: Path | None = None
        # The folder that was looked at last, and what is wrong with it.
        self._folder_check: tuple[Path, TaskIssue | None] | None = None

    @property
    def _state(self) -> RestoreTaskState:
        """The task, also while another one is in front."""

        assert self.facts is not None
        return require_state(self.facts.read_states()["restore"], RestoreTaskState)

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
                RestorePanel.rows,
                RestorePanel.inside,
                RestorePanel.flat,
                facts=RestorePanel.places,
            )
            yield Words(classes="below").data_bind(words=RestorePanel.below_files)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        """Offer only the keys that do something now."""

        fits = {
            "find": self.contents.many and self.view != "find",
            "close_find": self.view == "find",
        }
        return fits.get(action, True) and super().check_action(action, parameters)

    # The task

    def show_task(self) -> None:
        if (facts := self.facts) is None:
            return
        snapshot = facts.snapshot
        self.version = chosen_version(self._state, snapshot) if snapshot is not None else None
        if facts.source is not None:
            state = self._state.model_copy()
            chosen = state.output_path if state.output_path != self._usual_folder else None
            look = partial(_look_at_folder, facts.folder, state, self._check_folder)
            self.look_at_folder((facts.folder, chosen), look, self._take_folder)
        self._show_bar()
        self.review_again()

    def _show_bar(self) -> None:
        if (facts := self.facts) is None:
            return
        readiness, path = self._readiness(facts), self._state.output_path
        changed, value = changed_words(restore_choices(facts.opened))
        has_place = facts.source is not None and path is not None
        wrong = readiness is not None and readiness.kind == "wrong"
        way_out = readiness.way_out if readiness is not None else None
        can_go_on = readiness is not None and not readiness.blocks
        self.bar = BarFacts(
            readiness=readiness,
            button=way_out.label if way_out is not None else _BUTTON,
            letter="w" if way_out is not None else "r" if can_go_on else "",
            way_out=way_out is not None,
            folder_name=f"{place_name(path.name)}/" if has_place and path is not None else "",
            place=path.parent if has_place and path is not None else None,
            refusal=(readiness.detail or "") if readiness is not None and wrong else "",
            changed=changed,
            value=value,
        )
        unsigned = facts.snapshot is not None and facts.snapshot.unsigned
        self.below_files = (readiness.detail or "") if can_go_on and unsigned and readiness else ""

    def _readiness(self, facts: DeskFacts) -> Readiness | None:
        """Whether the files can be restored. None while nobody has looked at the folder."""

        state, check = self._state, self._folder_check
        if self.version is None:
            return restore_readiness(state, facts.opened, None)
        if check is None or check[0] != state.output_path:
            return None
        return restore_readiness(state, facts.opened, check[1])

    # The folder

    def _take_folder(self, look: _FolderLook | None) -> None:
        if look is None:
            # What is known about the folder stays on screen until there is something newer.
            return
        self._usual_folder, used, issue = look
        self._state.take_default_folder(self._usual_folder)
        self._folder_check = (used, issue)
        self._show_bar()
        self.review_again()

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

    def go_on(self) -> None:
        if self.bar.way_out:
            self.change_folder()
        else:
            self.ask_for_review()

    @property
    def can_review(self) -> Review:
        if self.version is None:
            return "no"
        # A folder that was chosen just now is still being looked at.
        if self.bar.readiness is None:
            return "later"
        return "now" if self.bar.letter == "r" else "no"

    async def last_look(self, facts: DeskFacts) -> RunJob | None:
        state, snapshot = self._state.model_copy(), facts.snapshot
        if snapshot is None:
            return None
        path = state.output_path or facts.folder
        self._folder_check = (path, await asyncio.to_thread(self._check_folder, path))
        self._show_bar()
        if self.bar.way_out:
            return None
        run = await self.look_once_more(facts, partial(restore_to_run, state, snapshot))
        return restore_job(run, state, snapshot, facts) if run is not None else None

    def go_on_after(self, ending: RunEnding, act: StoryAct) -> None:
        if act == "choose_folder":
            self.change_folder()

    # The files

    def watch_version(self, version: LoadedVersion | None) -> None:
        self.contents = files_inside(version) if version is not None else FilesInside()
        self._tree.searched = self.contents.many
        self.file_words = f"{format_count(len(version.files), 'file')}, " if version else ""
        self.size_words = format_size(version.size) if version else ""
        self.opened_folders = frozenset()
        self.view = "folders"
        self._show_files()

    def watch_opened_folders(self) -> None:
        self._show_files()

    def watch_sought(self) -> None:
        self._show_files()

    def watch_view(self) -> None:
        self.flat = self.view == "find"
        self._show_files()

    def _show_files(self) -> None:
        contents = self.contents
        if self.view == "find" and self.version is not None:
            self.above_files = "find"
            found = find_files(self.version, self.sought)
            self.found_words = f"{len(found)} found"
            self.places = {row.key: _folder_words(row) for row in found}
            self.inside = {}
            self.rows = found
            return
        self.above_files = "around" if contents.many else None
        self.places = {}
        self.inside = {
            folder: rows
            for folder, rows in contents.listed.items()
            if folder and (not contents.many or folder in self.opened_folders)
        }
        self.rows = contents.rows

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
        assert self.facts is not None
        return restore_choices(self.facts.opened)

    def step_option(self, key: str, step: int) -> TaskIssue | None:
        assert self.facts is not None
        issue = step_restore_choice(self.facts.opened, key, step)
        self.post_message(self.BackupChanged())
        return issue

    def ask_option(self, key: str) -> DeskDialog[tuple[Path, ...]]:
        assert self.facts is not None
        source, start = self.facts.opened.source, self.facts.folder
        if key == "signatures":
            apart = (source.signature_text or source.signature_codes) if source else None
            return Picker(
                "Read the signatures from",
                takes="files",
                start=start,
                chosen=apart,
                nothing="The backup",
            )
        return Picker(
            "Read the backup from",
            several=True,
            start=start,
            nothing="Type its text",
            read_folder=list_backups,
            describe=describe_backup_files,
        )

    def store_option(self, key: str, paths: tuple[Path, ...]) -> TaskIssue | None:
        assert self.facts is not None
        if key == "signatures":
            self.take_signatures(self.facts.opened, paths)
        else:
            self.take_source(self.facts.opened, paths)
        return None


def restore_job(
    run: RestoreTaskState, state: RestoreTaskState, snapshot: OpenBackupSnapshot, facts: DeskFacts
) -> RunJob:
    """What the run screen needs to restore these files. ``run`` is what ``restore_to_run`` made."""

    version = chosen_version(state, snapshot)
    return RunJob(
        task="restore",
        folder=facts.folder,
        state=run,
        stories=RestoreStories.of(state, snapshot, facts.answer),
        secrets=(run.passphrase,),
        files=files_to_restore(state, snapshot),
        inside=files_inside(version).listed if version is not None else {},
        told=frozenset({"RESTORE_UNSIGNED_ALLOWED"}),
        places=(run.output_path,) if run.output_path is not None else (),
        here=facts.here,
    )


def _look_at_folder(
    start: Path, state: RestoreTaskState, check: Callable[[Path], TaskIssue | None]
) -> _FolderLook:
    """Find the usual folder beside the backup, and look at the one that will be used.

    ``state`` is a copy of the task. Only the task knows if the user chose the folder it has.
    """

    usual = new_restore_folder(start)
    state.take_default_folder(usual)
    used = state.output_path or usual
    return usual, used, check(used)


def _folder_words(row: FileRow) -> str:
    folder, slash, _ = row.key.rpartition("/")
    return f"{folder}{slash}"


__all__ = ["RestorePanel", "restore_job"]
