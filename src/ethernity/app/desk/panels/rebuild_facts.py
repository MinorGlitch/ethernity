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

from collections.abc import Hashable
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path

from ethernity.app.desk.opening.backup_snapshot import lacking_words
from ethernity.app.desk.opening.open_backup import (
    OpenBackup,
    OpenBackupSnapshot,
    look_for_sheets_among_pages,
)
from ethernity.app.desk.panels.restore_facts import signature_choice
from ethernity.app.desk.preferences import SettingsTaskState
from ethernity.app.desk.printing.backup_estimate import lay_out_codes
from ethernity.app.desk.printing.page_plan import (
    DocumentPages,
    DocumentRow,
    PagePlan,
    PageSamples,
    PagesDoNotFit,
    document_rows,
    uncounted_documents,
)
from ethernity.app.desk.printing.qr_density import density_row, saved_density, step_density
from ethernity.app.desk.readiness import Readiness, cannot_save
from ethernity.app.desk.widgets.choices import CANNOT_STEP, ChoiceRow
from ethernity.core.bounds import MAX_CIPHERTEXT_BYTES
from ethernity.core.execution_control import cancellation_point
from ethernity.formats.manifest import BackupFile, BackupManifest
from ethernity.jobs.rebuild.request import RebuildRequest
from ethernity.jobs.shared.backup import backup_config
from ethernity.jobs.shared.backup_facts import SheetQuorum
from ethernity.jobs.shared.documents import DocumentKind
from ethernity.jobs.shared.file_summary import format_count
from ethernity.jobs.shared.issues import (
    TaskIssue,
)
from ethernity.jobs.shared.kept_size import COUNTED_AS_MADE_AT, KeptSize
from ethernity.jobs.shared.output_checks import (
    check_save_folder,
)
from ethernity.jobs.shared.recovery.planning import plan_from_request
from ethernity.jobs.shared.recovery.recovery_inputs import SheetKind
from ethernity.jobs.shared.requests import RecoveryRequest
from ethernity.jobs.shared.standalone import (
    encode_standalone_backup,
    standalone_ciphertext_bytes,
)
from ethernity.render.recovery_kit_index import supports_recovery_kit_index_style
from ethernity.render.types import DocumentOrigin


@dataclass(frozen=True, slots=True)
class NewSheets:
    """The sheets that the new backup gets, by those that the old one has.

    Without recovery sheets the passphrase is printed in the guide.
    """

    recovery: SheetQuorum | None = None
    signing_key: SheetQuorum | None = None

    @property
    def passphrase_is_printed(self) -> bool:
        return self.recovery is None


def sheets_to_make(snapshot: OpenBackupSnapshot) -> NewSheets:
    """Find the sheets that the core makes new ones of, as the opened backup counts them."""

    def quorum(kind: SheetKind) -> SheetQuorum | None:
        count = snapshot.sheets_for_rebuild(kind)
        return SheetQuorum(count.needed, count.total) if count is not None else None

    return NewSheets(quorum("passphrase"), None if snapshot.sealed else quorum("signing_key"))


def newest_fingerprint(snapshot: OpenBackupSnapshot) -> str | None:
    return snapshot.newest.fingerprint if snapshot.newest is not None else None


@dataclass(frozen=True, slots=True)
class RebuiltContents:
    """What goes into the new backup. It is decrypted, so don't keep it.

    ``fingerprint`` is that of the version it was read from.
    """

    fingerprint: str
    manifest: BackupManifest = field(repr=False)
    files: tuple[BackupFile, ...] = field(repr=False)
    passphrase: str = field(repr=False)


@dataclass(frozen=True, slots=True, kw_only=True)
class RebuildCount:
    """The pages of the new backup without its sheets, or why they can't be counted.

    How many sheets there are is only known once they are made.
    """

    plan: PagePlan | None = None
    problem: TaskIssue | None = None

    @property
    def can_be_tried_again(self) -> bool:
        """Whether the same count can come out well later, when something on the disk is back."""

        return self.problem is not None and self.problem.code in (
            BACKUP_NOT_READ.code,
            PAGES_NOT_COUNTED.code,
        )


def rebuild_count_key(
    state: RebuildRequest, snapshot: OpenBackupSnapshot, settings: SettingsTaskState
) -> Hashable:
    """Name everything that decides the pages. Reads nothing from the disk."""

    return (
        newest_fingerprint(snapshot),
        sheets_to_make(snapshot),
        state.design,
        state.paper_size,
        state.qr_chunk_size or saved_density(settings),
    )


