"""What Replace sheets says before, during and after its run."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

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
from ethernity.tasks.file_summary import format_count
from ethernity.tasks.models import TaskExecutionResult
from ethernity.tasks.replace_recovery_docs import (
    OLD_SHEETS_WORK,
    SHEETS_DO_NOT_MIX,
    WORKS_WITH_THE_REST,
    NewSheets,
    ReplaceRecoveryDocsTaskState,
    SheetSet,
)
from ethernity.tasks.run_ending import FailureReason, RunFailure, SuccessKind
from ethernity.tasks.run_progress import RunProgress
from ethernity.tasks.shown_text import shown_text

_OWN_LABELS: dict[StoryAct, str] = {"go_back": "Back to the backup"}

_PLACE_REASONS: dict[FailureReason, StoryText] = {
    "disk_full": StoryText("The disk is full.", "Make room, or save the sheets somewhere else."),
    "place_refused": StoryText("This folder is read-only.", "Save the sheets somewhere else."),
    "place_gone": StoryText("This folder can't be reached.", "The drive may have been unplugged."),
}
# About a page or an old sheet, after its name.
_FILE_REASONS: dict[FailureReason, StoryText] = {
    "file_refused": StoryText("can't be opened.", "Allow Ethernity to read it, or load a copy."),
    "file_missing": StoryText("is gone.", "Load it again from where it is now."),
    "file_unreadable": StoryText("can't be read any more.", "Is its drive still plugged in?"),
}
_OTHER_REASONS: dict[FailureReason, StoryText] = {
    "not_ready": StoryText(
        "Something you chose no longer works.", "It was found just before the sheets were made."
    ),
    "document_unreadable": StoryText(
        "A new sheet can't be read back.", "Try another design or a larger paper size."
    ),
    "other": StoryText("Something unexpected went wrong.", "Your old sheets still work."),
}

_NOTHING_SAVED = StoryText("Nothing was saved", "Your old sheets still work.")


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

    @classmethod
    def of(
        cls,
        approved: ReplaceRecoveryDocsTaskState,
        sheets: NewSheets,
        *,
        pages: int | None,
        backup_id: str,
    ) -> ReplaceStories:
        """Take what was approved: the copy that ``replace_to_run`` made."""

        if approved.output_dir is None:
            raise ValueError("Choose a folder first.")
        texts = (approved.recovery_text_file, approved.payloads_file)
        return cls(
            sheets=sheets,
            pages=pages,
            backup_id=backup_id,
            marked=(
                *approved.source_paths,
                *approved.recovery_documents,
                *approved.recovery_payload_files,
                *approved.signing_key_recovery_documents,
                *approved.signing_key_recovery_payload_files,
                *(path for path in texts if path is not None),
            ),
            folder=approved.output_dir,
        )

    @property
    def reports_pdfs(self) -> bool:
        return True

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
            buttons=(
                StoryButton("create", f"Create {pages or pdfs}"),
                StoryButton("go_back", "Go back"),
            ),
            first_button="create",
            folder=self.folder,
        )

    def _question(self) -> str:
        name = "signing-key sheet" if self.sheets.recovery is None else "sheet"
        if not self._only_again:
            kind = name if name != "sheet" else "new sheet"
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

        stopping = progress.stopping
        story = RunStory(
            title="Stopping" if stopping else "Making your sheets",
            sentence=(
                "The step that is running has to end first"
                if stopping
                else "Saved once every sheet is checked"
            ),
            steps=_stages(progress, "waiting" if stopping else "running"),
            folder=self.folder,
        )
        if stopping:
            return replace(story, hint="Nothing will be saved.")
        if progress.can_stop:
            return replace(story, hint="esc stops and saves nothing")
        return replace(story, hint="Saving. This can't be stopped now.")

    def stopped(self, progress: RunProgress) -> RunStory:
        return RunStory(
            title="Stopped",
            sentence="before anything was saved",
            outcomes=(_NOTHING_SAVED,),
            steps=_stages(progress, "waiting"),
            buttons=_buttons("go_back", "start_again"),
            first_button="go_back",
        )

    def failed(self, failure: RunFailure, progress: RunProgress) -> RunStory:
        steps = _stages(progress, "failed")
        if failure.saved != "nothing":
            there = failure.saved == "there"
            story = self._perhaps_there(
                "Your new sheets are there, but the save was not confirmed"
                if there
                else "Your new sheets may be there",
                None if there else _reason(failure),
            )
            return replace(story, steps=steps, hint=ERROR_HINT)
        first, second = _way_on(failure.reason)
        return RunStory(
            title="Your new sheets were not made",
            sentence=(
                f"It failed at '{failure.stage}'" if failure.stage else "It failed before it began"
            ),
            reason=_reason(failure),
            outcomes=(_NOTHING_SAVED,),
            steps=steps,
            buttons=_buttons(first, second),
            first_button=first,
            hint=ERROR_HINT,
        )

    def done(
        self, kind: SuccessKind, result: TaskExecutionResult, progress: RunProgress
    ) -> RunStory:
        match kind:
            case "partly_done":
                there = len(result.documents)
                return self._perhaps_there(
                    "Not all of your new sheets are there",
                    StoryText(
                        f"Only {there} of {self._pdfs} PDFs can be found.",
                        "The folder may have changed during the save.",
                    ),
                )
            case "save_unknown":
                return self._perhaps_there(
                    "Your new sheets may be there", _PLACE_REASONS["place_gone"]
                )
            case "saved_not_found":
                gone = StoryText("The new folder is gone.", "Was it moved during the save?")
                return replace(
                    self._perhaps_there("Your new sheets are not where they were saved", gone),
                    folder=None,
                    buttons=_buttons("go_back"),
                    first_button="go_back",
                )
            case "done" | "done_with_notes" | "done_uncounted":
                return self._ready(result, progress)

    def _ready(self, result: TaskExecutionResult, progress: RunProgress) -> RunStory:
        counted = [document.pages for document in result.documents if document.pages is not None]
        known = len(counted) == len(result.documents)
        pages = f", {format_count(sum(counted), 'page')}" if known else ""
        return RunStory(
            title="Your sheet is ready"
            if self._only_again and self._pdfs == 1
            else "Your new sheets are ready",
            sentence=f"{format_count(len(result.documents), 'PDF')}{pages}, all checked",
            notes=tuple(
                StoryText(warning.message)
                for warning in progress.warnings
                if warning.severity == "warning"
            ),
            steps=(
                StoryStep(
                    "Open and print at 100% size",
                    "With 'fit to page' codes may not scan",
                    act="open_pdfs",
                ),
                *self._what_to_do_next(),
            ),
            buttons=_buttons("open_pdfs"),
            first_button="open_pdfs",
            folder=self.folder,
        )

    def _what_to_do_next(self) -> tuple[StoryStep, ...]:
        recovery = self.sheets.recovery
        if self._only_again:
            return (
                StoryStep("Scan it once", "See that every code can be read"),
                StoryStep("Keep it in its old place", "It belongs to the sheets you have left"),
            )
        apart = StoryStep("Keep the sheets in different places", "They don't mix with the old ones")
        if recovery is None or recovery.again:
            return (apart,)
        needed = recovery.quorum.required
        return (
            StoryStep(
                "Test them before the old ones go", f"Restore with scans of {needed} of them"
            ),
            apart,
        )

    def _perhaps_there(self, title: str, reason: StoryText | None) -> RunStory:
        """Something of it is there or may be, so another run is not what helps."""

        return RunStory(
            title=title,
            sentence=f"{format_count(self._pdfs, 'PDF')} to save",
            reason=reason,
            outcomes=(StoryText("Look in the folder first", "Another run needs a new folder."),),
            buttons=_buttons("open_folder", "go_back"),
            first_button="open_folder",
            folder=self.folder,
        )


def _reason(failure: RunFailure) -> StoryText:
    if (about := _FILE_REASONS.get(failure.reason)) is not None:
        name = shown_text(failure.path.name) if failure.path is not None else "One of the pages"
        return replace(about, text=f"{name} {about.text}")
    if (place := _PLACE_REASONS.get(failure.reason)) is not None:
        return place
    usual = _OTHER_REASONS[failure.reason]
    return replace(usual, text=failure.message) if failure.message is not None else usual


def _way_on(reason: FailureReason) -> tuple[StoryAct, StoryAct]:
    """What to offer, with the act that helps most first."""

    if reason in _PLACE_REASONS:
        return "choose_folder", "try_again"
    if reason in _FILE_REASONS or reason in ("not_ready", "document_unreadable"):
        return "go_back", "try_again"
    return "try_again", "go_back"


def _buttons(*acts: StoryAct) -> tuple[StoryButton, ...]:
    return story_buttons(_OWN_LABELS, *acts)


def _stages(progress: RunProgress, now: StepState) -> tuple[StoryStep, ...]:
    """The stages of the run, with ``now`` for the one it is in."""

    return tuple(
        StoryStep(stage.name, state=now if stage.state == "running" else stage.state)
        for stage in progress.stages
    )


__all__ = ["ReplaceStories"]
