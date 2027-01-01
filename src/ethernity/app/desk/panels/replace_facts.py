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

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from ethernity.app.desk.opening.backup_snapshot import files_with
from ethernity.app.desk.opening.open_backup import (
    OpenBackup,
    OpenBackupSnapshot,
    look_for_sheets_among_pages,
)
from ethernity.app.desk.printing.page_plan import (
    DocumentPages,
    PagePlan,
    PageSamples,
    PagesDoNotFit,
)
from ethernity.app.desk.readiness import Readiness, WayOut, cannot_save
from ethernity.app.desk.task_types import ReplaceEdits
from ethernity.app.desk.widgets.choices import CANNOT_STEP, ChoiceKind, ChoiceRow, ChoiceSteps
from ethernity.crypto.sharding import MAX_SHARES
from ethernity.jobs.replace.request import ReplacementRecoveryRequest
from ethernity.jobs.shared.backup import backup_config
from ethernity.jobs.shared.backup_facts import SheetKind, SheetQuorum
from ethernity.jobs.shared.documents import DocumentKind
from ethernity.jobs.shared.file_summary import format_count
from ethernity.jobs.shared.issues import (
    JobIssue,
)
from ethernity.jobs.shared.output_checks import check_save_folder


@dataclass(frozen=True, slots=True)
class SheetSet:
    """The sheets of one kind that are printed.

    ``quorum`` is that of the whole set. ``numbers`` are the ones to print: all of a new set, or
    with ``again`` some that are missing in the old one.
    """

    quorum: SheetQuorum
    numbers: tuple[int, ...]
    again: bool = False

    @classmethod
    def new(cls, needed: int, total: int) -> SheetSet:
        return cls(SheetQuorum(needed, total), tuple(range(1, total + 1)))


@dataclass(frozen=True, slots=True)
class NewSheets:
    """What Replace sheets prints: recovery sheets, sheets for the signing key, or both."""

    recovery: SheetSet | None
    signing: SheetSet | None = None

    def plan(self, pages: int | None = None) -> PagePlan:
        """The PDFs, one for each sheet. ``pages`` is how many each has, once that is known."""

        kinds: tuple[tuple[DocumentKind, SheetSet | None], ...] = (
            ("sheet", self.recovery),
            ("signing_sheet", self.signing),
        )
        return PagePlan(
            documents=tuple(
                DocumentPages(kind=kind, pages=pages, number=number, total=printed.quorum.total)
                for kind, printed in kinds
                if printed is not None
                for number in printed.numbers
            ),
            exact=True,
        )


# What becomes of the old sheets.
OLD_SHEETS_WORK = "Enough of the old shards still open it."
SHEETS_DO_NOT_MIX = "Old and new shards don't mix."
WORKS_WITH_THE_REST = "It works with the shards you have left."


def about_the_old_sheets(sheets: NewSheets) -> str:
    """Say what becomes of the recovery sheets that were printed before."""

    if sheets.recovery is None:
        return "The shards stay as they are."
    if sheets.recovery.again:
        return WORKS_WITH_THE_REST
    return f"{OLD_SHEETS_WORK} {SHEETS_DO_NOT_MIX}"


def new_sheets(state: ReplacementRecoveryRequest, snapshot: OpenBackupSnapshot | None) -> NewSheets:
    """Work out what is printed. Without enough old sheets it is always a new set."""

    recovery = signing = None
    if state.create_passphrase_recovery:
        recovery = _again(
            state.passphrase_replacement_count, printable_again(state, snapshot, "passphrase")
        ) or SheetSet.new(state.recovery_threshold, state.recovery_document_count)
    if state.makes_signing_key_sheets:
        signing = _again(
            state.signing_key_replacement_count, printable_again(state, snapshot, "signing_key")
        ) or SheetSet.new(*state.signing_key_recovery_quorum())
    return NewSheets(recovery, signing)