def left_out_note(snapshot: OpenBackupSnapshot) -> str:
    """How many files of earlier versions the new backup will not have, to stand under its files.

    The new backup holds the newest version alone. Empty when that one lacks none. Restore names
    the files; here the list of files has little room.
    """

    lacking = lacking_words(snapshot.newest) if snapshot.newest is not None else None
    return f"{lacking.files} will be left out." if lacking is not None else ""


def read_contents(state: RebuildRequest) -> RebuiltContents:
    """Decrypt what the new backup will hold. Quick after ``read_backup``, which did it before.

    It uses the session of the opened backup, so hold ``OpenBackup.turn`` meanwhile.
    """

    pages = state.source_paths or tuple(filter(None, (state.backup_folder,)))
    session = state.recovery_session
    plan = plan_from_request(
        RecoveryRequest(scan_paths=pages, **state.unlock_request_fields()), session=session
    )
    newest = session.recover_chain(plan)
    return RebuiltContents(
        newest.head.doc_hash.hex(),
        newest.manifest,
        tuple(BackupFile(entry.path, data, entry.mtime) for entry, data in newest.extracted),
        plan.passphrase,
    )


def count_rebuild(
    state: RebuildRequest,
    snapshot: OpenBackupSnapshot,
    contents: RebuiltContents,
    *,
    kept: KeptSize | None = None,
) -> RebuildCount:
    """Lay the new backup out and count its pages. Call it from a worker.

    Give every count of one panel the same ``kept``, and each version is packed only once.
    """

    sheets = sheets_to_make(snapshot)
    try:
        config = backup_config(
            state.config_path, state.paper_size, state.design, state.qr_chunk_size
        )
        pack = partial(_packed_bytes, contents)
        # What a version holds never changes, so its fingerprint alone decides the size.
        size = pack() if kept is None else kept.of(lambda: contents.fingerprint, pack)
        if size > MAX_CIPHERTEXT_BYTES:
            return RebuildCount(problem=TOO_LARGE)
        estimate = lay_out_codes(size, config, DocumentOrigin(kind="rebuilt_backup"))
        plan = PageSamples(
            config,
            recovery=sheets.recovery,
            signing_recovery=sheets.signing_key,
            own_passphrase=contents.passphrase,
        ).backup(estimate, include_sheets=False)
    except PagesDoNotFit:
        return RebuildCount(problem=DOES_NOT_FIT)
    except (OSError, RuntimeError, ValueError):
        # The text of the error can hold the passphrase, so it goes no further.
        return RebuildCount(problem=PAGES_NOT_COUNTED)
    return RebuildCount(plan=plan)


def _packed_bytes(contents: RebuiltContents) -> int:
    """Pack the files as the core does. Returns only how large they are after encryption."""

    manifest = contents.manifest
    document, _ = encode_standalone_backup(
        contents.files,
        input_origin=manifest.input_origin,
        input_roots=manifest.input_roots,
        sealed=manifest.sealed,
        signing_seed=manifest.signing_seed,
        created_at=COUNTED_AS_MADE_AT,
    )
    cancellation_point()
    return standalone_ciphertext_bytes(len(document))


TOO_LARGE = TaskIssue(code="REBUILD_TOO_LARGE", message="Too much for one backup", section="source")
DOES_NOT_FIT = TaskIssue(
    code="REBUILD_PAGES_DO_NOT_FIT", message="Doesn't fit this design", section="advanced"
)
BACKUP_NOT_READ = TaskIssue(
    code="REBUILD_BACKUP_NOT_READ", message="Pages can't be counted", section="source"
)
PAGES_NOT_COUNTED = TaskIssue(
    code="REBUILD_PAGES_NOT_COUNTED", message="Pages can't be counted", section="advanced"
)

# Why, or what helps, in words that fit into the bar. Never the text of an error.
_ABOUT_PROBLEMS = {
    TOO_LARGE.code: "make several new backups of its files",
    DOES_NOT_FIT.code: "try another design, paper or density",
    BACKUP_NOT_READ.code: "the old backup can't be read",
    PAGES_NOT_COUNTED.code: "check the settings, or count again",
}


def documents_to_rebuild(state: RebuildRequest) -> PagePlan:
    """Name the PDFs that are made in any case, without counting their pages."""

    inventory = supports_recovery_kit_index_style(state.design)
    return PagePlan(documents=uncounted_documents(inventory), exact=False)


_GUIDE_NAME, _GUIDE_CHIP = "Guide with", "passphrase"


