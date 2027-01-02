#!/usr/bin/env python3
# Copyright (C) 2026 Alex Stoyanov
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License along with this program.
# If not, see <https://www.gnu.org/licenses/>.

from __future__ import annotations

import hashlib
import os
import secrets
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from ethernity.app.desk import file_scan
from ethernity.app.desk.file_rows import FileRow, measured_row
from ethernity.app.desk.opening.backup_files import check_pages
from ethernity.app.desk.opening.open_backup import (
    OpenBackup,
    OpenBackupSnapshot,
    look_for_sheets_among_pages,
)
from ethernity.app.desk.printing.page_plan import (
    DocumentPages,
    DocumentRow,
    PagePlan,
    PageSamples,
    PagesDoNotFit,
    document_rows,
    sheet_documents,
)
from ethernity.app.desk.readiness import Readiness, WayOut, cannot_save
from ethernity.extensions.staging import extension_output_directory_name
from ethernity.jobs.add_files.errors import AddFilesError
from ethernity.jobs.add_files.estimate import lay_out_update, make_update, update_settings
from ethernity.jobs.add_files.request import (
    AddFilesRequest,
)
from ethernity.jobs.shared import issue_codes
from ethernity.jobs.shared.file_summary import (
    absolute_path,
    format_count,
)
from ethernity.jobs.shared.issues import (
    JobIssue,
)
from ethernity.jobs.shared.kept_size import KeptSize
from ethernity.jobs.shared.output_checks import check_save_folder

# Makes a key useless outside this process, so it can't be used to try passphrases.
_KEY_SECRET = secrets.token_bytes(32)


@dataclass(frozen=True, slots=True, kw_only=True)
class UpdateCount:
    """What was found out about one version of an update.

    - ``key`` tells whether it still belongs to the update on screen: ask ``is_of``.
    - ``rows`` are the added files and folders with their sizes, and what is wrong with them.
    - ``measure`` is how much they are together.
    - ``plan`` has the pages. None while they are not counted, and when ``problem`` says why not.
    - ``problem_paths`` are the files to leave out to solve it.
    """

    key: str = field(repr=False)
    rows: tuple[FileRow, ...] = ()
    measure: file_scan.InputMeasure | None = None
    plan: PagePlan | None = None
    problem: JobIssue | None = None
    problem_paths: tuple[Path, ...] = ()

    def is_of(self, state: AddFilesRequest) -> bool:
        return self.key == update_count_key(state)


# None of these is of any use for the pages: where it is saved, and which answer was given.
_NOT_COUNTED = {"output_dir", "allow_stale_head", "expected_head_doc_hash"}


def update_count_key(state: AddFilesRequest) -> str:
    """Name the version of an update that decides its pages. Reads nothing from the disk."""

    parts = (state.model_dump(exclude=_NOT_COUNTED), state.answered)
    return hashlib.blake2b(repr(parts).encode(), key=_KEY_SECRET, digest_size=16).hexdigest()


def edit_update_files(
    state: AddFilesRequest, paths: tuple[Path, ...], include: bool
) -> JobIssue | None:
    """Apply one picker selection as a unit, retaining folders that disappeared."""
    marked = state.new_files
    change = file_scan.add_mark if include else file_scan.remove_mark
    try:
        for path in paths:
            marked = change(marked, path)
    except (OSError, ValueError):
        return JobIssue(
            code="ADD_FILES_FOLDER_UNREADABLE",
            message="The folder around it can't be opened. Remove the whole folder.",
            section="files",
        )
    known = set(state.input_dirs)
    folders = {path for path in marked if path in known or os.path.isdir(path)}
    state.input_paths = [path for path in marked if path not in folders]
    state.input_dirs = [path for path in marked if path in folders]
    return None


def new_file_rows(state: AddFilesRequest) -> tuple[FileRow, ...]:
    """The added files and folders as they are listed before anybody has looked at them."""

    folders = frozenset(state.input_dirs)
    return tuple(
        FileRow(key=str(path), name=path.name or str(path), folder=path in folders)
        for path in state.new_files
    )


