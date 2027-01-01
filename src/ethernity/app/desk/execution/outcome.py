"""How a run ended: whether something was saved, why it failed, and what can be done next.

Use all of this in the thread that does the work, because it looks at the disk: ``SaveCheck`` and
``SaveWatch`` at what was saved, and ``ending_from_error`` at the links in the path of an error.
"""

from __future__ import annotations

import errno
import os
import stat
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal, Protocol, TypeVar

from pydantic import ValidationError

from ethernity.app.desk.execution import endings
from ethernity.app.desk.execution.endings import RunStory, StoryAct, StoryButton
from ethernity.app.desk.execution.progress import RunProgress
from ethernity.app.desk.shown_text import shown_lines
from ethernity.jobs.add_files.service import AddFilesExecutionResult
from ethernity.jobs.kit.service import KitResult
from ethernity.jobs.replace.service import ReplacementResult
from ethernity.jobs.shared import issue_codes
from ethernity.jobs.shared.backup_facts import BackupResult
from ethernity.jobs.shared.documents import DocumentKind
from ethernity.jobs.shared.issues import JobValidationError
from ethernity.jobs.shared.recovery.service import RestoreResult
from ethernity.render.errors import RenderValidationError
from ethernity.security import DisposableWorkerError

SavedState = Literal["nothing", "there", "unknown"]

# How a run can end that says it saved.
SuccessKind = Literal[
    "done",
    "done_with_notes",
    "done_uncounted",
    "partly_done",
    "save_unknown",
    "saved_not_found",
]

EndingKind = (
    SuccessKind
    | Literal[
        "stopped",
        "failed_before_saving",
        "failed_while_saving",
        "saved_not_confirmed",
        "no_usable_result",
    ]
)

# "file_..." is about something the task reads, "place_..." about where it saves.
FailureReason = Literal[
    "not_ready",
    "file_refused",
    "file_missing",
    "file_unreadable",
    "disk_full",
    "place_refused",
    "place_gone",
    "document_unreadable",
    "other",
]

_Subject = Literal["file", "place"]

_DISK_FULL = frozenset({errno.ENOSPC, errno.EDQUOT})
_REFUSED = frozenset({errno.EACCES, errno.EPERM, errno.EROFS})
_MISSING = frozenset({errno.ENOENT, errno.ENOTDIR})
_UNPLUGGED = frozenset({errno.EIO, errno.ENXIO})

_ANOTHER_RUN: frozenset[StoryAct] = frozenset({"try_again", "start_again"})
_LEFT_OUT = "The error's own words are left out, because they can hold what was typed."


@dataclass(frozen=True, slots=True)
class _Look:
    """What is at a place. ``identity`` differs when something else has taken it."""

    kind: Literal["gone", "empty", "folder", "file"]
    identity: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class SaveCheck:
    """Whether a run saved something to ``place``. Every save puts all of it there in one move.

    ``found`` is what was there before, and None when it could not be looked at. ``device`` is the
    disk of the folder around it, and None when that is still to be made.
    """

    place: Path
    found: _Look | None
    device: int | None

    @classmethod
    def before(cls, place: Path) -> SaveCheck:
        return cls(place=place, found=_look(place), device=_device(place.parent))

    def after(self) -> SavedState:
        now = _look(self.place)
        if now is None or self.found is None:
            return "unknown"

        was_free = self.found.kind in ("gone", "empty")
        if now.kind in ("gone", "empty"):
            same_disk = self.device is None or _device(self.place.parent) == self.device
            return "nothing" if was_free and same_disk else "unknown"
        if was_free:
            return "there"
        if now == self.found:
            return "nothing"
        return "there" if now.kind == "file" else "unknown"


class SaveWatch:
    """Notes the places of one run, and tells afterwards whether anything was saved there.

    Name the places that are known from the start, and give ``expect`` to ``RunEvents`` for those
    that the core tells on the way.
    """

    def __init__(self, *places: Path) -> None:
        self._checks = {place: SaveCheck.before(place) for place in places}

    def expect(self, place: Path) -> None:
        """Note what is there now. The core tells a place again just before it saves."""

        self._checks[place] = SaveCheck.before(place)

    def after(self) -> SavedState:
        states = {check.after() for check in self._checks.values()}
        if "there" in states:
            return "there"
        return "nothing" if states == {"nothing"} else "unknown"