def rebuilt_names(sheets: NewSheets) -> dict[DocumentKind, str]:
    """What is printed under another name than usual."""

    return {"guide": f"{_GUIDE_NAME} {_GUIDE_CHIP}"} if sheets.passphrase_is_printed else {}


def rebuild_preview(
    plan: PagePlan, sheets: NewSheets, *, counting: bool
) -> tuple[tuple[DocumentRow, ...], tuple[DocumentPages, ...]]:
    """Show one sample per new set, keeping the run's count limited to the known PDFs."""

    rows = [
        replace(row, name=_GUIDE_NAME, chip=_GUIDE_CHIP)
        if row.kind == "guide" and sheets.passphrase_is_printed
        else row
        for row in document_rows(plan, counting=counting)
    ]
    # The preview shows a full page of codes. The run knows how many are on its last page.
    documents = [
        replace(doc, codes=None) if doc.codes is not None else doc for doc in plan.documents
    ]
    if sheets.recovery is not None:
        rows.append(DocumentRow(kind="sheet", name="New shards", pages=None))
        documents.append(DocumentPages(kind="sheet", pages=None, number=1))
    if sheets.signing_key is not None:
        rows.append(DocumentRow(kind="signing_sheet", name="New signing-key shards", pages=None))
        documents.append(DocumentPages(kind="signing_sheet", pages=None, number=1))
    return tuple(rows), tuple(documents)


def rebuild_choices(
    state: RebuildRequest, opened: OpenBackup, settings: SettingsTaskState
) -> tuple[ChoiceRow, ...]:
    """The options. Where the signatures come from belongs to the opened backup."""

    return signature_choice(opened.source), density_row(state, settings)


def step_rebuild_choice(
    state: RebuildRequest, key: str, step: int, settings: SettingsTaskState
) -> TaskIssue | None:
    """Change an option of the kind "step". The signatures are picked in a dialog."""

    return step_density(state, step, settings) if key == "qr_chunk_size" else CANNOT_STEP


def check_rebuild_folder(state: RebuildRequest, folder: Path) -> TaskIssue | None:
    """Tell what is wrong with the folder to save in. Looks at the disk."""

    issue = check_save_folder(folder)
    if issue is not None and issue.severity == "error":
        return issue
    old = state.backup_folder
    if old is None or not folder.expanduser().resolve().is_relative_to(old.expanduser().resolve()):
        return None
    return TaskIssue(
        code="SAVE_FOLDER_IN_BACKUP", message="the old backup is in this folder", section="output"
    )


def rebuild_readiness(
    state: RebuildRequest,
    snapshot: OpenBackupSnapshot | None,
    count: RebuildCount | None,
    *,
    asks_newest: bool,
    folder_check: TaskIssue | None,
) -> Readiness:
    """Say whether the new backup can be reviewed. ``count`` is None until there is one."""

    if snapshot is None:
        return Readiness("Open a backup first", "asks", blocks=True)
    refusal = snapshot.refusal("rebuild")
    if refusal is not None:
        kind = "wrong" if snapshot.problem is not None or snapshot.phase == "open" else "asks"
        return Readiness(refusal.words, kind, blocks=True)
    if folder_check is not None and folder_check.severity == "error":
        return cannot_save(folder_check)
    if count is not None and count.problem is not None:
        about = _ABOUT_PROBLEMS.get(count.problem.code)
        return Readiness(count.problem.message, "wrong", blocks=True, detail=about)
    sheets = sheets_to_make(snapshot)
    asks_passphrase = sheets.passphrase_is_printed and not state.may_print_passphrase(
        newest_fingerprint(snapshot)
    )
    if questions := asks_newest + asks_passphrase:
        return Readiness(f"{format_count(questions, 'question')} left", "asks", blocks=True)
    plan = count.plan if count is not None else None
    if plan is None or plan.pages is None:
        return Readiness("Counting pages", "counting", blocks=False)
    pages = format_count(plan.pages, "page")
    if sheets.passphrase_is_printed:
        words = f"{format_count(plan.pdfs, 'PDF')}, about {pages}"
    else:
        words = f"About {pages} and new shards"
    return Readiness(words, "ready", blocks=False)


def rebuild_to_run(state: RebuildRequest, folder: Path) -> RebuildRequest:
    """A copy of the task that saves in ``folder`` unless another one was chosen.

    The task itself doesn't get the usual folder, or that would count as the user's work. Looks at
    the pages for sheets, so call it from a worker.
    """

    run = state.model_copy()
    if run.output_dir is None:
        run.output_dir = folder
    look_for_sheets_among_pages(run)
    return run