def measure_update(state: AddFilesRequest) -> UpdateCount:
    """Look at the added files, without reading them. Call it from a worker."""

    key = update_count_key(state)
    if not state.new_files:
        return UpdateCount(key=key)
    rows = tuple(
        measured_row(row, file_scan.measure_input(Path(row.key))) for row in new_file_rows(state)
    )
    measure = file_scan.measure_inputs(state.new_files)
    return UpdateCount(
        key=key,
        rows=rows,
        measure=measure,
        problem=_files_problem(state, measure),
        problem_paths=measure.problem_paths,
    )


def update_base(state: AddFilesRequest, snapshot: OpenBackupSnapshot) -> Path | None:
    """The folder that the names in the backup start from. Looks at the disk.

    None leaves it to the core, which takes the closest folder around the files. That fits as soon
    as there is a file or a second folder. A folder alone would lose its own name, and all that it
    doesn't have would count as taken out. So its name stays, unless it is the folder that the
    backup was made from: then it has at least half of the files of the backup.
    """

    if state.base_dir is not None or state.input_paths or len(state.input_dirs) != 1:
        return state.base_dir
    (folder,) = state.input_dirs
    known = snapshot.newest.files if snapshot.newest is not None else ()
    found = sum(os.path.isfile(folder / path) for path, _size in known)
    return folder if known and found * 2 >= len(known) else folder.parent


def _with_shown_base(state: AddFilesRequest, snapshot: OpenBackupSnapshot) -> AddFilesRequest:
    """A copy of the task that names the files as the screen says. Looks at the disk."""

    run = state.model_copy()
    run.base_dir = update_base(state, snapshot)
    run.use_saved_base_dir = False
    return run


def count_update(
    state: AddFilesRequest,
    snapshot: OpenBackupSnapshot,
    measured: UpdateCount,
    *,
    kept: KeptSize | None = None,
) -> UpdateCount:
    """Make the update in memory and count the pages it takes.

    It says no more than ``measured`` when that has a problem, and while the question whether the
    backup is the newest is open. This unlocks the backup: call it from a worker, with a copy of
    the task, while nothing else uses its recovery session. Give every count of one panel the same
    ``kept``, and an update that is still the same is made only once.
    """

    if measured.measure is None or measured.problem is not None or not state.answered:
        return measured
    code = "ADD_FILES_PAGES_NOT_COUNTED"
    try:
        return replace(measured, plan=_plan_update_pages(state, snapshot, kept))
    except AddFilesError as error:
        code = problem_code(error)
    except PagesDoNotFit as error:
        if error.kind == "sheet":
            code = "ADD_FILES_PASSPHRASE_TOO_LONG"
    except (OSError, RuntimeError, ValueError):
        # Its text can have anything in it, so nobody gets to see it.
        pass
    return replace(measured, problem=update_problem(code))


def _plan_update_pages(
    state: AddFilesRequest, snapshot: OpenBackupSnapshot, kept: KeptSize | None
) -> PagePlan:
    """The pages of the update as it would be made now. Nothing is written."""

    request = _with_shown_base(state, snapshot)
    made = make_update(request, kept)
    config = update_settings(request)
    pages = lay_out_update(made, config)
    sheets = state.new_sheets
    sheet_pages = None
    if sheets is not None:
        sheet_pages = PageSamples(
            config, recovery=sheets, own_passphrase=made.passphrase
        ).sheet_pages()
    return PagePlan(
        documents=(
            DocumentPages(kind="backup", pages=pages.update, codes=pages.codes),
            DocumentPages(kind="guide", pages=pages.guide),
            *sheet_documents(sheets, pages=sheet_pages),
        ),
        exact=True,
    )


def update_documents(state: AddFilesRequest) -> PagePlan:
    """Name the PDFs without counting their pages, which takes no time."""

    return PagePlan(
        documents=(
            DocumentPages(kind="backup", pages=None),
            DocumentPages(kind="guide", pages=None),
            *sheet_documents(state.new_sheets),
        ),
        exact=False,
    )


def update_name(snapshot: OpenBackupSnapshot) -> str:
    """The name of the update that is made, for the start of a line."""

    return (snapshot.next_update or "update").capitalize()


