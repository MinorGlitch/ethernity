"""What Add files says before, during and after its run."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path

from ethernity.app.desk.execution import endings
from ethernity.app.desk.execution.endings import RunStory, StoryButton, StoryStep, StoryText
from ethernity.app.desk.execution.outcome import FailureReason, RunFailure, SuccessKind
from ethernity.app.desk.execution.progress import RunProgress
from ethernity.app.desk.file_rows import format_size
from ethernity.app.desk.fingerprint_words import in_groups
from ethernity.app.desk.opening.open_backup import NewestAnswer, OpenBackupSnapshot
from ethernity.app.desk.panels.add_facts import (
    UpdateCount,
    problem_words,
    update_documents,
    update_name,
)
from ethernity.app.desk.printing.page_plan import PagePlan
from ethernity.app.desk.shown_text import shown_text
from ethernity.formats.extension_mode import UpdateMode
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.add_files.service import AddFilesExecutionResult
from ethernity.jobs.shared import issue_codes
from ethernity.jobs.shared.backup_facts import SheetQuorum
from ethernity.jobs.shared.documents import DocumentKind
from ethernity.jobs.shared.file_scan import InputMeasure
from ethernity.jobs.shared.file_summary import format_count

_PDF_NAMES: dict[DocumentKind, str] = {
    "backup": "pages of the update",
    "guide": "recovery guide",
    "sheet": "new shard",
}

_AFTER_PRINTING = (
    StoryStep("Test a printed page", "Scan it, then pick the scan", act="test_pdfs"),
    endings.COPY_FINGERPRINT,
)
_SHEETS_STAGE = "Make new shards"
_NOTHING_SAVED = StoryText("Nothing was saved", "Your files and the backup are still open.")

# After the name of the file.
_FILE_REASONS: dict[FailureReason, tuple[str, str]] = {
    "file_refused": ("can't be opened.", "Allow Ethernity to read it, or leave it out."),
    "file_missing": ("is no longer there.", "Leave it out, or load it from where it is now."),
    "file_unreadable": ("can't be read.", "Is its drive still plugged in?"),
}
_PLACE_REASONS = endings.save_problems("update")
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

    reports_pdfs = True

    @classmethod
    def of(
        cls,
        approved: AddFilesRequest,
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
            buttons=endings.confirm_buttons(f"Create {pdfs}"),
            folder=self.folder,
        )

    def running(self, progress: RunProgress) -> RunStory:
        """The run itself, also while it is saving or stopping."""

        done = str(len(progress.finished))
        pdfs = progress.pdfs
        outcomes = (StoryText(done, f"of {format_count(pdfs, 'PDF')}"),) if pdfs else ()
        if progress.stopping:
            return endings.stopping(progress, outcomes=outcomes, folder=self.folder)
        if progress.stage == _SHEETS_STAGE:
            sentence = f"{self.name} is saved. Its new shards come next."
            hint = "This can't be stopped now."
        else:
            sentence = "Saved once everything is checked"
            hint = endings.saving_hint(progress)
        return RunStory(
            title=f"Making {self._update}",
            sentence=sentence,
            outcomes=outcomes,
            steps=endings.stages(progress, "running"),
            hint=hint,
            folder=self.folder,
        )

    def stopped(self, progress: RunProgress) -> RunStory:
        return endings.stopped(progress, _NOTHING_SAVED, endings.BACK_TO_FILES)

    def failed(self, failure: RunFailure, progress: RunProgress) -> RunStory:
        if failure.saved != "nothing":
            return failure.after_save(
                progress,
                self._look_first(f"{self.name} may be there", self._reason(failure)),
                there=f"{self.name} is there, but the save was not confirmed",
            )
        return RunStory(
            title=f"{self.name} was not made",
            sentence=endings.failed_at(failure.stage),
            outcomes=(_NOTHING_SAVED,),
            reason=self._reason(failure),
            steps=endings.stages(progress, "failed"),
            buttons=failure.retry_buttons(endings.BACK_TO_FILES, change=_change(failure)),
            hint=endings.ERROR_HINT,
        )

    def done(
        self, kind: SuccessKind, result: AddFilesExecutionResult, progress: RunProgress
    ) -> RunStory:
        match kind:
            case "done" | "done_with_notes" | "done_uncounted":
                return RunStory(
                    title=f"{self.name} is ready",
                    sentence=f"{endings.pdf_summary(result.documents)}, all checked",
                    notes=(*self._on_your_word(), *endings.reported_warnings(progress)),
                    steps=(endings.PRINT_PDFS, *_AFTER_PRINTING, *self._where_to_keep()),
                    buttons=(endings.OPEN_PDFS,),
                    folder=self.folder,
                    fingerprint=in_groups(result.doc_hash),
                )
            case "partly_done":
                return self._partly(result, progress)
            case "save_unknown":
                return self._look_first(f"{self.name} may be there", endings.FOLDER_GONE)
            case "saved_not_found":
                gone = StoryText("The new folder is gone or empty.", "Was it moved meanwhile?")
                return self._look_first(f"{self.name} is not where it was saved", gone).missing()

    def _partly(self, result: AddFilesExecutionResult, progress: RunProgress) -> RunStory:
        """PDFs are missing, or the update is saved and only its new sheets were not made."""

        saved = {document.path for document in result.documents}
        missing = [path.name for path in result.output_paths if path not in saved]
        sheets = self.sheets if result.partial else None
        if sheets is not None and not missing:
            return self._without_sheets(result, sheets, progress)
        words = f"{missing[0]} is" if len(missing) == 1 else f"{len(missing) or 'Some'} PDFs are"
        story = self._look_first(
            f"{self.name} is not complete",
            StoryText(f"{words} missing.", "The folder may have changed during the save."),
        )
        if sheets is None:
            return replace(story, notes=endings.reported_warnings(progress))
        return replace(
            story,
            outcomes=(
                StoryText(self.name, "not complete", state="failed"),
                _sheets_not_made(sheets),
            ),
            notes=endings.reported_warnings(progress),
            hint=endings.ERROR_HINT,
            error=f"Not created: {result.recovery_sheets.error}",
        )

    def _without_sheets(
        self, result: AddFilesExecutionResult, sheets: SheetQuorum, progress: RunProgress
    ) -> RunStory:
        new = "shard was" if sheets.total == 1 else "shards were"
        return SheetsLeftStory(
            title=f"{self.name} is saved, but its new {new} not made",
            sentence="Your old shards open it.",
            outcomes=(
                StoryText(self.name, endings.pdf_summary(result.documents), state="done"),
                _sheets_not_made(sheets),
            ),
            notes=(*self._on_your_word(), *endings.reported_warnings(progress)),
            # There is more to read here than in the other endings, so each step is one line.
            steps=(
                StoryStep("Open and print the update", act="open_pdfs"),
                *(replace(step, detail="") for step in _AFTER_PRINTING),
            ),
            buttons=(StoryButton("only_sheets", "Make only the shards"),),
            hint=f"Don't add the files again. It has them.\n{endings.ERROR_HINT}",
            error=f"Not created: {result.recovery_sheets.error}",
            folder=self.folder,
            fingerprint=in_groups(result.doc_hash),
            sheets=sheets,
        )

    def _look_first(self, title: str, reason: StoryText) -> RunStory:
        """Something of it is there or may be, so another run is not what helps."""

        return RunStory(
            title=title,
            sentence=f"{format_count(self.plan.pdfs, 'PDF')} to save",
            reason=reason,
            outcomes=(
                StoryText("Look for it first", f"Another run would make a second {self._update}."),
            ),
            buttons=(endings.OPEN_FOLDER, endings.BACK_TO_FILES),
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
            apart = (StoryStep("Keep the shards in different places", "Your old ones work too"),)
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
        if failure.code in _WRONG_FILES:
            words, detail = problem_words(failure.code)
            return StoryText(f"{words}.", detail)
        if failure.code == issue_codes.EXTENSION_PUBLISH_TARGET_INVALID:
            return StoryText("Nothing can be saved in this folder.", "It may be there already.")
        return StoryText("Something unexpected went wrong.", "The error itself may say more.")


def _change(failure: RunFailure) -> StoryButton | None:
    if failure.code == issue_codes.EXTENSION_PUBLISH_TARGET_INVALID:
        return endings.CHOOSE_FOLDER
    if failure.reason == "document_unreadable" and failure.document == "backup":
        return endings.LARGER_CODES
    if failure.code in _WRONG_FILES:
        return endings.BACK_TO_FILES
    return None


def _numbers(last: int) -> str:
    """The updates up to ``last``: "01", "01 and 02" or "01 to 05"."""

    if last == 1:
        return "01"
    return f"01 {'and' if last == 2 else 'to'} {last:02}"


def _sheets_not_made(sheets: SheetQuorum) -> StoryText:
    return StoryText(format_count(sheets.total, "new shard"), "not made", state="failed")


__all__ = ["AddFilesStories", "SheetsLeftStory"]