def printable_again(
    state: ReplacementRecoveryRequest, snapshot: OpenBackupSnapshot | None, kind: SheetKind
) -> SheetSet | None:
    """The missing sheets of the old set, when enough of the others were loaded from files."""

    count = snapshot.sheet_count(kind) if snapshot is not None else None
    if snapshot is None or count is None or not count.complete or not count.others:
        return None
    if kind == "passphrase":
        # Beside a passphrase the task gets no sheets.
        loaded = bool(state.inputs.recovery_documents or state.inputs.recovery_payload_files)
    else:
        loaded = bool(files_with(snapshot.sheets, kind))
    return SheetSet(SheetQuorum(count.needed, count.total), count.others, True) if loaded else None


def _again(count: int | None, missing: SheetSet | None) -> SheetSet | None:
    if count is None or missing is None:
        return None
    return SheetSet(missing.quorum, missing.numbers[:count], True)


# The steps of "Print" and "Signing key" that are no number of sheets to print again.
_NONE, _NEW_SET = -1, 0


@dataclass(frozen=True, slots=True)
class SheetChoices:
    """One reading of the request for the cards, the main list and More options."""

    sheets: NewSheets
    rows: tuple[ChoiceRow, ...]
    options: tuple[ChoiceRow, ...]


def replace_choices(
    state: ReplacementRecoveryRequest, opened: OpenBackup, edits: ReplaceEdits
) -> SheetChoices:
    sheets = new_sheets(state, opened.snapshot)
    steps = _steps(state, opened.snapshot, sheets, edits)
    printed, signing = steps["print"].current, steps["signing_key"].current
    missing = printable_again(state, opened.snapshot, "passphrase")
    missing_keys = printable_again(state, opened.snapshot, "signing_key")
    recovery = sheets.recovery
    quorum = recovery.quorum if recovery is not None else None
    again = "Or only shards that are missing"
    load = "To print an old shard again, load the others"
    rows = (
        _row(
            steps,
            "print",
            "Print",
            _print_words(printed, missing, new="a new set"),
            hint=load if missing is None else again,
            changed=printed != _NEW_SET,
            # Without old sheets there is nothing to step to, so it asks for them.
            kind="pick" if missing is None and signing == _NONE else "step",
        ),
        _row(
            steps,
            "sheets",
            "Shards",
            str(quorum.total) if quorum is not None else "none",
            changed=state.recovery_document_count != 3,
        ),
        _row(
            steps,
            "needed",
            "Needed",
            str(quorum.required) if quorum is not None else "none",
            changed=state.recovery_threshold != 2,
        ),
        _row(
            steps,
            "signing_key",
            "Signing key",
            "no shards"
            if signing == _NONE
            else _print_words(signing, missing_keys, new="own shards"),
            hint="Adding files and new shards need it",
            changed=signing != _NONE,
        ),
    )
    return SheetChoices(sheets, rows, _options(state, opened, steps, sheets.signing))


def _row(
    steps: Mapping[str, ChoiceSteps],
    key: str,
    label: str,
    value: str,
    *,
    changed: bool,
    hint: str | None = None,
    kind: ChoiceKind = "step",
) -> ChoiceRow:
    """A choice with what ``steps`` say about it. Without any it can't be stepped."""

    choice = steps.get(key) if kind == "step" else None
    return ChoiceRow(
        key=key,
        kind=kind,
        label=label,
        hint=hint,
        value=value,
        can_go_down=choice is not None and choice.can_go(-1),
        can_go_up=choice is not None and choice.can_go(1),
        changed=changed,
    )


def _print_words(step: int, missing: SheetSet | None, *, new: str) -> str:
    if step == _NONE:
        return "none"
    if step == _NEW_SET or missing is None:
        return new
    return f"only shard {missing.numbers[0]}" if step == 1 else f"{step} old shards"