def update_rows(
    plan: PagePlan, snapshot: OpenBackupSnapshot, *, counting: bool = False
) -> tuple[DocumentRow, ...]:
    """List the PDFs of the update. The first one has its number."""

    return tuple(
        replace(row, name=update_name(snapshot)) if row.kind == "backup" else row
        for row in document_rows(plan, counting=counting)
    )


_NAMES_ALIKE = "ADD_FILES_NAMES_ALIKE"

# What is wrong in a few words, and what helps.
_PROBLEMS: dict[str, tuple[str, str]] = {
    issue_codes.ADD_FILES_NO_CHANGES: (
        "Nothing new in these files",
        "The backup has them already, just as they are.",
    ),
    issue_codes.DELETE_NOT_SUPPORTED: (
        "An update can't take files out",
        "The backup has more files in this folder than there are now. "
        "Add only the files that are new or changed.",
    ),
    _NAMES_ALIKE: (
        "Names don't match the backup",
        "Some of these files are in the backup under another path. "
        "Set 'Keep paths from' in the options to the folder that the original was made from.",
    ),
    issue_codes.INVALID_INPUT: (
        "These files can't be added",
        "Leave out links. If 'Keep paths from' is set in the options, "
        "it has to be a folder around all of the files.",
    ),
    issue_codes.ADD_FILES_NOT_REBUILDABLE: (
        "Too much for one backup",
        "Add fewer or smaller files, or make a new backup of them.",
    ),
    issue_codes.EXTENSION_TOO_LARGE: (
        "Too much for one update",
        "Add fewer or smaller files, or make a new backup of them.",
    ),
    issue_codes.NOT_FOUND: (
        "A file or folder is gone",
        "One of the files, or the folder to keep paths from, is not there any more.",
    ),
    "ADD_FILES_PASSPHRASE_TOO_LONG": (
        "Passphrase too long",
        "It doesn't fit on a new shard. Go on without new shards.",
    ),
    "ADD_FILES_PAGES_NOT_COUNTED": (
        "Pages can't be counted",
        "Check the files and the options.",
    ),
}
_OTHER_PROBLEM = ("This update can't be made", "Check the files and the options.")

_FILE_PROBLEMS: dict[file_scan.InputProblem, str] = {
    "missing": "{what} {be} gone",
    "link": "{what} can't be added: only a link",
    "unreadable": "{what} can't be opened",
    "empty": "No files in there",
    "too_large": "Too much for one update",
    "too_many_files": "Too many files",
}


def problem_code(error: AddFilesError) -> str:
    """The code of an error, with one of its own for names that are nearly those of the backup."""

    return _NAMES_ALIKE if "path_aliases" in error.details else error.code


def problem_words(code: str) -> tuple[str, str]:
    """What an error of the core is about, and what helps. Never the text of the error."""

    return _PROBLEMS.get(code, _OTHER_PROBLEM)


def update_problem(code: str) -> JobIssue:
    return JobIssue(code=code, message=problem_words(code)[0], section="files")


def _files_problem(state: AddFilesRequest, measure: file_scan.InputMeasure) -> JobIssue | None:
    if measure.problem is None:
        return None
    paths = measure.problem_paths
    folders = [path for path in paths if path in state.input_dirs or os.path.isdir(path)]
    noun = "folder" if paths and len(folders) == len(paths) else "file"
    words = _FILE_PROBLEMS[measure.problem].format(
        what=format_count(len(paths), noun), be="is" if len(paths) == 1 else "are"
    )
    return JobIssue(code=f"ADD_FILES_{measure.problem.upper()}", message=words, section="files")


@dataclass(frozen=True, slots=True)
class UpdateFolderCheck:
    """What was found at the folder of an update. ``pages`` can be loaded if it is one already."""

    issue: JobIssue | None = None
    pages: tuple[Path, ...] = ()

    @property
    def usable(self) -> tuple[Path, ...]:
        """The pages, by the name that ``OpenBackup.keeping_scans`` asks for."""

        return self.pages


def _usable_pages(paths: Sequence[Path]) -> tuple[Path, ...]:
    return check_pages(paths).usable


