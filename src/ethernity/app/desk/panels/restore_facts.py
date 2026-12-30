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

import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from itertools import count
from pathlib import Path

from ethernity.app.desk.file_rows import MANY_FILES, FileRow, format_size, with_shares
from ethernity.app.desk.opening.backup_snapshot import (
    BackupSource,
    Change,
    ChangeWords,
    Signatures,
    count_changes,
    lacking_words,
)
from ethernity.app.desk.opening.open_backup import (
    LoadedVersion,
    OpenBackup,
    OpenBackupSnapshot,
    look_for_sheets_among_pages,
    set_restore_target,
)
from ethernity.app.desk.readiness import Readiness, cannot_save
from ethernity.app.desk.widgets.choices import CANNOT_STEP, ChoiceRow, ChoiceSteps
from ethernity.jobs.restore.service import RestoreRequest
from ethernity.jobs.shared.file_scan import absolute_path
from ethernity.jobs.shared.file_summary import format_count
from ethernity.jobs.shared.issues import TaskIssue
from ethernity.jobs.shared.output_checks import check_save_folder


def chosen_version(state: RestoreRequest, snapshot: OpenBackupSnapshot) -> LoadedVersion | None:
    """The version to restore. None when the backup isn't open or no longer has a usable one."""

    if state.target == "latest":
        return snapshot.newest
    version = snapshot.version(state.extension_index or 0)
    return version if version is not None and version.state == "usable" else None


@dataclass(frozen=True, slots=True, kw_only=True)
class FilesInside:
    """The files of a version, folder by folder.

    - ``listed`` has the rows of each folder by its path, and those at the top by "".
    - ``many`` is whether there are so many that it helps to search them, and to see only the
      folders at first.
    """

    listed: Mapping[str, tuple[FileRow, ...]] = field(default_factory=dict)
    many: bool = False

    @property
    def rows(self) -> tuple[FileRow, ...]:
        return self.listed.get("", ())


def files_inside(version: LoadedVersion) -> FilesInside:
    """List every folder of a version. The key of a row is the path in the backup."""

    many = len(version.files) > MANY_FILES
    largest = 0
    # Each file contributes its bytes and one file to every folder on its path.
    index: dict[str, dict[str, tuple[int, int]]] = {"": {}}
    for path, size in version.files:
        parent = ""
        for name in path.split("/"):
            key = f"{parent}/{name}" if parent else name
            entries = index.setdefault(parent, {})
            total, files = entries.get(key, (0, 0))
            entries[key] = total + size, files + 1
            if many or key == path:
                largest = max(largest, total + size)
            parent = key

    # Folders come first. Within each group keep the order of the stored paths.
    listed: dict[str, tuple[FileRow, ...]] = {}
    pending = [""]
    while pending:
        parent = pending.pop()
        folders, leaves = [], []
        for key, (size, files) in index.pop(parent).items():
            folder = key in index
            row = FileRow(
                key=key,
                name=key.rpartition("/")[2],
                folder=folder,
                size=size,
                count=files if folder else None,
                marked="yes",
                share=size / largest if largest and (many or not folder) else None,
            )
            (folders if folder else leaves).append(row)
        listed[parent] = (*folders, *leaves)
        pending.extend(row.key for row in reversed(folders))
    return FilesInside(listed=listed, many=many)


def changes_inside(version: LoadedVersion) -> dict[str, tuple[ChangeWords, ...]]:
    """What the version did with its files, for each file and folder, by the path in the backup."""

    around: dict[str, list[Change]] = {}
    for path, change in version.changes:
        folder = path
        while folder := folder.rpartition("/")[0]:
            around.setdefault(folder, []).append(change)
    folders = {folder: count_changes(changes) for folder, changes in around.items()}
    return folders | {path: (ChangeWords(change, change),) for path, change in version.changes}


def lacking_note(version: LoadedVersion) -> str:
    """Which files of the versions before it this one lacks, to stand under its files.

    Empty when it lacks none. Restoring this version leaves them out.
    """

    lacking = lacking_words(version)
    if lacking is None:
        return ""
    verb = "is" if len(version.lacking) == 1 else "are"
    return f"{lacking.files} {verb} not in this one: {lacking.names}."


def changed_files(version: LoadedVersion) -> tuple[FileRow, ...]:
    """The files that the version added or changed, from all folders."""

    changed = dict(version.changes)
    return _flat_rows((path, size) for path, size in version.files if path in changed)


def find_files(version: LoadedVersion, part: str) -> tuple[FileRow, ...]:
    """The files that have ``part`` in their name, from all folders."""

    return _flat_rows(
        (path, size)
        for path, size in version.files
        if part.casefold() in path.rpartition("/")[2].casefold()
    )


def _flat_rows(files: Iterable[tuple[str, int]]) -> tuple[FileRow, ...]:
    return with_shares(
        FileRow(key=path, name=path.rpartition("/")[2], folder=False, size=size, marked="yes")
        for path, size in files
    )


_FORMS = {
    "folder": "the pages",
    "files": "the pages",
    "text": "typed text",
    "text_file": "a text file",
    "export": "exported codes",
}


def signature_choice(source: BackupSource | None) -> ChoiceRow:
    apart = (source.signature_text or source.signature_codes) if source else None
    return ChoiceRow(
        key="signatures",
        label="Signatures from",
        value=apart.name if apart is not None else "the backup",
        hint="When they were kept apart",
        changed=apart is not None,
        can_go_down=False,
        can_go_up=False,
        kind="pick",
    )