def _options(
    state: ReplacementRecoveryRequest,
    opened: OpenBackup,
    steps: Mapping[str, ChoiceSteps],
    signing: SheetSet | None,
) -> tuple[ChoiceRow, ...]:
    """The choices that few people need."""

    source, snapshot = opened.source, opened.snapshot
    if source is None:
        return ()
    reading = snapshot is None and bool(opened.sheet_files)
    old_keys = snapshot is not None and snapshot.sheet_count("signing_key") is not None
    rows = [
        _row(
            steps,
            "source",
            "Read from",
            _SOURCES[source.form],
            hint="Text typed off the pages",
            changed=not source.takes_files,
        ),
        _row(
            steps,
            "signing_sheets_from",
            "Signing key from",
            "being read" if reading else "its old shards" if old_keys else "backup",
            hint="To print one of those again",
            changed=reading or old_keys,
            kind="pick",
        ),
    ]
    if signing is not None and not signing.again:
        own, quorum = state.signing_key_recovery_count is not None, signing.quorum
        total, required = str(quorum.total), str(quorum.required)
        rows += [
            _row(steps, "signing_sheets", "Signing key shards", total, changed=own),
            _row(steps, "signing_needed", "Signing key shards needed", required, changed=own),
        ]
    return tuple(rows)


_SOURCES = {
    "folder": "pages",
    "files": "pages",
    "text": "pasted text",
    "text_file": "a text file",
    "export": "exported codes",
}


def step_replace_choice(
    state: ReplacementRecoveryRequest, opened: OpenBackup, edits: ReplaceEdits, key: str, step: int
) -> JobIssue | None:
    """Move a choice to a value after (1) or before (-1) the one it has."""

    steps = _steps(state, opened.snapshot, new_sheets(state, opened.snapshot), edits).get(key)
    return CANNOT_STEP if steps is None else steps.go(step)


def _steps(
    state: ReplacementRecoveryRequest,
    snapshot: OpenBackupSnapshot | None,
    sheets: NewSheets,
    edits: ReplaceEdits,
) -> dict[str, ChoiceSteps]:
    recovery, signing = sheets.recovery, sheets.signing
    can_change = recovery is not None and not recovery.again
    total, needed = state.recovery_document_count, state.recovery_threshold

    def print_again(step: int) -> None:
        state.passphrase_replacement_count = step if step > _NEW_SET else None
        state.create_passphrase_recovery = step != _NONE

    def signing_key(step: int) -> None:
        state.set_signing_key_sheets(step != _NONE)
        if step > _NEW_SET:
            state.signing_key_replacement_count = step
        if step == _NONE and not state.create_passphrase_recovery:
            # Something has to be printed.
            print_again(_NEW_SET)

    steps = {
        "print": ChoiceSteps(
            range(
                _NONE if signing is not None else _NEW_SET,
                _how_many(printable_again(state, snapshot, "passphrase")) + 1,
            ),
            _step_of(recovery),
            print_again,
        ),
        "sheets": ChoiceSteps(
            range(1, MAX_SHARES + 1) if can_change else (),
            total,
            lambda count: edits.set_sheet_count(state, count),
        ),
        "needed": ChoiceSteps(
            range(1, total + 1) if can_change else (),
            needed,
            lambda value: edits.set_needed(state, value),
        ),
        "signing_key": ChoiceSteps(
            range(_NONE, _how_many(printable_again(state, snapshot, "signing_key")) + 1),
            _step_of(signing),
            signing_key,
        ),
    }
    if signing is not None and not signing.again:
        required, count = signing.quorum.required, signing.quorum.total
        steps["signing_sheets"] = ChoiceSteps(
            range(1, MAX_SHARES + 1),
            count,
            lambda value: state.set_signing_key_quorum(required, value),
        )
        steps["signing_needed"] = ChoiceSteps(
            range(1, count + 1),
            required,
            lambda value: state.set_signing_key_quorum(value, count),
        )
    return steps


def _how_many(missing: SheetSet | None) -> int:
    return len(missing.numbers) if missing is not None else 0


def _step_of(printed: SheetSet | None) -> int:
    if printed is None:
        return _NONE
    return len(printed.numbers) if printed.again else _NEW_SET


def new_sheets_folder(state: ReplacementRecoveryRequest, start: Path) -> Path:
    """The folder that the sheets are saved in: the chosen one, or one in ``start``."""

    return state.output_dir or start / "replacement-recovery-docs"


def check_new_sheets_folder(path: Path) -> JobIssue | None:
    """Tell what is wrong with the folder. It has to be new. Call it from a worker."""

    return check_save_folder(path, must_be_new=True)