def check_update_folder(
    folder: Path,
    *,
    can_load: bool = True,
    look: Callable[[Sequence[Path]], tuple[Path, ...]] = _usable_pages,
) -> UpdateFolderCheck:
    """Tell what is wrong with the folder. Reads the pages in one that is there already.

    Without ``can_load`` the backup can't take more pages, so none are read. Call it from a worker.
    """

    issue = check_save_folder(folder, must_be_new=True)
    there = issue is not None and issue.code == _IS_THERE and folder.is_dir()
    return UpdateFolderCheck(issue, look((folder,)) if there and can_load else ())


_IS_THERE = "SAVE_FOLDER_EXISTS"


def update_folder(state: AddFilesRequest, snapshot: OpenBackupSnapshot, here: Path) -> Path | None:
    """The new folder of the update, in ``here`` unless the user chose another place.

    None while the backup is not open.
    """

    if snapshot.newest is None or snapshot.versions[0].fingerprint is None:
        return None
    name = extension_output_directory_name(
        bytes.fromhex(snapshot.versions[0].fingerprint), snapshot.newest.index + 1
    )
    parent = state.output_dir.parent if state.output_dir is not None else here
    return absolute_path(parent) / name


def update_readiness(
    state: AddFilesRequest,
    opened: OpenBackup,
    count: UpdateCount | None,
    folder: UpdateFolderCheck | None,
) -> Readiness:
    """Say whether the update can be made now.

    ``count`` is the last one there is. It is left aside when the update has changed since.
    ``folder`` is what ``check_update_folder`` said, or None while it is not back yet.
    """

    snapshot = opened.snapshot
    if snapshot is None or (reason := snapshot.why_not("add_files")) is not None:
        words = reason if snapshot is not None else opened.why_not("add_files")
        return Readiness(words or "", "asks", blocks=True)
    if not state.new_files:
        return Readiness("Choose files to add", "asks", blocks=True)
    count = count if count is not None and count.is_of(state) else None
    if count is not None and count.problem is not None and count.problem_paths:
        label = "Leave it out" if len(count.problem_paths) == 1 else "Leave them out"
        way_out = WayOut("leave_out", label)
        return Readiness(count.problem.message, "wrong", blocks=True, way_out=way_out)
    if folder is not None and folder.issue is not None:
        cannot = cannot_save(folder.issue)
        if folder.issue.code != _IS_THERE:
            return cannot
        return replace(cannot, words=f"{update_name(snapshot)} is already here")
    if opened.asks_newest("add_files"):
        return Readiness("1 question left", "asks", blocks=True)
    if count is not None and count.problem is not None:
        words, detail = problem_words(count.problem.code)
        known = count.problem.code in _PROBLEMS
        return Readiness(
            count.problem.message or words, "wrong", blocks=True, detail=detail if known else None
        )
    plan = count.plan if count is not None else None
    pdfs = format_count((plan or update_documents(state)).pdfs, "PDF")
    if plan is None or plan.pages is None:
        return Readiness(f"{pdfs}, counting pages", "counting", blocks=False)
    return Readiness(f"{pdfs}, {format_count(plan.pages, 'page')}", "ready", blocks=False)


def update_to_run(
    state: AddFilesRequest, snapshot: OpenBackupSnapshot, folder: Path
) -> AddFilesRequest:
    """A copy of the task that makes exactly what is on screen, in ``folder``.

    It can look at the pages, so call it from a worker.
    """

    run = _with_shown_base(state, snapshot)
    if snapshot.update_mode is not None:
        # The series decides. A choice made for another backup would stop the run.
        run.update_mode = None
    run.output_dir = folder
    look_for_sheets_among_pages(run)
    return run


__all__ = [
    "UpdateCount",
    "UpdateFolderCheck",
    "check_update_folder",
    "count_update",
    "measure_update",
    "new_file_rows",
    "problem_code",
    "problem_words",
    "update_base",
    "update_count_key",
    "update_documents",
    "update_folder",
    "update_name",
    "update_readiness",
    "update_rows",
    "update_to_run",
]
