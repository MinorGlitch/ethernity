"""What Add files says before, during and after its run."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path

from ethernity.formats.extension_mode import UpdateMode
from ethernity.tasks.add_files import (
    AddFilesTaskState,
    UpdateCount,
    problem_words,
    update_documents,
    update_name,
)
from ethernity.tasks.backup_facts import SheetQuorum
from ethernity.tasks.endings import (
    ERROR_HINT,
    RunStory,
    StepState,
    StoryAct,
    StoryButton,
    StoryStep,
    StoryText,
    story_buttons,
)
from ethernity.tasks.file_scan import InputMeasure, format_size
from ethernity.tasks.file_summary import format_count
from ethernity.tasks.models import DocumentKind, TaskExecutionResult
from ethernity.tasks.open_backup import NewestAnswer, OpenBackupSnapshot
from ethernity.tasks.page_plan import PagePlan
from ethernity.tasks.run_ending import FailureReason, RunFailure, SuccessKind
from ethernity.tasks.run_progress import RunProgress
from ethernity.tasks.shown_text import shown_text
from ethernity.workflows.shared import issue_codes

_OWN_LABELS: dict[StoryAct, str] = {
    "go_back": "Back to the files",
    "only_sheets": "Make only the sheets",
}
_PDF_NAMES: dict[DocumentKind, str] = {
    "backup": "pages of the update",
    "guide": "recovery guide",
    "sheet": "new sheet",
}

_SHEETS_STAGE = "Make new sheets"
_NOTHING_SAVED = StoryText("Nothing was saved", "Your files and the backup are still open.")
_FOLDER_GONE = StoryText("This folder can't be reached.", "The drive may have been unplugged.")

# After the name of the file.
_FILE_REASONS: dict[FailureReason, tuple[str, str]] = {
    "file_refused": ("can't be opened.", "Allow Ethernity to read it, or leave it out."),
    "file_missing": ("is no longer there.", "Leave it out, or load it from where it is now."),
    "file_unreadable": ("can't be read.", "Is its drive still plugged in?"),
}
_PLACE_REASONS: dict[FailureReason, StoryText] = {
    "disk_full": StoryText("The disk is full.", "Make room, or save the update somewhere else."),
    "place_refused": StoryText("This folder is read-only.", "Save the update somewhere else."),
    "place_gone": _FOLDER_GONE,
}
# These are found before anything is made. The words are those of the bar.
_WRONG_FILES = frozenset(
    {
        issue_codes.ADD_FILES_NO_CHANGES,
        issue_codes.DELETE_NOT_SUPPORTED,
        issue_codes.INVALID_INPUT,
        issue_codes.ADD_FILES_NOT_REBUILDABLE,
        issue_codes.EXTENSION_TOO_LARGE,
        issue_codes.NOT_FOUND,
    }
)


@dataclass(frozen=True, slots=True, kw_only=True)
class SheetsLeftStory(RunStory):
    """An update that is saved without its new sheets.

    ``sheets`` are those that were asked for. Add files is empty by the time that Replace sheets
    makes them, so the ending brings them along.
    """

    sheets: SheetQuorum


@dataclass(frozen=True, slots=True, kw_only=True)
class AddFilesStories:
    """The words for one update.

    - ``name`` is the one of the update, such as "Update 03", and ``number`` its number.
    - ``cumulative`` is whether the update has everything that the ones before it have.
    - ``said_last`` is whether only the word of the user says that nothing newer was printed.
    """

    name: str
    number: int
    cumulative: bool
    said_last: bool
    plan: PagePlan
    measure: InputMeasure | None
    sheets: SheetQuorum | None
    marked: tuple[Path, ...] = field(repr=False)
    folder: Path

    @classmethod
    def of(
        cls,
        approved: AddFilesTaskState,
        snapshot: OpenBackupSnapshot,
        count: UpdateCount,
        answer: NewestAnswer | None,
    ) -> AddFilesStories:
        """Take what was approved: the copy that ``update_to_run`` made."""

        if approved.output_dir is None or snapshot.newest is None:
            raise ValueError("Open a backup and choose a folder first.")
        mode = snapshot.update_mode or approved.update_mode or UpdateMode.CUMULATIVE
        return cls(
            name=update_name(snapshot),
            number=snapshot.newest.index + 1,
            cumulative=mode == UpdateMode.CUMULATIVE,
            said_last=answer == "said_last",
            plan=count.plan or update_documents(approved),
            measure=count.measure,
            sheets=approved.new_sheets,
            marked=approved.new_files,
            folder=approved.output_dir,
        )

    @property
    def reports_pdfs(self) -> bool:
        return True

    @property
    def _update(self) -> str:
        """The name of the update inside a sentence."""

        return f"update {self.number:02}"

    def confirm(self) -> RunStory:
        """The last look before the run."""

        pdfs = format_count(self.plan.pdfs, "PDF")
        pages = "" if self.plan.pages is None else format_count(self.plan.pages, "page")
        below = f"update {self.number - 1:02}" if self.number > 1 else "the original"
        goes_in = f"on top of {below}"
        if self.measure is not None:
            files = format_count(self.measure.files, "file")
            goes_in = f"{files}, {format_size(self.measure.bytes)}, {goes_in}"
        return RunStory(
            title=f"Create {self._update}?",
            sentence=goes_in,
            outcomes=(StoryText(pdfs, pages),),
            notes=(
                StoryText(
                    f"Once printed, {self._update} is the newest.",
                    "Always load it before the next update.",
                ),
            ),
            buttons=(StoryButton("create", f"Create {pdfs}"), StoryButton("go_back", "Go back")),
            first_button="create",
            folder=self.folder,
        )

    def running(self, progress: RunProgress) -> RunStory:
        """The run itself, also while it is saving or stopping."""

        title, sentence = f"Making {self._update}", "Saved once everything is checked"
        hint = "Saving. This can't be stopped now."
        if progress.stopping:
            title, sentence = "Stopping", "The step that is running has to end first"
            hint = "Nothing will be saved."
        elif progress.stage == _SHEETS_STAGE:
            sentence = f"{self.name} is saved. Its new sheets come next."
            hint = "This can't be stopped now."
        elif progress.can_stop:
            hint = "esc stops and saves nothing"
        done = str(len(progress.finished))
        pdfs = progress.pdfs
        return RunStory(
            title=title,
            sentence=sentence,
            outcomes=(StoryText(done, f"of {format_count(pdfs, 'PDF')}"),) if pdfs else (),
            steps=_steps(progress, "waiting" if progress.stopping else "running"),
            hint=hint,
            folder=self.folder,
        )

    def stopped(self, progress: RunProgress) -> RunStory:
        return RunStory(
            title="Stopped",
            sentence="before anything was saved",
            outcomes=(_NOTHING_SAVED,),
            steps=_steps(progress, "waiting"),
            buttons=_buttons("go_back", "start_again"),
            first_button="go_back",
        )

    def failed(self, failure: RunFailure, progress: RunProgress) -> RunStory:
        steps = _steps(progress, "failed")
        if failure.saved != "nothing":
            there = failure.saved == "there"
            story = self._look_first(
                f"{self.name} is there, but the save was not confirmed"
                if there
                else f"{self.name} may be there",
                None if there else self._reason(failure),
            )
        else:
            acts = _way_on(failure)
            story = RunStory(
                title=f"{self.name} was not made",
                sentence=(
                    f"It failed at '{failure.stage}'"
                    if failure.stage
                    else "It failed before it began"
                ),
                outcomes=(_NOTHING_SAVED,),
                reason=self._reason(failure),
                buttons=_buttons(*acts),
                first_button=acts[0],
            )
        return replace(story, steps=steps, hint=ERROR_HINT)

    def done(
        self, kind: SuccessKind, result: TaskExecutionResult, progress: RunProgress
    ) -> RunStory:
        match kind:
            case "done" | "done_with_notes" | "done_uncounted":
                return self._ready(result, progress)
            case "partly_done":
                return self._partly(result, progress)
            case "save_unknown":
                return self._look_first(f"{self.name} may be there", _FOLDER_GONE)
            case "saved_not_found":
                gone = StoryText("The new folder is gone or empty.", "Was it moved meanwhile?")
                return replace(
                    self._look_first(f"{self.name} is not where it was saved", gone),
                    folder=None,
                    buttons=_buttons("go_back"),
                    first_button="go_back",
                )

    def _ready(self, result: TaskExecutionResult, progress: RunProgress) -> RunStory:
        return RunStory(
            title=f"{self.name} is ready",
            sentence=f"{_made(result)}, all checked",
            notes=(*self._on_your_word(), *_reported(progress)),
            steps=(*_after_printing("Open and print at 100% size"), *self._where_to_keep()),
            buttons=_buttons("open_pdfs"),
            first_button="open_pdfs",
            folder=self.folder,
            fingerprint=_fingerprint(result),
        )

    def _partly(self, result: TaskExecutionResult, progress: RunProgress) -> RunStory:
        """PDFs are missing, or the update is saved and only its new sheets were not made."""

        no_sheets = result.status == "partially_succeeded"
        missing = [
            path.name
            for path in result.output_paths
            if path not in {document.path for document in result.documents}
        ]
        sheets = self.sheets
        if no_sheets and sheets is not None and not missing:
            return self._without_sheets(result, sheets, progress)
        words = f"{missing[0]} is" if len(missing) == 1 else f"{len(missing) or 'Some'} PDFs are"
        story = self._look_first(
            f"{self.name} is not complete",
            StoryText(f"{words} missing.", "The folder may have changed during the save."),
        )
        if not no_sheets or sheets is None:
            return replace(story, notes=_reported(progress))
        return replace(
            story,
            outcomes=(
                StoryText(self.name, "not complete", state="failed"),
                _sheets_not_made(sheets),
            ),
            notes=_reported(progress),
            hint=ERROR_HINT,
            error=_sheets_error(result),
        )

    def _without_sheets(
        self, result: TaskExecutionResult, sheets: SheetQuorum, progress: RunProgress
    ) -> RunStory:
        new = "sheet was" if sheets.total == 1 else "sheets were"
        return SheetsLeftStory(
            title=f"{self.name} is saved, but its new {new} not made",
            sentence="Your old sheets open it.",
            outcomes=(
                StoryText(self.name, _made(result), state="done"),
                _sheets_not_made(sheets),
            ),
            notes=(*self._on_your_word(), *_reported(progress)),
            # There is more to read here than in the other endings, so each step is one line.
            steps=tuple(
                replace(step, detail="") for step in _after_printing("Open and print the update")
            ),
            buttons=_buttons("only_sheets"),
            first_button="only_sheets",
            hint=f"Don't add the files again. It has them.\n{ERROR_HINT}",
            error=_sheets_error(result),
            folder=self.folder,
            fingerprint=_fingerprint(result),
            sheets=sheets,
        )

    def _look_first(self, title: str, reason: StoryText | None) -> RunStory:
        """Something of it is there or may be, so another run is not what helps."""

        return RunStory(
            title=title,
            sentence=f"{format_count(self.plan.pdfs, 'PDF')} to save",
            reason=reason,
            outcomes=(
                StoryText("Look for it first", f"Another run would make a second {self._update}."),
            ),
            buttons=_buttons("open_folder", "go_back"),
            first_button="open_folder",
            folder=self.folder,
        )

    def _on_your_word(self) -> tuple[StoryText, ...]:
        if not self.said_last:
            return ()
        before = self.number - 1
        last = f"{before:02} was the last update" if before else "there was no update yet"
        return (
            StoryText(
                f"Made on your word that {last}",
                f"If an {self._update} turns up, you can't restore both together.",
            ),
        )

    def _where_to_keep(self) -> tuple[StoryStep, ...]:
        apart = ()
        if self.sheets is not None:
            apart = (StoryStep("Keep the sheets in different places", "Your old ones work too"),)
        before = self.number - 1
        if before == 0:
            return (*apart, StoryStep("Keep it with the original", "You need both to restore"))
        numbers = _numbers(before)
        if not self.cumulative:
            keep = StoryStep(
                f"Keep it with the original{', ' if before > 1 else ' and '}{numbers}",
                "You need all of them to restore",
            )
        elif self.said_last:
            keep = StoryStep(
                f"Keep it with {numbers}", f"Until you are sure {before:02} was the last"
            )
        else:
            hold = "only holds an older version" if before == 1 else "only hold older versions"
            keep = StoryStep("Keep it with the original", f"{numbers} {hold}")
        return (*apart, keep)

    def _reason(self, failure: RunFailure) -> StoryText:
        if failure.reason in _FILE_REASONS:
            what, detail = _FILE_REASONS[failure.reason]
            name = shown_text(failure.path.name) if failure.path is not None else "One of the files"
            return StoryText(f"{name} {what}", detail)
        if failure.reason in _PLACE_REASONS:
            return _PLACE_REASONS[failure.reason]
        if failure.message is not None:
            return StoryText(failure.message)
        if failure.reason == "document_unreadable":
            name = _PDF_NAMES.get(failure.document or "backup", "new PDF")
            helps = "Larger codes may help." if failure.document == "backup" else "Try once more."
            return StoryText(f"The {name} can't be read back.", helps)
        if failure.info.code in _WRONG_FILES:
            words, detail = problem_words(failure.info.code)
            return StoryText(f"{words}.", detail)
        if failure.info.code == issue_codes.EXTENSION_PUBLISH_TARGET_INVALID:
            return StoryText("Nothing can be saved in this folder.", "It may be there already.")
        return StoryText("Something unexpected went wrong.", "The error itself may say more.")


def _way_on(failure: RunFailure) -> tuple[StoryAct, StoryAct]:
    """What to offer, with the act that helps most first."""

    code = failure.info.code
    if failure.reason in _PLACE_REASONS or code == issue_codes.EXTENSION_PUBLISH_TARGET_INVALID:
        return "choose_folder", "try_again"
    if failure.reason == "document_unreadable" and failure.document == "backup":
        return "larger_codes", "try_again"
    if failure.reason in _FILE_REASONS or failure.reason == "not_ready" or code in _WRONG_FILES:
        return "go_back", "try_again"
    return "try_again", "go_back"


def _made(result: TaskExecutionResult) -> str:
    """How many PDFs and pages. Without the pages when one of the PDFs can't be read."""

    made = result.documents
    pages = sum(document.pages or 0 for document in made)
    known = all(document.pages is not None for document in made)
    pdfs = format_count(len(made), "PDF")
    return f"{pdfs}, {format_count(pages, 'page')}" if known else pdfs