@dataclass(frozen=True, slots=True, kw_only=True)
class RunFailure:
    """Why a run failed. ``message`` is only set when it was written for the user."""

    reason: FailureReason
    saved: SavedState
    stage: str | None
    code: str
    document: DocumentKind | None = None
    path: Path | None = None
    message: str | None = None

    def after_save(self, progress: RunProgress, possible: RunStory, *, there: str) -> RunStory:
        """Show the failure stage. When the output was seen, avoid guessing why it is missing."""

        seen = self.saved == "there"
        return replace(
            possible,
            title=there if seen else possible.title,
            reason=None if seen else possible.reason,
            steps=endings.stages(progress, "failed"),
            hint=endings.ERROR_HINT,
        )

    def retry_buttons(
        self, back: StoryButton, *, change: StoryButton | None = None
    ) -> tuple[StoryButton, StoryButton]:
        """When nothing was saved, offer the useful change before a retry."""

        if self.reason in ("disk_full", "place_refused", "place_gone"):
            return endings.CHOOSE_FOLDER, endings.TRY_AGAIN
        if change is not None:
            return change, endings.TRY_AGAIN
        if self.reason in ("file_refused", "file_missing", "file_unreadable", "not_ready"):
            return back, endings.TRY_AGAIN
        return endings.TRY_AGAIN, back


RunResult = AddFilesExecutionResult | ReplacementResult | KitResult | BackupResult | RestoreResult
_Result = TypeVar("_Result", bound=RunResult, contravariant=True)


class RunStories(Protocol[_Result]):
    """The words of one task for each ending, and which files and folders they are about.

    ``marked`` is what the task reads, as the user chose it. ``folder`` is the new folder or file
    that it makes. An error only blames one of them when it names a path that belongs to it.
    ``reports_pdfs`` selects whether to check the saved PDFs. Then a PDF that is
    not in there is gone.

    ``done`` gets a kind that is already decided. Its title, lines and buttons follow from that
    alone. ``result`` and ``progress`` only fill in numbers and names.
    """

    @property
    def marked(self) -> tuple[Path, ...]: ...

    @property
    def folder(self) -> Path: ...

    @property
    def reports_pdfs(self) -> bool: ...

    def done(self, kind: SuccessKind, result: _Result, progress: RunProgress) -> RunStory: ...

    def stopped(self, progress: RunProgress) -> RunStory: ...

    def failed(self, failure: RunFailure, progress: RunProgress) -> RunStory: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class RunEnding:
    """``detail`` is the text of the error, without anything secret. Show it only when asked."""

    kind: EndingKind
    story: RunStory
    saved: SavedState
    result: RunResult | None = None
    detail: str | None = field(default=None, repr=False)

    @property
    def task_is_over(self) -> bool:
        """Whether nothing is left to do with what the user entered.

        It is kept when nothing was saved, and when the story offers "go_back". Otherwise it is not,
        also when the story names another way on: what was saved would be saved a second time.
        """

        return self.saved != "nothing" and "go_back" not in self.story.offered


def ending_from_result(
    result: object,
    *,
    progress: RunProgress,
    saved: SavedState,
    stories: RunStories,
    secrets: Iterable[str | None] = (),
) -> RunEnding:
    """The ending of a run that gave ``result``.

    ``saved`` is what ``SaveWatch`` found after the run. ``secrets`` are the passphrases in use.
    """

    secrets = tuple(secrets)
    if not isinstance(result, RunResult):
        failure = _failure(progress, saved)
        return _failed(
            failure, "The run ended without a result.", progress, stories, answered=False
        )
    kind = _success_kind(result, progress, saved, reports_pdfs=stories.reports_pdfs)
    story = _without_another_run(stories.done(kind, result, progress))
    return RunEnding(
        kind=kind,
        story=replace(story, error=""),
        saved="unknown" if kind in ("save_unknown", "saved_not_found") else "there",
        result=result,
        detail=_without_secrets(story.error, secrets) if story.error else None,
    )


