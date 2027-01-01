"""The file browser on New backup. Folder contents are read on demand."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Mapping
from dataclasses import replace
from functools import partial
from itertools import islice
from pathlib import Path
from typing import Literal

from textual import on, work
from textual.containers import Horizontal, Vertical
from textual.reactive import reactive
from textual.widgets import ContentSwitcher, Input, Label, ProgressBar, Tree

from ethernity.app.desk import file_scan
from ethernity.app.desk.file_rows import (
    FileRow,
    format_size,
    is_large_backup,
    list_folder,
    measured_row,
    with_shares,
)
from ethernity.app.desk.file_scan import InputMeasure, files_in, measure_input
from ethernity.app.desk.printing.page_plan import BackupCount
from ethernity.app.desk.task_types import TaskModels
from ethernity.app.desk.widgets.dialogs import NO_CODES
from ethernity.app.desk.widgets.parts import BackupFiles, FindInput, Words, slab_head
from ethernity.app.path_selection import picker_root
from ethernity.core.bounds import MAX_MANIFEST_FILES
from ethernity.core.execution_control import ExecutionControl
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.shared.file_summary import display_path, format_count

Folders = Mapping[str, tuple[FileRow, ...]]
View = Literal["folders", "biggest", "find"]


def starting_folder(paths: tuple[Path, ...]) -> Path:
    try:
        if paths:
            common = os.path.commonpath([item.parent for item in paths])
            return picker_root([Path(common)])
        return picker_root([])
    except (ValueError, OSError):
        return Path.home()


def flat_files(marked: tuple[Path, ...], opened: Folders, root: Path) -> tuple[FileRow, ...]:
    """Merge fresh sizes into the visible files. Only readable entries consume the scan limit."""
    files = {r.key: r for rows in opened.values() for r in rows if not r.folder}
    readable = (item for item in files_in(marked) if item.problem is None)
    for item in islice(readable, MAX_MANIFEST_FILES):
        path = item.path
        files[str(path)] = FileRow(key=str(path), name=path.name, size=item.size, folder=False)

    def labelled(row: FileRow) -> FileRow:
        path = Path(row.key)
        parent = path.parent
        name = path.name
        if parent != root:
            where = (
                parent.relative_to(root) if parent.is_relative_to(root) else display_path(parent)
            )
            name += f"  in {where}/"
        return replace(row, name=name)

    ordered = sorted(files.values(), key=lambda row: (-(row.size or 0), row.key))
    return tuple(map(labelled, ordered))


def marked_rows(
    folders: Folders,
    request: BackupRequest,
    count: BackupCount | None,
    sizes: Mapping[str, InputMeasure],
) -> dict[str, tuple[FileRow, ...]]:
    """Compare file sizes across all open folders, keeping each row under its parent."""
    marks = file_scan.MarkLookup(request.marked)
    problem = count.measure.problem if count and count.measure else None
    affected = set(count.problem_paths) if problem and count else set()

    def annotate(row: FileRow) -> FileRow:
        path = Path(row.key)
        if row.key in sizes:
            row = measured_row(row, sizes[row.key])
        if path in affected:
            row = replace(row, problem=problem)
        return replace(row, marked=marks.state(path))

    annotated = (annotate(row) for group in folders.values() for row in group)
    shared = iter(with_shares(annotated, opened=folders))
    return {key: tuple(islice(shared, len(group))) for key, group in folders.items()}


class FilePane(Vertical):
    folder: reactive[Path] = reactive(Path, init=False)
    view: reactive[View] = reactive("folders", init=False, bindings=True)
    large = reactive(False, bindings=True)

    def __init__(self, tasks: TaskModels) -> None:
        self.tasks = tasks
        self.opened: dict[str, tuple[FileRow, ...]] = {}
        self.sizes: dict[str, InputMeasure] = {}
        self.flat: tuple[FileRow, ...] = ()
        self.count: BackupCount | None = None
        self.browser = BackupFiles()
        self.total_files = Words()
        self.total_size = Words(classes="size")
        self.empty = Words(classes="below")
        self.search = FindInput(placeholder="Part of a name", restrict=NO_CODES)
        self.matches = Words()
        self.meter = ProgressBar(show_percentage=False, show_eta=False)
        self.capacity = Words()
        self.header = ContentSwitcher(
            Horizontal(self.meter, self.capacity, id="fit"),
            Horizontal(Label("/", classes="slash"), self.search, self.matches, id="find"),
            initial=None,
        )
        super().__init__(
            slab_head("Files", self.total_files, self.total_size),
            self.header,
            self.browser,
            self.empty,
            classes="slab files",
        )

    def on_mount(self) -> None:
        self.browse()

    @on(BackupFiles.Located)
    def locate(self, event: BackupFiles.Located) -> None:
        self.browse(Path(event.row.key))

    @work(exclusive=True, group="folders", description="Read the starting folder")
    async def browse(self, target: Path | None = None) -> None:
        if target is None:
            self.folder = await asyncio.to_thread(starting_folder, self.tasks.backup.marked)
            await self._read(self.folder)
            return
        if not target.is_relative_to(self.folder):
            self.folder = target.parent
        parents = [p for p in reversed(target.parents) if p.is_relative_to(self.folder)]
        for parent in parents:
            await self._read(parent)
        self.view = "folders"
        self.browser.light_inside(map(str, parents[1:]), str(target))
        self.browser.focus()

    @on(Tree.NodeExpanded)
    @work(group="inside", description="Read the opened folder")
    async def read_children(self, event: Tree.NodeExpanded[FileRow]) -> None:
        if event.node.data:
            await self._read(Path(event.node.data.key))

    async def _read(self, folder: Path) -> None:
        key = str(folder)
        if key in self.opened:
            return
        listing = await asyncio.to_thread(list_folder, folder, self.tasks.backup.marked)
        self.opened[key] = listing.rows
        parent = str(folder.parent)
        if listing.problem and parent in self.opened:
            self.opened[parent] = tuple(
                replace(row, problem=listing.problem) if row.key == key else row
                for row in self.opened[parent]
            )
        self.measure_folders()
        self._rows()

    @work(exclusive=True, group="measure")
    async def measure_folders(self) -> None:
        """Never scan a whole home directory just because it is visible."""
        lookup = file_scan.MarkLookup(self.tasks.backup.marked)
        control = ExecutionControl()
        for rows in tuple(self.opened.values()):
            for row in rows:
                if not row.folder or row.key in self.sizes:
                    continue
                path = Path(row.key)
                if row.key in self.opened or lookup.state(path) == "yes":
                    self.sizes[row.key] = await control.run_in_thread(partial(measure_input, path))
                    self._rows()

    def show_count(self, count: BackupCount) -> None:
        self.count = count
        measured = count.measure
        if measured and measured.complete and self.tasks.backup.marked:
            self.total_files.words = f"{format_count(measured.files, 'file')}, "
            self.total_size.words = format_size(measured.bytes)
        else:
            self.total_files.words = self.total_size.words = ""

        packed, limit = count.packed_bytes, count.limit_bytes
        if packed is not None:
            self.meter.update(total=max(packed, limit), progress=min(packed, limit))
            self.capacity.words = (
                f"{format_size(count.over_by)} too much"
                if count.over_by is not None
                else f"of {format_size(limit)} that fits"
            )
        self.large = is_large_backup(measured, packed_bytes=packed, limit_bytes=limit)
        self.screen.set_class(count.over_by is not None, "-over")
        self._header()
        self._rows()

    def _header(self) -> None:
        if self.view == "find":
            self.header.current = "find"
        else:
            show = self.large and self.count and self.count.packed_bytes is not None
            self.header.current = "fit" if show else None

    def watch_view(self, view: View) -> None:
        self.browser.flat = view != "folders"
        self._header()
        if self.browser.flat:
            self.flat = ()
            self._gather()
        self._rows()

    @work(exclusive=True, group="gather")
    async def _gather(self) -> None:
        opened = self.opened.copy() if self.view == "find" else {}
        scan = partial(flat_files, self.tasks.backup.marked, opened, self.folder)
        self.flat = await ExecutionControl().run_in_thread(scan)
        self._rows()

    @on(Input.Changed)
    def filter_files(self, event: Input.Changed) -> None:
        event.stop()
        self._rows()

    def _rows(self) -> None:
        root = str(self.folder)
        folders = self.opened
        if self.view != "folders":
            rows = self.flat
            if self.view == "find":
                term = self.search.value.casefold()
                rows = tuple(r for r in rows if term in Path(r.key).name.casefold())
                self.matches.words = f"{len(rows)} found"
            folders = {root: rows}
        visible = marked_rows(folders, self.tasks.backup, self.count, self.sizes)
        top = visible.pop(root, ())
        visible[""] = top
        self.browser.listed = visible
        empty = self.view == "folders" and root in folders and not top
        self.empty.words = "Nothing can be seen in this folder." if empty else ""