def source_choice(source: BackupSource) -> ChoiceRow:
    return ChoiceRow(
        key="source",
        label="Read from",
        value=_FORMS[source.form],
        hint="Typed text works too",
        changed=not source.takes_files,
        can_go_down=False,
        can_go_up=False,
        kind="pick",
    )


def restore_choices(opened: OpenBackup) -> tuple[ChoiceRow, ...]:
    """The options of Restore. They belong to the opened backup and are forgotten with it."""

    source = opened.source
    if source is None:
        return ()
    steps = _unsigned_steps(opened)
    all_signed = _all_signed(opened)
    return (
        ChoiceRow(
            key="unsigned_pages",
            label="Unsigned pages",
            value="all are signed" if all_signed else "allow" if steps.current else "don't allow",
            hint="Allow only for pages you trust",
            changed=opened.allow_unsigned and not all_signed,
            can_go_down=steps.can_go(-1),
            can_go_up=steps.can_go(1),
        ),
        signature_choice(source),
        source_choice(source),
    )


def step_restore_choice(opened: OpenBackup, key: str, step: int) -> TaskIssue | None:
    """Change an option of the kind "step". The others are set in a dialog."""

    return _unsigned_steps(opened).go(step) if key == "unsigned_pages" else CANNOT_STEP


def _all_signed(opened: OpenBackup) -> bool:
    snapshot = opened.snapshot
    return snapshot is not None and snapshot.signatures == "verified"


def _unsigned_steps(opened: OpenBackup) -> ChoiceSteps:
    return ChoiceSteps(
        () if _all_signed(opened) else (0, 1),
        int(opened.allow_unsigned),
        lambda value: opened.allow_unsigned_pages(bool(value)),
    )


def new_restore_folder(start: Path) -> Path:
    """A folder in ``start`` that is not there yet. Looks at the disk."""

    names = (f"restored-files-{number}" if number > 1 else "restored-files" for number in count(1))
    free = (start / name for name in names if not os.path.lexists(start / name))
    return absolute_path(next(free))


def restore_folder_in(chosen: Path) -> Path:
    """Where the files go when the user chose this folder. Looks at the disk.

    An empty one is taken as it is. In any other one a new folder is made.
    """

    try:
        with os.scandir(chosen) as entries:
            empty = next(entries, None) is None
    except OSError:
        # The check of the new folder in it says what is wrong.
        empty = False
    return absolute_path(chosen) if empty else new_restore_folder(chosen)


def check_restore_folder(path: Path) -> TaskIssue | None:
    """Tell what is wrong with a folder to restore to. It has to be new or empty.

    This looks at the disk, so call it from a worker.
    """

    issue = check_save_folder(path)
    if issue is not None:
        return issue
    try:
        with os.scandir(absolute_path(path)) as entries:
            empty = next(entries, None) is None
    except OSError:
        return TaskIssue(
            code="SAVE_FOLDER_UNUSABLE", message="this folder can't be opened", section="output"
        )
    if empty:
        return None
    return TaskIssue(
        code="SAVE_FOLDER_NOT_EMPTY", message="there are files in it already", section="output"
    )


def restore_readiness(
    state: RestoreRequest, opened: OpenBackup, folder_check: TaskIssue | None
) -> Readiness:
    """Say whether the files can be restored now. ``folder_check`` is what the folder check said."""

    snapshot = opened.snapshot
    if snapshot is None:
        if opened.source is None:
            return Readiness("Open a backup first", "asks", blocks=True)
        return Readiness("Reading the pages", "counting", blocks=True)
    if snapshot.problem is not None:
        return Readiness(
            snapshot.problem.words, "wrong", blocks=True, detail=snapshot.problem.detail
        )
    if snapshot.phase != "open":
        return Readiness("Unlock it first", "asks", blocks=True, detail=snapshot.needs)
    version = chosen_version(state, snapshot)
    if version is None:
        return Readiness("Choose a version", "asks", blocks=True)
    if state.output_path is None:
        return Readiness("Choose a folder", "asks", blocks=True)
    if folder_check is not None and folder_check.severity == "error":
        return cannot_save(folder_check)
    cautions = []
    if version.is_newest and snapshot.left_out is not None:
        cautions.append(snapshot.left_out.words)
    if snapshot.unsigned:
        cautions.append(unverified_words(snapshot.signatures))
    return Readiness(
        files_words(len(version.files), version.size),
        "ready",
        blocks=False,
        detail=". ".join(cautions) or None,
    )


def unverified_words(signatures: Signatures) -> str:
    """Why nobody vouches for the pages. A wrong signature says more than a missing one."""

    if signatures == "wrong":
        return "The signature does not belong to these pages"
    return "Nobody can tell if these pages were changed"


def files_words(files: int, size: int) -> str:
    return f"{format_count(files, 'file')}, {format_size(size)}"


def restore_to_run(state: RestoreRequest, snapshot: OpenBackupSnapshot) -> RestoreRequest:
    """A copy of the task that restores exactly the chosen version. Call it from a worker."""

    version = chosen_version(state, snapshot)
    if version is None:
        raise ValueError("Choose a version to restore.")
    run = state.model_copy()
    # Pin even the newest usable version when later updates can't be used.
    set_restore_target(run, None if version.is_newest and snapshot.newest_works else version.index)
    if not version.is_newest:
        run.expected_head_doc_hash = None
    look_for_sheets_among_pages(run)
    return run
