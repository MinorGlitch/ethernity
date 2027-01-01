"""What Replace sheets says before, during and after its run."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

from ethernity.app.desk.execution import endings
from ethernity.app.desk.execution.endings import RunStory, StoryStep, StoryText
from ethernity.app.desk.execution.outcome import FailureReason, RunFailure, SuccessKind
from ethernity.app.desk.execution.progress import RunProgress
from ethernity.app.desk.panels.replace_facts import (
    OLD_SHEETS_WORK,
    SHEETS_DO_NOT_MIX,
    WORKS_WITH_THE_REST,
    NewSheets,
    SheetSet,
)
from ethernity.jobs.replace.request import ReplacementRecoveryRequest
from ethernity.jobs.replace.service import ReplacementResult
from ethernity.jobs.shared.file_summary import format_count

_PLACE_REASONS = endings.save_problems("shards")
_OTHER_REASONS: dict[FailureReason, StoryText] = {
    "not_ready": StoryText(
        "Something you chose no longer works.", "It was found just before the shards were made."
    ),
    "document_unreadable": StoryText(
        "A new shard can't be read back.", "Try another design or a larger paper size."
    ),
    "other": StoryText("Something unexpected went wrong.", "Your old shards still work."),
}

_NOTHING_SAVED = StoryText("Nothing was saved", "Your old shards still work.")


@dataclass(frozen=True, slots=True, kw_only=True)
class ReplaceStories:
    """The words for the new sheets of one backup.

    ``pages`` is how many all of them have, and None when that is not known.
    """

    sheets: NewSheets
    pages: int | None
    backup_id: str
    marked: tuple[Path, ...]
    folder: Path

    reports_pdfs = True

    @classmethod
    def of(
        cls,
        approved: ReplacementRecoveryRequest,
        sheets: NewSheets,
        *,
        pages: int | None,
        backup_id: str,
    ) -> ReplaceStories:
        """Take what was approved: the copy that ``replace_to_run`` made."""

        if approved.output_dir is None:
            raise ValueError("Choose a folder first.")
        texts = (approved.inputs.recovery_text_file, approved.inputs.payloads_file)
        return cls(
            sheets=sheets,
            pages=pages,
            backup_id=backup_id,
            marked=(
                *approved.inputs.source_paths,
                *approved.inputs.recovery_documents,
                *approved.inputs.recovery_payload_files,
                *approved.signing_key_recovery_documents,
                *approved.signing_key_recovery_payload_files,
                *(path for path in texts if path is not None),
            ),
            folder=approved.output_dir,
        )

    @property
    def _printed(self) -> tuple[SheetSet, ...]:
        kinds = (self.sheets.recovery, self.sheets.signing)
        return tuple(printed for printed in kinds if printed is not None)

    @property
    def _pdfs(self) -> int:
        return sum(len(printed.numbers) for printed in self._printed)

    @property
    def _only_again(self) -> bool:
        return all(printed.again for printed in self._printed)

    def confirm(self) -> RunStory:
        """The last look before the run."""

        pdfs = format_count(self._pdfs, "PDF")
        pages = "" if self.pages is None else format_count(self.pages, "page")
        return RunStory(
            title=self._question(),
            sentence=f"for backup {self.backup_id[:8]}",
            outcomes=(StoryText(pdfs, pages),),
            notes=self._about_the_old_sheets(),
            buttons=endings.confirm_buttons(f"Create {pages or pdfs}"),
            folder=self.folder,
        )

    def _question(self) -> str:
        name = "signing-key shard" if self.sheets.recovery is None else "shard"
        if not self._only_again:
            kind = name if name != "shard" else "new shard"
            return f"Create {format_count(self._pdfs, kind)}?"
        if self._pdfs == 1:
            return f"Print {name} {self._printed[0].numbers[0]} again?"
        return f"Print {format_count(self._pdfs, f'old {name}')} again?"

    def _about_the_old_sheets(self) -> tuple[StoryText, ...]:
        notes = []
        if any(printed.again for printed in self._printed):
            notes.append(StoryText(WORKS_WITH_THE_REST))
        if self.sheets.recovery is not None and not self.sheets.recovery.again:
            notes.append(StoryText(OLD_SHEETS_WORK, SHEETS_DO_NOT_MIX))
        return tuple(notes)

    def running(self, progress: RunProgress) -> RunStory:
        """The run itself, also while it is saving or stopping."""

        if progress.stopping:
            return endings.stopping(progress, folder=self.folder)
        return RunStory(
            title="Making your shards",
            sentence="Saved once every shard is checked",
            steps=endings.stages(progress, "running"),
            folder=self.folder,
            hint=endings.saving_hint(progress),
        )

    def stopped(self, progress: RunProgress) -> RunStory:
        return endings.stopped(progress, _NOTHING_SAVED, endings.BACK_TO_BACKUP)

    def failed(self, failure: RunFailure, progress: RunProgress) -> RunStory:
        if failure.saved != "nothing":
            return failure.after_save(
                progress,
                self._perhaps_there("Your new shards may be there", _reason(failure)),
                there="Your new shards are there, but the save was not confirmed",
            )
        return RunStory(
            title="Your new shards were not made",
            sentence=endings.failed_at(failure.stage),
            reason=_reason(failure),
            outcomes=(_NOTHING_SAVED,),
            steps=endings.stages(progress, "failed"),
            buttons=failure.retry_buttons(
                endings.BACK_TO_BACKUP,
                change=endings.BACK_TO_BACKUP if failure.reason == "document_unreadable" else None,
            ),
            hint=endings.ERROR_HINT,
        )

    def done(self, kind: SuccessKind, result: ReplacementResult, progress: RunProgress) -> RunStory:
        match kind:
            case "partly_done":
                there = len(result.documents)
                return self._perhaps_there(
                    "Not all of your new shards are there",
                    StoryText(
                        f"Only {there} of {self._pdfs} PDFs can be found.",
                        "The folder may have changed during the save.",
                    ),
                )
            case "save_unknown":
                return self._perhaps_there(
                    "Your new shards may be there", _PLACE_REASONS["place_gone"]
                )
            case "saved_not_found":
                gone = StoryText("The new folder is gone.", "Was it moved during the save?")
                return self._perhaps_there(
                    "Your new shards are not where they were saved", gone
                ).missing()
            case "done" | "done_with_notes" | "done_uncounted":
                return self._ready(result, progress)

    def _ready(self, result: ReplacementResult, progress: RunProgress) -> RunStory:
        return RunStory(
            title="Your shard is ready"
            if self._only_again and self._pdfs == 1
            else "Your new shards are ready",
            sentence=f"{endings.pdf_summary(result.documents)}, all checked",
            notes=endings.reported_warnings(progress),
            steps=(
                endings.PRINT_PDFS,
                *self._what_to_do_next(),
            ),
            buttons=(endings.OPEN_PDFS,),
            folder=self.folder,
        )

    def _what_to_do_next(self) -> tuple[StoryStep, ...]:
        recovery = self.sheets.recovery
        if self._only_again:
            return (
                StoryStep("Scan it once", "See that every code can be read"),
                StoryStep("Keep it in its old place", "It belongs to the shards you have left"),
            )
        apart = StoryStep("Keep the shards in different places", "They don't mix with the old ones")
        if recovery is None or recovery.again:
            return (apart,)
        needed = recovery.quorum.required
        return (
            StoryStep(
                "Test them before the old ones go", f"Restore with scans of {needed} of them"
            ),
            apart,
        )

    def _perhaps_there(self, title: str, reason: StoryText) -> RunStory:
        """Something of it is there or may be, so another run is not what helps."""

        return RunStory(
            title=title,
            sentence=f"{format_count(self._pdfs, 'PDF')} to save",
            reason=reason,
            outcomes=(StoryText("Look in the folder first", "Another run needs a new folder."),),
            buttons=(endings.OPEN_FOLDER, endings.BACK_TO_BACKUP),
            folder=self.folder,
        )


def _reason(failure: RunFailure) -> StoryText:
    if page := endings.page_problem(failure):
        return page
    if (place := _PLACE_REASONS.get(failure.reason)) is not None:
        return place
    usual = _OTHER_REASONS[failure.reason]
    return replace(usual, text=failure.message) if failure.message is not None else usual


__all__ = ["ReplaceStories"]