def ending_from_error(
    error: BaseException,
    *,
    progress: RunProgress,
    saved: SavedState,
    stories: RunStories,
    secrets: Iterable[str | None] = (),
) -> RunEnding:
    """The ending of a run that raised ``error``. See ``ending_from_result`` for the rest."""

    secrets = tuple(secrets)
    chain = tuple(_chain(error))
    failure = _failure(progress, saved, code=_failure_code(chain), document=progress.document)
    for current in chain:
        found = _explained(failure, current, progress, stories)
        if found is not None:
            failure = found
            break
    if failure.message is not None:
        failure = replace(failure, message=_safe_text(failure.message, secrets))
    has_words = any(str(current) for current in chain)
    return _failed(failure, _error_text(chain, secrets), progress, stories, answered=has_words)


def key_test_failed(ending: RunEnding, progress: RunProgress) -> bool:
    """Whether the run failed while it tested the key with the new pages, so nothing was saved."""

    failed = ending.kind in ("failed_before_saving", "no_usable_result")
    return (
        failed
        and ending.saved == "nothing"
        and progress.testing
        and not (progress.test.backup_is_open)
    )


def ended_well(ending: RunEnding) -> bool:
    """Whether the run saved all that it made, as far as anybody can see."""

    return ending.kind in ("done", "done_with_notes", "done_uncounted")


def ending_from_stop(*, progress: RunProgress, stories: RunStories) -> RunEnding:
    """The ending of a run that was stopped. It can't be stopped any more once it is saving."""

    return RunEnding(kind="stopped", story=stories.stopped(progress), saved="nothing")


def _success_kind(
    result: RunResult, progress: RunProgress, saved: SavedState, *, reports_pdfs: bool
) -> SuccessKind:
    """The one decision about a run that says it saved. What is said about it follows from this.

    The run checked its PDFs and saved them, so its word holds until something speaks against it.
    That a PDF or the place can't be looked at does not. These do, the strongest first:

    - Nothing new is at the place. This look is the last one, so it also counts when the PDFs were
      still seen before it.
    - No PDF is left. When the place can't be looked at either, the drive may be gone and the PDFs
      with it.
    - Some PDFs are gone, or the task says that it only did a part.
    """

    documents = result.documents if reports_pdfs and not isinstance(result, RestoreResult) else ()
    gone = len(result.output_paths) - len(documents) if reports_pdfs else 0
    if saved == "nothing":
        return "saved_not_found"
    if gone > 0 and not documents and saved == "unknown":
        return "save_unknown"
    if gone > 0 or (isinstance(result, AddFilesExecutionResult) and result.partial):
        return "partly_done"
    if any(warning.severity == "warning" for warning in progress.warnings):
        return "done_with_notes"
    if any(document.pages is None for document in documents):
        return "done_uncounted"
    return "done"


def _failure(
    progress: RunProgress,
    saved: SavedState,
    *,
    code: str = issue_codes.RUNTIME_ERROR,
    document: DocumentKind | None = None,
) -> RunFailure:
    # Until it saves it can be stopped, or is being stopped. Then nothing of it is there.
    saving = not progress.can_stop and not progress.stopping
    return RunFailure(
        reason="other",
        saved=saved if saving else "nothing",
        stage=progress.stage,
        code=code,
        document=document,
    )


def _failed(
    failure: RunFailure,
    detail: str,
    progress: RunProgress,
    stories: RunStories,
    *,
    answered: bool,
) -> RunEnding:
    story = stories.failed(failure, progress)
    if failure.saved != "nothing":
        story = _without_another_run(story)
    kind: EndingKind = "no_usable_result"
    if answered:
        kind = _failed_kind(failure.saved, progress)
    return RunEnding(kind=kind, story=story, saved=failure.saved, detail=detail)


def _failed_kind(saved: SavedState, progress: RunProgress) -> EndingKind:
    if saved == "there":
        return "saved_not_confirmed"
    if saved == "unknown":
        return "save_unknown"
    if progress.can_stop or progress.stopping:
        return "failed_before_saving"
    return "failed_while_saving"


def _without_another_run(story: RunStory) -> RunStory:
    """A second run would make a second backup next to one that may be there."""

    steps = tuple(step for step in story.steps if step.act not in _ANOTHER_RUN)
    buttons = tuple(button for button in story.buttons if button.act not in _ANOTHER_RUN)
    return replace(story, steps=steps, buttons=buttons)


