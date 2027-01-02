"""What New backup says before, during and after its run."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ethernity.app.desk.execution import endings
from ethernity.app.desk.execution.endings import RunStory, StoryButton, StoryStep, StoryText
from ethernity.app.desk.execution.outcome import FailureReason, RunFailure, SuccessKind
from ethernity.app.desk.execution.progress import RunProgress
from ethernity.app.desk.file_rows import format_size
from ethernity.app.desk.file_scan import InputMeasure
from ethernity.app.desk.fingerprint_words import in_groups
from ethernity.app.desk.printing.page_plan import BackupCount, PagePlan, documents_to_make
from ethernity.app.desk.shown_text import shown_text
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.shared import issue_codes
from ethernity.jobs.shared.backup_facts import BackupResult, SheetQuorum
from ethernity.jobs.shared.documents import DocumentKind
from ethernity.jobs.shared.file_summary import format_count

_DOCUMENT_NAMES: dict[DocumentKind, str] = {
    "backup": "Backup PDF",
    "guide": "Recovery guide",
    "inventory": "Inventory",
    "sheet": "Shard",
    "signing_sheet": "Signing-key shard",
    "kit": "Recovery kit",
}


# Each failure says what happened, what helps, and offers the way that helps most first.
_FILE_REASONS: dict[FailureReason, tuple[str, str]] = {
    "file_refused": ("can't be opened.", "You may not have the right to read it."),
    "file_missing": ("is no longer there.", "It was moved or deleted after you chose it."),
    "file_unreadable": ("can't be read.", "The drive may have been unplugged."),
}
_PLACE_REASONS: dict[FailureReason, StoryText] = {
    "disk_full": StoryText("The disk is full.", "Make room, or save somewhere else."),
    "place_refused": StoryText(
        "This folder can't be written to.", "You may not have the right to save there."
    ),
    "place_gone": endings.FOLDER_GONE,
}

_WARNING_TITLES = {
    issue_codes.BACKUP_QR_CHUNK_SIZE_REDUCED: "QR codes hold less than you asked for",
}

_STOPPED_IN = {
    "Read files": "while reading your files",
    "Encrypt backup": "while encrypting",
    "Create and check PDFs": "before the first PDF was done",
}


@dataclass(frozen=True, slots=True, kw_only=True)
class BackupStories:
    """The words for one backup. Holds whether the user typed a passphrase, never which one."""

    plan: PagePlan
    measure: InputMeasure | None
    recovery: SheetQuorum | None
    own_passphrase: bool
    marked: tuple[Path, ...]
    folder: Path
    back: StoryButton = endings.BACK_TO_FILES

    reports_pdfs = True

    @classmethod
    def of(cls, state: BackupRequest, count: BackupCount) -> BackupStories:
        """Take what was approved. ``count`` may still be without pages."""

        destination = state.destination()
        return cls(
            plan=count.plan or documents_to_make(state),
            measure=count.measure,
            recovery=state.facts().recovery,
            own_passphrase=state.passphrase is not None,
            marked=tuple(state.marked),
            folder=destination.parent / destination.folder_name,
        )

    def confirm(self) -> RunStory:
        """The last look before the run."""

        pdfs = format_count(self.plan.pdfs, "PDF")
        pages = ""
        if self.plan.pages is not None:
            about = "" if self.plan.exact else "about "
            pages = f"{about}{format_count(self.plan.pages, 'page')}"
        return RunStory(
            title="Create this backup?",
            sentence=self._what_goes_in(),
            outcomes=(StoryText(pdfs, pages),),
            notes=(
                StoryText(lost_sheets_warning(self.recovery, own_passphrase=self.own_passphrase)),
            ),
            buttons=endings.confirm_buttons(f"Create {pdfs}"),
            folder=self.folder,
        )

    def running(self, progress: RunProgress) -> RunStory:
        """The run itself, also while it is saving or stopping."""

        if progress.stopping:
            return endings.stopping(progress, outcomes=_pdfs_done(progress))
        return RunStory(
            title="Making your backup",
            sentence="Saved once everything is checked",
            outcomes=_pdfs_done(progress),
            steps=endings.stages(progress, "running", detail=self._stage_detail(progress)),
            hint=endings.saving_hint(progress),
            folder=self._place(progress.folder),
        )

    def stopped(self, progress: RunProgress) -> RunStory:
        return endings.stopped(
            progress,
            _nothing_saved("Everything you chose is still there."),
            self.back,
            sentence=_how_far(progress),
        )

    def failed(self, failure: RunFailure, progress: RunProgress) -> RunStory:
        if failure.saved != "nothing":
            return failure.after_save(
                progress,
                self._maybe_saved(
                    _where(failure, progress), self._reason(failure), self._place(progress.folder)
                ),
                there="Your PDFs are there, but the save was not confirmed",
            )

        saving = failure.stage == "Save"
        larger = failure.reason == "document_unreadable" and failure.document == "backup"
        return RunStory(
            title="Your backup was not made",
            sentence=_where(failure, progress),
            reason=self._reason(failure),
            outcomes=(
                _nothing_saved(
                    "The PDFs are put in place in one move: all or none."
                    if saving
                    else "Everything you chose is still there."
                ),
            ),
            steps=endings.stages(progress, "failed"),
            buttons=failure.retry_buttons(
                self.back, change=endings.LARGER_CODES if larger else None
            ),
            hint=endings.ERROR_HINT,
        )

    def done(self, kind: SuccessKind, result: BackupResult, progress: RunProgress) -> RunStory:
        match kind:
            case "done" | "done_with_notes" | "done_uncounted":
                return self.ready(result, progress, endings.pdf_summary(result.documents))
            case "partly_done":
                return self._incomplete(result, progress)
            case "save_unknown":
                return self._maybe_saved(
                    _were_made(result),
                    endings.FOLDER_GONE,
                    self._place(result.qr_path.parent),
                    notes=_notes(progress),
                )
            case "saved_not_found":
                return self._not_found(result, progress)

    def ready(self, result: BackupResult, progress: RunProgress, summary: str) -> RunStory:
        return RunStory(
            title="Your backup is ready",
            sentence=f"{summary}, all checked",
            notes=_notes(progress),
            steps=self._next_steps(),
            buttons=(endings.OPEN_PDFS,),
            folder=self._place(result.qr_path.parent),
            fingerprint=in_groups(result.doc_hash.hex()) if result.doc_hash else (),
        )

    def _what_goes_in(self) -> str:
        if self.measure is None:
            return "Encrypted"
        files = format_count(self.measure.files, "file")
        return f"{files}, {format_size(self.measure.bytes)}, encrypted"

    def _stage_detail(self, progress: RunProgress) -> str:
        if progress.stage == "Test the key":
            return self._key_question()
        if progress.document is None:
            return ""
        name = _DOCUMENT_NAMES[progress.document]
        if progress.document_number is not None:
            name = f"{name} {progress.document_number}"
        if progress.pages is None or progress.page < progress.pages:
            return f"{name}, preparing"
        return f"{name}, checking {format_count(progress.pages, 'page')}"

    def _key_question(self) -> str:
        """The run opens the backup with as many of the first sheets as are needed."""

        if self.recovery is None:
            return "Does the passphrase open the backup?"
        needed = self.recovery.required
        if needed == 1:
            return "Does shard 1 open the backup?"
        sheets = "shards 1 and 2" if needed == 2 else f"shards 1 to {needed}"
        return f"Do {sheets} open the backup?"

    def _maybe_saved(
        self, sentence: str, reason: StoryText, folder: Path, *, notes: tuple[StoryText, ...] = ()
    ) -> RunStory:
        return RunStory(
            title="Your PDFs may be there",
            sentence=sentence,
            reason=reason,
            outcomes=(_not_again("Look in the folder first"),),
            buttons=(endings.OPEN_FOLDER, self.back),
            folder=folder,
            notes=notes,
        )

    def _incomplete(self, result: BackupResult, progress: RunProgress) -> RunStory:
        """The folder is there, but not every PDF is in it.

        New backup never says itself that it only did a part, so at least one is missing.
        """

        found = {document.path for document in result.documents}
        missing = [path.name for path in result.output_paths if path not in found]
        return RunStory(
            title="Your backup is not complete",
            sentence=f"{len(found)} of {format_count(len(result.output_paths), 'PDF')} are there",
            reason=StoryText(
                f"{missing[0]} is missing."
                if len(missing) == 1
                else f"{format_count(len(missing), 'PDF')} are missing.",
                "The folder may have been moved or changed during the save.",
            ),
            outcomes=(_not_again("Look for them first"),),
            notes=_notes(progress),
            buttons=(endings.OPEN_FOLDER, self.back),
            folder=self._place(result.qr_path.parent),
        )

    def _not_found(self, result: BackupResult, progress: RunProgress) -> RunStory:
        """The PDFs were saved, but nothing is where they were put. So there is nothing to open."""

        return RunStory(
            title="Your PDFs are not where they were saved",
            sentence=_were_made(result),
            reason=StoryText(
                "The new folder is gone or empty.", "It may have been moved during the save."
            ),
            outcomes=(_not_again("Look for them first"),),
            notes=_notes(progress),
            buttons=(self.back,),
        )

    def _place(self, folder: Path | None) -> Path:
        """The whole path. A run can name its folder as seen from where the app was started."""

        return (folder or self.folder).absolute()

    def _reason(self, failure: RunFailure) -> StoryText:
        if failure.reason in _FILE_REASONS:
            what, detail = _FILE_REASONS[failure.reason]
            return StoryText(f"{self._file_name(failure.path)} {what}", detail)
        if failure.reason in _PLACE_REASONS:
            return _PLACE_REASONS[failure.reason]
        if failure.reason == "not_ready":
            return StoryText(failure.message or "Something you chose no longer works.")
        if failure.reason == "document_unreadable" and failure.document is not None:
            name = _DOCUMENT_NAMES[failure.document]
            return StoryText(
                f"The {name[0].lower()}{name[1:]} can't be read back.",
                "Larger codes may help."
                if failure.document == "backup"
                else "Every PDF is read back before saving.",
            )
        if failure.stage == "Test the key":
            # The test may have been cut short, so this says nothing about the pages themselves.
            return StoryText(
                "The test with the new pages failed.",
                "They must open the backup before it is saved.",
            )
        return StoryText("Something unexpected went wrong.")

    def _file_name(self, path: Path | None) -> str:
        """The file as it stands in the list, from the marked file or folder on.

        The core follows links, so the path can be another one than what was marked. Then the name
        alone has to do.
        """

        if path is None:
            return "One of your files"
        shown = next(
            (path.relative_to(top.parent) for top in self.marked if path.is_relative_to(top)),
            path.name,
        )
        return shown_text(str(shown))

    def _next_steps(self) -> tuple[StoryStep, ...]:
        keep = StoryStep(
            "Keep the shards in different places", "With people or in places you trust"
        )
        if self.recovery is None:
            keep = StoryStep("Hide the recovery guide well", "Who finds it can open the backup")
        return (
            endings.PRINT_PDFS,
            StoryStep(
                "Test a printed page", "Scan a page or a shard, pick the scan", act="test_pdfs"
            ),
            endings.COPY_FINGERPRINT,
            keep,
        )


def _notes(progress: RunProgress) -> tuple[StoryText, ...]:
    return tuple(
        StoryText(_WARNING_TITLES[warning.code], warning.message)
        if warning.code in _WARNING_TITLES
        else StoryText(warning.message)
        for warning in progress.warnings
        if warning.severity == "warning"
    )


def _nothing_saved(detail: str) -> StoryText:
    return StoryText("Nothing was saved", detail)


def _not_again(first: str) -> StoryText:
    """Why there is no other run to start, when the PDFs of this one may exist."""

    return StoryText(first, "Another run would make a second backup.")


def _were_made(result: BackupResult) -> str:
    made = len(result.output_paths)
    return f"{format_count(made, 'PDF')} {'was' if made == 1 else 'were'} made"


def _pdfs_done(progress: RunProgress) -> tuple[StoryText, ...]:
    if progress.pdfs is None:
        return ()
    return (StoryText(str(len(progress.finished)), f"of {_pdfs(progress)}"),)


def _pdfs(progress: RunProgress) -> str:
    return format_count(progress.pdfs or 0, "PDF")


def _how_far(progress: RunProgress) -> str:
    if progress.stage is None:
        return "before it began"
    if progress.finished and progress.pdfs is not None:
        return f"after {len(progress.finished)} of {_pdfs(progress)}"
    return _STOPPED_IN.get(progress.stage, "before anything was saved")


def _where(failure: RunFailure, progress: RunProgress) -> str:
    if failure.stage is not None and failure.document is not None and progress.pdfs is not None:
        return f"at PDF {len(progress.finished) + 1} of {progress.pdfs}"
    return endings.failed_at(failure.stage)


def lost_sheets_warning(recovery: SheetQuorum | None, *, own_passphrase: bool) -> str:
    """Say how much of the paper can be lost before the backup is lost with it."""

    if recovery is None:
        lost = "the recovery guide"
    elif recovery.total == 1:
        lost = "the shard"
    elif recovery.required == 1:
        lost = f"all {recovery.total} shards"
    else:
        lost = f"{recovery.total - recovery.required + 1} of the {recovery.total} shards"
    if own_passphrase:
        return f"Lose {lost} and only your own passphrase opens this backup."
    return f"Lose {lost} and nobody can open this backup again."


__all__ = ["BackupStories", "lost_sheets_warning"]
