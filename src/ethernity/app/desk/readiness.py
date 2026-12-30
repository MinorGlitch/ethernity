"""Whether a task can go on, in a few words, and what helps when it can't."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from ethernity.app.desk.printing.page_plan import (
    BackupCount,
    PagePlan,
    backup_count_key,
    documents_to_make,
)
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.shared.file_summary import format_count
from ethernity.jobs.shared.issues import TaskIssue

ReadinessKind = Literal["ready", "counting", "asks", "wrong"]
WayOutKey = Literal["show_biggest", "leave_out", "change_folder"]


@dataclass(frozen=True, slots=True)
class WayOut:
    """What the button does instead of going on. ``key`` says what, ``label`` is what it reads."""

    key: WayOutKey
    label: str


@dataclass(frozen=True, slots=True)
class Readiness:
    """One line about a task.

    - ``kind`` is "ready", "counting" while pages are counted, "asks" when something is still to be
      filled in, and "wrong" when something has to change.
    - ``blocks`` is whether the task can't go on now. Counting doesn't block.
    - ``way_out`` is the one thing that helps, if there is one.
    - ``detail`` says more than ``words``, for where there is room.
    """

    words: str
    kind: ReadinessKind
    blocks: bool
    way_out: WayOut | None = None
    detail: str | None = None


_SHOW_BIGGEST = WayOut("show_biggest", "Show the biggest")
_CHANGE_FOLDER = WayOut("change_folder", "Change folder")

_SAVE_FOLDER_UNUSABLE = TaskIssue(
    code="SAVE_FOLDER_UNUSABLE", message="this folder can't be opened", section="output"
)

# Short words for problems that take a whole sentence to explain. The others are short already.
_SHORT_WORDS = {
    "BACKUP_TOO_LARGE": "Too much for paper",
    "BACKUP_TOO_MANY_BYTES": "Too much for paper",
    "BACKUP_TOO_MANY_FILES": "Too many files",
    "BACKUP_FILES_EMPTY": "No files in there",
    "BACKUP_FILES_UNREADABLE": "Files can't be read",
    "BACKUP_PASSPHRASE_TOO_LONG": "Passphrase too long",
    "BACKUP_PASSPHRASE_UNUSABLE": "Passphrase can't be used",
    "BACKUP_PAGES_NOT_COUNTED": "Pages can't be counted",
    "BACKUP_PAGES_DO_NOT_FIT": "Doesn't fit this design",
    "BACKUP_BASE_DIR_GONE": "Check your options",
    "BACKUP_BASE_DIR_LINKED": "Check your options",
    "BACKUP_BASE_DIR_LOCKED": "Check your options",
    "BACKUP_OUTSIDE_BASE_DIR": "Check your options",
    "SETTINGS_FILE_UNUSABLE": "Settings can't be read",
}


def backup_readiness(
    state: BackupRequest, count: BackupCount | None, destination_check: TaskIssue | None
) -> Readiness:
    """Say whether a new backup can be reviewed.

    ``count`` is the last one there is. It is left aside when the backup has changed since.
    ``destination_check`` is what ``check_save_folder`` said, or None when it found nothing or is
    not back yet. Validating looks at the save folder too, so call this from a worker.
    """

    if not state.marked:
        return Readiness("Mark something to back up", "asks", blocks=True)
    if count is not None and count.key != backup_count_key(state):
        count = None
    checks = (destination_check,) if destination_check is not None else ()
    try:
        issues = (*state.issues(), *checks)
    except (OSError, RuntimeError):
        # The save folder is all that validating can fail to look at. RuntimeError is for the home
        # folder of nobody.
        issues = (*checks, _SAVE_FOLDER_UNUSABLE)
    problem = next((issue for issue in issues if issue.severity == "error"), None)
    if problem is not None:
        checked = _wrong_choice(problem)
    else:
        pdfs = format_count(documents_to_make(state).pdfs, "PDF")
        checked = Readiness(f"{pdfs}, counting pages", "counting", blocks=False)
    return with_backup_count(checked, count)


def with_backup_count(checked: Readiness, count: BackupCount | None) -> Readiness:
    """Combine the last disk check with a later measurement, without checking the disk again."""
    if count is None or checked.kind == "asks":
        return checked
    if count.problem is not None:
        return _count_problem(count, count.problem)
    if checked.blocks or count.plan is None:
        return checked
    return Readiness(_pages_words(count.plan), "ready", blocks=False)


def is_counting(state: BackupRequest, count: BackupCount | None) -> bool:
    """Whether the pages of this backup are not known yet. ``count`` is the one it has now."""

    unknown = count is None or (count.plan is None and count.problem is None)
    return unknown and bool(state.marked)


def review_waits_for_count(
    state: BackupRequest, count: BackupCount | None, last: BackupCount | None
) -> bool:
    """Whether a review has to wait until the pages are counted.

    It only does when ``last``, the last count that came to its end, found a problem. The change
    since then may not have solved it. Otherwise the last look can open while pages are counted.
    """

    return last is not None and last.problem is not None and is_counting(state, count)


def _count_problem(count: BackupCount, problem: TaskIssue) -> Readiness:
    way_out = None
    if count.problem_paths:
        label = "Leave it out" if len(count.problem_paths) == 1 else "Leave them out"
        way_out = WayOut("leave_out", label)
    elif problem.code in ("BACKUP_TOO_LARGE", "BACKUP_TOO_MANY_BYTES"):
        way_out = _SHOW_BIGGEST
    words = _SHORT_WORDS.get(problem.code)
    return Readiness(
        words or problem.message,
        "wrong",
        blocks=True,
        way_out=way_out,
        detail=problem.message if words else None,
    )


def cannot_save(issue: TaskIssue) -> Readiness:
    """What a task says when its save place can't be used. ``issue`` says why."""

    return Readiness(
        "Can't save here", "wrong", blocks=True, way_out=_CHANGE_FOLDER, detail=issue.message
    )


def _wrong_choice(issue: TaskIssue) -> Readiness:
    if issue.section == "output" or issue.code.startswith("SAVE_FOLDER_"):
        return cannot_save(issue)
    return Readiness("Check your choices", "wrong", blocks=True, detail=issue.message)


def _pages_words(plan: PagePlan) -> str:
    pdfs = format_count(plan.pdfs, "PDF")
    if plan.pages is None:
        return f"{pdfs}, counting pages"
    pages = format_count(plan.pages, "page")
    return f"{pdfs}, {pages}" if plan.exact else f"{pdfs}, about {pages}"


__all__ = [
    "Readiness",
    "ReadinessKind",
    "WayOut",
    "WayOutKey",
    "backup_readiness",
    "cannot_save",
    "is_counting",
    "review_waits_for_count",
    "with_backup_count",
]