def _explained(
    failure: RunFailure, error: BaseException, progress: RunProgress, stories: RunStories
) -> RunFailure | None:
    """What ``error`` says about the failure. None when it says nothing and its cause may."""

    if isinstance(error, JobValidationError):
        return replace(failure, reason="not_ready", message=str(error))
    if isinstance(error, RenderValidationError):
        return None if _was_not_checked(error) else replace(failure, reason="document_unreadable")
    if not isinstance(error, OSError):
        return None
    if error.errno is None:
        # Raised again with a text of its own. When its cause knows more, that comes next.
        return None
    reading = _is_reading(progress)
    path = Path(error.filename) if isinstance(error.filename, str) else None
    if path is not None:
        subject = _belongs_to(path, stories, progress)
    elif error.errno in _UNPLUGGED:
        # Reading or writing an open file fails without its name, so the stage has to tell.
        subject = "file" if reading else "place"
    else:
        # It may be about no file at all: a new process can be refused as well.
        subject = None
    reason = _disk_reason(error.errno, subject)
    return replace(failure, reason=reason, path=None if reason == "other" else path)


def _is_reading(progress: RunProgress) -> bool:
    return progress.stage_index <= 0


def _was_not_checked(error: RenderValidationError) -> bool:
    """Whether the check of a PDF could not be done, so that nothing is known about the PDF.

    A worker that did its check and found a fault has no cause. One that could not start has.
    """

    return any(
        isinstance(cause, OSError)
        or (isinstance(cause, DisposableWorkerError) and cause.__cause__ is not None)
        for cause in _chain(error)
    )


def _disk_reason(number: int, subject: _Subject | None) -> FailureReason:
    """What the number of the error means for what it is about."""

    if number in _DISK_FULL:
        return "disk_full"
    if subject is None:
        return "other"
    if number in _UNPLUGGED:
        return "file_unreadable" if subject == "file" else "place_gone"
    if number in _REFUSED:
        return "file_refused" if subject == "file" else "place_refused"
    if number in _MISSING:
        return "file_missing" if subject == "file" else "place_gone"
    return "other"


def _belongs_to(path: Path, stories: RunStories, progress: RunProgress) -> _Subject | None:
    """Whether a path is of something the task reads or of where it saves. None when of neither.

    The nearest one counts when one is inside the other. The stage only decides between equals.
    """

    path = _without_links(path)
    tops = [_without_links(top) for top in stories.marked]
    to_file = min((_steps(path, top) for top in tops if path.is_relative_to(top)), default=None)
    folder = progress.folder or stories.folder
    folder = _without_links(folder.parent) / folder.name
    is_of_saving = _is_of_saving(path, folder, reading=_is_reading(progress))
    to_place = _steps(path, folder.parent) if is_of_saving else None

    if to_file is None or to_place is None:
        return "file" if to_file is not None else "place" if to_place is not None else None
    if to_file == to_place:
        return "file" if _is_reading(progress) else "place"
    return "file" if to_file < to_place else "place"


def _is_of_saving(path: Path, folder: Path, *, reading: bool) -> bool:
    """Whether a task touches ``path`` in order to save ``folder``.

    It looks at the folders above. Beside ``folder`` it makes a hidden one, which is moved into
    place at the end. The real name of ``folder`` is not known until then, so while the task makes
    something, all that is directly beside it counts. Anything else in there is not of this run.
    """

    if folder.is_relative_to(path) or path.is_relative_to(folder):
        return True
    if not path.is_relative_to(folder.parent):
        return False
    first, *below = path.relative_to(folder.parent).parts
    if reading:
        return first.startswith(".") and not below
    return first.startswith(".") or not below


def _steps(path: Path, other: Path) -> int:
    return abs(len(path.parts) - len(other.parts))


def _without_links(path: Path) -> Path:
    """The core may follow a link before it uses a path, or not."""

    try:
        return Path(os.path.realpath(path))
    except ValueError:
        return path


def _chain(error: BaseException) -> Iterator[BaseException]:
    """The error and what led to it, as Python would print it, without going in circles."""

    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        yield current
        if current.__cause__ is not None:
            current = current.__cause__
        else:
            current = None if current.__suppress_context__ else current.__context__


