"""Replace's display values and the request to submit. No widget or workflow state."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from ethernity.app.desk.opening.backup_snapshot import OpenBackupSnapshot, files_with, scans_in
from ethernity.app.desk.printing.page_plan import (
    DocumentPages,
    PagePlan,
    PageSamples,
    PagesDoNotFit,
)
from ethernity.app.desk.readiness import Readiness, WayOut, cannot_save
from ethernity.app.desk.widgets.choices import CANNOT_STEP, ChoiceRow
from ethernity.crypto.sharding import MAX_SHARES
from ethernity.jobs.replace.request import ReplacementRecoveryRequest as Request
from ethernity.jobs.shared.backup import backup_config
from ethernity.jobs.shared.backup_facts import SheetQuorum
from ethernity.jobs.shared.documents import DocumentKind
from ethernity.jobs.shared.file_summary import format_count
from ethernity.jobs.shared.issues import TaskIssue
from ethernity.jobs.shared.output_checks import check_save_folder
from ethernity.jobs.shared.recovery.recovery_inputs import SheetKind

if TYPE_CHECKING:
    from ethernity.app.desk.opening.open_backup import OpenBackup

OLD_SHEETS_WORK = "Enough of the old shards still open it."
SHEETS_DO_NOT_MIX = "Old and new shards don't mix."
WORKS_WITH_THE_REST = "It works with the shards you have left."


@dataclass(frozen=True, slots=True)
class SheetSet:
    quorum: SheetQuorum
    numbers: tuple[int, ...]
    again: bool = False

    @classmethod
    def new(cls, needed: int, total: int) -> SheetSet:
        return cls(SheetQuorum(needed, total), tuple(range(1, total + 1)))

    def documents(self, kind: DocumentKind, pages: int | None) -> tuple[DocumentPages, ...]:
        return tuple(
            DocumentPages(kind=kind, number=i, total=self.quorum.total, pages=pages)
            for i in self.numbers
        )


@dataclass(frozen=True, slots=True)
class NewSheets:
    recovery: SheetSet | None
    signing: SheetSet | None = None

    def plan(self, pages: int | None = None) -> PagePlan:
        main = self.recovery.documents("sheet", pages) if self.recovery else ()
        keys = self.signing.documents("signing_sheet", pages) if self.signing else ()
        return PagePlan(documents=main + keys, exact=True)


def about_the_old_sheets(sheets: NewSheets) -> str:
    if not sheets.recovery:
        return "The shards stay as they are."
    if sheets.recovery.again:
        return WORKS_WITH_THE_REST
    return f"{OLD_SHEETS_WORK} {SHEETS_DO_NOT_MIX}"


def _missing(state: Request, backup: OpenBackupSnapshot | None, kind: SheetKind) -> SheetSet | None:
    if backup is None:
        return None
    loaded = (
        state.recovery_documents or state.recovery_payload_files
        if kind == "passphrase"
        else files_with(backup.sheets, kind)
    )
    count = backup.sheet_count(kind)
    if not loaded or not count or not count.complete or not count.others:
        return None
    return SheetSet(SheetQuorum(count.needed, count.total), count.others, True)


def _select(
    enabled: bool, missing: SheetSet | None, copies: int | None, needed: int, total: int
) -> SheetSet | None:
    if not enabled:
        return None
    if missing and copies:
        return SheetSet(missing.quorum, missing.numbers[:copies], True)
    return SheetSet.new(needed, total)


def new_sheets(state: Request, snapshot: OpenBackupSnapshot | None) -> NewSheets:
    return NewSheets(
        _select(
            state.create_passphrase_recovery,
            _missing(state, snapshot, "passphrase"),
            state.passphrase_replacement_count,
            state.recovery_threshold,
            state.recovery_document_count,
        ),
        _select(
            state.makes_signing_key_sheets,
            _missing(state, snapshot, "signing_key"),
            state.signing_key_replacement_count,
            *state.signing_key_recovery_quorum(),
        ),
    )


@dataclass(frozen=True, slots=True)
class SheetChoices:
    sheets: NewSheets
    rows: tuple[ChoiceRow, ...]
    options: tuple[ChoiceRow, ...]


def _row(
    key: str,
    label: str,
    value: str,
    changed: bool,
    *,
    down: bool = False,
    up: bool = False,
    hint: str | None = None,
    pick: bool = False,
) -> ChoiceRow:
    return ChoiceRow(
        key=key,
        label=label,
        value=value,
        hint=hint,
        changed=changed,
        kind="pick" if pick else "step",
        can_go_down=down,
        can_go_up=up,
    )


def _mode(
    key: str, chosen: SheetSet | None, missing: SheetSet | None, allow_none: bool
) -> ChoiceRow:
    signing = key == "signing_key"
    if chosen is None:
        words = "no shards" if signing else "none"
    elif not chosen.again:
        words = "own shards" if signing else "a new set"
    elif len(chosen.numbers) == 1:
        words = f"only shard {chosen.numbers[0]}"
    else:
        words = f"{len(chosen.numbers)} old shards"
    copies = len(chosen.numbers) if chosen and chosen.again else 0
    hint = (
        "Or only shards that are missing"
        if missing
        else "To print an old shard again, load the others"
    )
    return _row(
        key,
        "Signing key" if signing else "Print",
        words,
        bool(chosen) if signing else not chosen or chosen.again,
        down=bool(copies or (allow_none and chosen)),
        up=not chosen or bool(missing and copies < len(missing.numbers)),
        hint="Adding files and new shards need it" if signing else hint,
        pick=not allow_none and not missing,
    )


def _numbers(
    sheets: SheetSet | None, state: Request, *, signing: bool = False
) -> tuple[ChoiceRow, ...]:
    quorum = sheets.quorum if sheets else None
    can_edit = bool(sheets and not sheets.again)
    own = state.signing_key_recovery_count is not None
    return (
        _row(
            "signing_sheets" if signing else "sheets",
            "Signing key shards" if signing else "Shards",
            str(quorum.total) if quorum else "none",
            own if signing else state.recovery_document_count != 3,
            down=bool(can_edit and quorum and quorum.total > 1),
            up=bool(can_edit and quorum and quorum.total < MAX_SHARES),
        ),
        _row(
            "signing_needed" if signing else "needed",
            "Signing key shards needed" if signing else "Needed",
            str(quorum.required) if quorum else "none",
            own if signing else state.recovery_threshold != 2,
            down=bool(can_edit and quorum and quorum.required > 1),
            up=bool(can_edit and quorum and quorum.required < quorum.total),
        ),
    )


def replace_choices(state: Request, opened: OpenBackup) -> SheetChoices:
    snapshot, source = opened.snapshot, opened.source
    sheets = new_sheets(state, snapshot)
    main, keys = sheets.recovery, sheets.signing
    rows = (
        _mode("print", main, _missing(state, snapshot, "passphrase"), keys is not None),
        *_numbers(main, state),
        _mode("signing_key", keys, _missing(state, snapshot, "signing_key"), True),
    )
    if not source:
        return SheetChoices(sheets, rows, ())
    sources = {"text": "pasted text", "text_file": "a text file", "export": "exported codes"}
    reading = not snapshot and bool(opened.sheet_files)
    old = bool(snapshot and snapshot.sheet_count("signing_key"))
    options = [
        _row(
            "source",
            "Read from",
            sources.get(source.form, "pages"),
            not source.takes_files,
            hint="Text typed off the pages",
        ),
        _row(
            "signing_sheets_from",
            "Signing key from",
            "being read" if reading else "its old shards" if old else "backup",
            reading or old,
            hint="To print one of those again",
            pick=True,
        ),
    ]
    if keys and not keys.again:
        options.extend(_numbers(keys, state, signing=True))
    return SheetChoices(sheets, rows, tuple(options))


def step_replace_choice(
    state: Request, opened: OpenBackup, key: str, step: int
) -> TaskIssue | None:
    """The displayed arrows also gate rapid key repeats at a boundary."""
    choices = replace_choices(state, opened)
    row = next((r for r in choices.rows + choices.options if r.key == key), None)
    if not row or not (row.can_go_up if step > 0 else row.can_go_down):
        return CANNOT_STEP
    if key == "sheets":
        state.set_sheet_count(state.recovery_document_count + step)
    elif key == "needed":
        state.set_needed(state.recovery_threshold + step)
    elif key in ("signing_sheets", "signing_needed"):
        required, total = state.signing_key_recovery_quorum()
        if key == "signing_sheets":
            total += step
        else:
            required += step
        state.set_signing_key_quorum(required, total)
    else:
        chosen = choices.sheets.signing if key == "signing_key" else choices.sheets.recovery
        # The sequence is off, a fresh set, then one or more missing originals.
        current = -1 if chosen is None else len(chosen.numbers) if chosen.again else 0
        target = current + step
        if key == "print":
            state.create_passphrase_recovery = target >= 0
            state.passphrase_replacement_count = target if target > 0 else None
        else:
            state.set_signing_key_sheets(target >= 0)
            if target > 0:
                state.signing_key_replacement_count = target
            if target < 0 and not state.create_passphrase_recovery:
                state.create_passphrase_recovery = True
                state.passphrase_replacement_count = None
    return None


@dataclass(frozen=True, slots=True)
class CountedSheets:
    plan: PagePlan
    problem: TaskIssue | None = None

    @property
    def can_be_tried_again(self) -> bool:
        return (
            self.problem is not None and self.problem.code == "REPLACE_RECOVERY_SHEETS_NOT_COUNTED"
        )


def count_new_sheets(state: Request, sheets: NewSheets) -> CountedSheets:
    try:
        samples = PageSamples(
            backup_config(state.config_path, state.paper_size, state.design, None),
            recovery=sheets.recovery.quorum if sheets.recovery else None,
            signing_recovery=sheets.signing.quorum if sheets.signing else None,
            own_passphrase=state.passphrase,
        )
        return CountedSheets(sheets.plan(samples.sheet_pages()))
    except PagesDoNotFit:
        code, message = "REPLACE_RECOVERY_SHEETS_DO_NOT_FIT", "Doesn't fit this design"
    except (ValueError, RuntimeError, OSError):
        code, message = "REPLACE_RECOVERY_SHEETS_NOT_COUNTED", "Pages can't be counted"
    return CountedSheets(sheets.plan(), TaskIssue(code=code, message=message, section="recovery"))


def replace_readiness(
    sheets: NewSheets,
    counted: CountedSheets | None,
    folder_check: TaskIssue | None,
    *,
    asks_newest: bool,
) -> Readiness:
    if asks_newest:
        return Readiness(
            "1 question left", "asks", True, detail="Is there a newer update? Answer first."
        )
    if folder_check and folder_check.severity == "error":
        if folder_check.code == "SAVE_FOLDER_EXISTS":
            return Readiness(
                "Already here",
                "wrong",
                True,
                WayOut("change_folder", "Change folder"),
                folder_check.message,
            )
        return cannot_save(folder_check)
    if counted and counted.problem:
        return Readiness(counted.problem.message, "wrong", True)
    plan = counted.plan if counted else sheets.plan()
    pdfs = format_count(plan.pdfs, "PDF")
    if plan.pages is None:
        return Readiness(f"{pdfs}, counting pages", "counting", False)
    return Readiness(f"{pdfs}, {format_count(plan.pages, 'page')}", "ready", False)


def new_sheets_folder(state: Request, start: Path) -> Path:
    return state.output_dir or start / "replacement-recovery-docs"


def check_new_sheets_folder(path: Path) -> TaskIssue | None:
    return check_save_folder(path, must_be_new=True)


def replace_to_run(state: Request, snapshot: OpenBackupSnapshot, start: Path) -> Request:
    run = state.model_copy()
    run.output_dir = new_sheets_folder(state, start).expanduser().absolute()
    sheets = new_sheets(state, snapshot)
    main, keys = sheets.recovery, sheets.signing
    run.passphrase_replacement_count = len(main.numbers) if main and main.again else None
    run.signing_key_replacement_count = len(keys.numbers) if keys and keys.again else None
    if run.signing_key_replacement_count:
        scans = scans_in(files_with(snapshot.sheets, "signing_key"))
        run.signing_key_recovery_documents = [p for p in state.source_paths if p in scans]
        run.source_paths = [p for p in state.source_paths if p not in scans]
    if not (run.passphrase or run.recovery_documents or run.recovery_payload_files):
        run.assess_source()
    return run