@dataclass(frozen=True, slots=True)
class CountedSheets:
    """How many pages the sheets have, or why that can't be told."""

    plan: PagePlan
    problem: JobIssue | None = None

    @property
    def can_be_tried_again(self) -> bool:
        """Whether the same count can come out well later, when something on the disk is back."""

        return self.problem is not None and self.problem.code == _NOT_COUNTED.code


def count_new_sheets(state: ReplacementRecoveryRequest, sheets: NewSheets) -> CountedSheets:
    """Lay out sheets of the right size and count their pages. Call it from a worker."""

    recovery, signing = sheets.recovery, sheets.signing
    try:
        config = backup_config(state.config_path, state.paper_size, state.design, None)
        pages = PageSamples(
            config,
            recovery=recovery.quorum if recovery is not None else None,
            signing_recovery=signing.quorum if signing is not None else None,
            own_passphrase=state.inputs.passphrase,
        ).sheet_pages()
    except PagesDoNotFit:
        return CountedSheets(sheets.plan(), _DO_NOT_FIT)
    except (OSError, RuntimeError, ValueError):
        # The error can hold the passphrase: drop it.
        return CountedSheets(sheets.plan(), _NOT_COUNTED)
    return CountedSheets(sheets.plan(pages))


_DO_NOT_FIT = JobIssue(
    code="REPLACE_RECOVERY_SHEETS_DO_NOT_FIT",
    message="Doesn't fit this design",
    section="recovery",
)
_NOT_COUNTED = JobIssue(
    code="REPLACE_RECOVERY_SHEETS_NOT_COUNTED",
    message="Pages can't be counted",
    section="recovery",
)


def replace_readiness(
    sheets: NewSheets,
    counted: CountedSheets | None,
    folder_check: JobIssue | None,
    *,
    asks_newest: bool,
) -> Readiness:
    """Say whether the sheets of an opened backup can be made now.

    ``counted`` is None while the pages are counted. ``folder_check`` is what the check of the
    folder said, and ``asks_newest`` is whether it is still open which update is the last one.
    """

    if asks_newest:
        return Readiness(
            "1 question left", "asks", blocks=True, detail="Is there a newer update? Answer first."
        )
    if folder_check is not None and folder_check.severity == "error":
        if folder_check.code != "SAVE_FOLDER_EXISTS":
            return cannot_save(folder_check)
        return Readiness(
            "Already here",
            "wrong",
            blocks=True,
            way_out=WayOut("change_folder", "Change folder"),
            detail=folder_check.message,
        )
    if counted is not None and counted.problem is not None:
        return Readiness(counted.problem.message, "wrong", blocks=True)
    plan = counted.plan if counted is not None else sheets.plan()
    pdfs = format_count(plan.pdfs, "PDF")
    if plan.pages is None:
        return Readiness(f"{pdfs}, counting pages", "counting", blocks=False)
    return Readiness(f"{pdfs}, {format_count(plan.pages, 'page')}", "ready", blocks=False)


def replace_to_run(
    state: ReplacementRecoveryRequest, snapshot: OpenBackupSnapshot, start: Path
) -> ReplacementRecoveryRequest:
    """A copy of the task that makes exactly the sheets on screen. Call it from a worker."""

    sheets = new_sheets(state, snapshot)
    run = state.model_copy()
    run.output_dir = new_sheets_folder(state, start).expanduser().absolute()
    recovery, signing = _step_of(sheets.recovery), _step_of(sheets.signing)
    run.passphrase_replacement_count = recovery if recovery > _NEW_SET else None
    run.signing_key_replacement_count = signing if signing > _NEW_SET else None
    if signing <= _NEW_SET and run.signing_key_recovery_documents:
        # A single scan can contain both kinds of sheet. For a new set, read
        # all documents on those pages. Reprints need explicit signing sheets.
        pages = [*run.inputs.source_paths, *run.signing_key_recovery_documents]
        run.inputs = run.inputs.model_copy(update={"source_paths": pages})
        run.signing_key_recovery_documents = []
    look_for_sheets_among_pages(run)
    return run