def _failure_code(chain: tuple[BaseException, ...]) -> str:
    """Keep the first specific code. Only explicit causes can supply a wrapper's code."""

    for error in chain:
        code = getattr(error, "code", None)
        if isinstance(code, str) and code != issue_codes.RUNTIME_ERROR:
            return code or issue_codes.RUNTIME_ERROR
        if error.__cause__ is None:
            break
    return issue_codes.RUNTIME_ERROR


def _error_text(chain: tuple[BaseException, ...], secrets: tuple[str | None, ...]) -> str:
    names = [type(error).__name__ for error in chain]
    lines = [
        f"{name}: {text}" if (text := str(error)) else name
        for name, error in zip(names, chain, strict=True)
    ]
    text = _safe_text("\n".join(lines), secrets)
    if text is None or any(_quotes_input(error) for error in chain):
        return "\n".join([*names, _LEFT_OUT])
    return text


def error_words(error: BaseException, secrets: Iterable[str | None]) -> str | None:
    """The words of an error as they can be shown.

    None when it has none, and when something that was typed is in them. ``secrets`` are the
    passphrases in use. An error that repeats another value is noticed without them.
    """

    words = str(error).strip()
    if not words or _quotes_input(error):
        return None
    return _safe_text(words, tuple(secrets))


def _quotes_input(error: BaseException) -> bool:
    """Whether pydantic is anywhere behind an error. Its text repeats the value it refused."""

    seen: set[int] = set()
    waiting: list[BaseException | None] = [error]
    while waiting:
        current = waiting.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, ValidationError):
            return True
        waiting += (current.__cause__, current.__context__)
    return False


def _safe_text(text: str, secrets: tuple[str | None, ...]) -> str | None:
    """The text as it can be shown, or None when something that was typed is in it.

    Give it the text as it came. Once it is made printable, a passphrase can look different.
    """

    # "input_value=" is how pydantic repeats a value, also when its text was copied elsewhere.
    if "input_value=" in text:
        return None
    if any(secret and _is_quoted(secret, text) for secret in secrets):
        return None
    return shown_lines(text)


def _without_secrets(text: str, secrets: tuple[str | None, ...]) -> str:
    safe = _safe_text(text, secrets)
    return _LEFT_OUT if safe is None else safe


def _is_quoted(secret: str, text: str) -> bool:
    """Whether the text repeats a passphrase, also with other spaces, escaped or made printable."""

    spellings = (secret, repr(secret)[1:-1], ascii(secret)[1:-1])
    plain = _plain(text)
    return secret in text or any(_plain(spelling) in plain for spelling in spellings)


def _plain(text: str) -> str:
    """The text with one space for everything between its words that is no letter or sign.

    So it does not matter which of these were replaced before, nor by what. Whether ``repr`` escapes
    a quote depends on the rest of a text.
    """

    signs = "".join(
        char if char.isprintable() and char != "\N{REPLACEMENT CHARACTER}" else " " for char in text
    )
    return " ".join(signs.split()).replace("\\'", "'")


def _look(place: Path) -> _Look | None:
    try:
        info = place.stat()
        if not stat.S_ISDIR(info.st_mode):
            size = (info.st_size, info.st_mtime_ns)
            return _Look("file", (info.st_dev, info.st_ino, *size))
        with os.scandir(place) as entries:
            kind = "empty" if next(entries, None) is None else "folder"
        return _Look(kind, (info.st_dev, info.st_ino))
    except (FileNotFoundError, NotADirectoryError):
        return _Look("gone")
    except (OSError, ValueError):
        return None


def _device(folder: Path) -> int | None:
    try:
        info = folder.stat()
    except (OSError, ValueError):
        return None
    return info.st_dev if stat.S_ISDIR(info.st_mode) else None


__all__ = [
    "EndingKind",
    "FailureReason",
    "RunEnding",
    "RunFailure",
    "RunStories",
    "RunResult",
    "SaveCheck",
    "SaveWatch",
    "SavedState",
    "SuccessKind",
    "ended_well",
    "ending_from_error",
    "ending_from_result",
    "ending_from_stop",
    "key_test_failed",
    "error_words",
]