def _after_printing(first: str) -> tuple[StoryStep, ...]:
    return (
        StoryStep(first, "With 'fit to page' codes may not scan", act="open_pdfs"),
        StoryStep("Test a printed page", "Scan it, then pick the scan", act="test_pdfs"),
        StoryStep(
            "Copy the fingerprint", "Keep it to check what is newest later", act="copy_fingerprint"
        ),
    )


def _numbers(last: int) -> str:
    """The updates up to ``last``: "01", "01 and 02" or "01 to 05"."""

    if last == 1:
        return "01"
    return f"01 {'and' if last == 2 else 'to'} {last:02}"


def _sheets_not_made(sheets: SheetQuorum) -> StoryText:
    return StoryText(format_count(sheets.total, "new sheet"), "not made", state="failed")


def _sheets_error(result: TaskExecutionResult) -> str:
    return next(
        (str(detail.value) for detail in result.details if detail.key == "recovery_sheets"), ""
    )


def _fingerprint(result: TaskExecutionResult) -> tuple[str, ...]:
    text = next((str(detail.value) for detail in result.details if detail.key == "doc_hash"), "")
    return tuple(text[start : start + 4] for start in range(0, len(text), 4))


def _reported(progress: RunProgress) -> tuple[StoryText, ...]:
    """The warnings of the run."""

    return tuple(
        StoryText(issue.message) for issue in progress.warnings if issue.severity == "warning"
    )


def _buttons(*acts: StoryAct) -> tuple[StoryButton, ...]:
    return story_buttons(_OWN_LABELS, *acts)


def _steps(progress: RunProgress, now: StepState) -> tuple[StoryStep, ...]:
    """The stages of the run, with ``now`` for the one it is in."""

    return tuple(
        StoryStep(stage.name, state=now if stage.state == "running" else stage.state)
        for stage in progress.stages
    )


__all__ = ["AddFilesStories", "SheetsLeftStory"]
