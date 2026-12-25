"""What New backup says before, during and after its run."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ethernity.tasks.backup import BackupTaskState, lost_sheets_warning
from ethernity.tasks.backup_facts import SheetQuorum
from ethernity.tasks.endings import (
    RunStory,
    StepState,
    StoryAct,
    StoryButton,
    StoryStep,
    StoryText,
)
from ethernity.tasks.file_scan import InputMeasure, format_size
from ethernity.tasks.file_summary import format_count
from ethernity.tasks.models import DocumentKind, TaskExecutionResult
from ethernity.tasks.page_plan import BackupCount, PagePlan, documents_to_make
from ethernity.tasks.run_ending import FailureReason, RunFailure, SuccessKind
from ethernity.tasks.run_progress import RunProgress
from ethernity.tasks.shown_text import shown_text
from ethernity.workflows.shared import issue_codes

_DOCUMENT_NAMES: dict[DocumentKind, str] = {
    "backup": "Backup PDF",
    "guide": "Recovery guide",
    "inventory": "Inventory",
    "sheet": "Recovery sheet",
    "signing_sheet": "Signing-key sheet",
    "kit": "Recovery kit",
}

_LABELS: dict[StoryAct, str] = {
    "go_back": "Back to the files",
    "start_again": "Start again",
    "try_again": "Try again",
    "larger_codes": "Use larger codes",
    "choose_folder": "Choose another folder",
    "open_folder": "Open the folder",
    "open_pdfs": "Open the PDFs",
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
    "place_gone": StoryText("This folder can't be reached.", "The drive may have been unplugged."),
}

_WARNING_TITLES = {
    issue_codes.BACKUP_QR_CHUNK_SIZE_REDUCED: "QR codes hold less than you asked for",
}

_MAYBE_THERE = "Your PDFs may be there"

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

    @classmethod
    def of(cls, state: BackupTaskState, count: BackupCount) -> BackupStories:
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

    @property
    def reports_pdfs(self) -> bool:
        return True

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
            buttons=(StoryButton("create", f"Create {pdfs}"), StoryButton("go_back", "Go back")),
            first_button="create",
            folder=self.folder,
        )

    def running(self, progress: RunProgress) -> RunStory:
        """The run itself, also while it is saving or stopping."""

        if progress.stopping:
            return self._stopping(progress)
        return RunStory(
            title="Making your backup",
            sentence="Saved once everything is checked",
            outcomes=_pdfs_done(progress),
            steps=tuple(
                StoryStep(
                    stage.name,
                    self._stage_detail(progress) if stage.state == "running" else "",
                    state=stage.state,
                )
                for stage in progress.stages
            ),
            hint=(
                "esc stops and saves nothing"
                if progress.can_stop
                else "Saving. This can't be stopped now."
            ),
            folder=self._place(progress.folder),
        )

    def stopped(self, progress: RunProgress) -> RunStory:
        return RunStory(
            title="Stopped",
            sentence=_how_far(progress),
            outcomes=(_nothing_saved("Everything you chose is still there."),),
            steps=_stages(progress, reached="waiting"),
            buttons=_buttons("go_back", "start_again"),
            first_button="go_back",
        )

    def failed(self, failure: RunFailure, progress: RunProgress) -> RunStory:
        if failure.saved != "nothing":
            return self._maybe_saved(failure, progress)

        acts = _way_on(failure)
        saving = failure.stage == "Save"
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
            steps=_stages(progress, reached="failed"),
            buttons=_buttons(*acts),
            first_button=acts[0],
            hint="e shows the error itself",
        )

    def done(
        self, kind: SuccessKind, result: TaskExecutionResult, progress: RunProgress
    ) -> RunStory:
        match kind:
            case "done" | "done_with_notes" | "done_uncounted":
                return self._ready(result, progress)
            case "partly_done":
                return self._incomplete(result, progress)
            case "save_unknown":
                return self._out_of_reach(result, progress)
            case "saved_not_found":
                return self._not_found(result, progress)

    def _ready(self, result: TaskExecutionResult, progress: RunProgress) -> RunStory:
        pages = [document.pages for document in result.documents if document.pages is not None]
        made = [format_count(len(result.documents), "PDF")]
        if len(pages) == len(result.documents):
            made.append(format_count(sum(pages), "page"))
        return RunStory(
            title="Your backup is ready",
            sentence=", ".join([*made, "all checked"]),
            notes=_notes(progress),
            steps=self._next_steps(),
            buttons=_buttons("open_pdfs"),
            first_button="open_pdfs",
            folder=self._new_folder(result),
            fingerprint=_fingerprint(result),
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
            return "Does sheet 1 open the backup?"
        sheets = "sheets 1 and 2" if needed == 2 else f"sheets 1 to {needed}"
        return f"Do {sheets} open the backup?"

    def _stopping(self, progress: RunProgress) -> RunStory:
        return RunStory(
            title="Stopping",
            sentence="The step that is running has to end first",
            outcomes=_pdfs_done(progress),
            steps=_stages(progress, reached="waiting"),
            hint="Nothing will be saved.",
        )

    def _maybe_saved(self, failure: RunFailure, progress: RunProgress) -> RunStory:
        there = failure.saved == "there"
        return RunStory(
            title=(
                "Your PDFs are there, but the save was not confirmed" if there else _MAYBE_THERE
            ),
            sentence=_where(failure, progress),
            reason=None if there else self._reason(failure),
            outcomes=(_not_again("Look in the folder first"),),
            steps=_stages(progress, reached="failed"),
            buttons=_buttons("open_folder", "go_back"),
            first_button="open_folder",
            hint="e shows the error itself",
            folder=self._place(progress.folder),
        )

    def _incomplete(self, result: TaskExecutionResult, progress: RunProgress) -> RunStory:
        """The folder is there, but not every PDF is in it.

        New backup never says itself that it only did a part, so at least one is missing.
        """

        found = [document.path for document in result.documents]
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
            buttons=_buttons("open_folder", "go_back"),
            first_button="open_folder",
            folder=self._new_folder(result),
        )

    def _out_of_reach(self, result: TaskExecutionResult, progress: RunProgress) -> RunStory:
        """The PDFs were saved, but now the folder can't be looked at and none of them is seen."""

        return RunStory(
            title=_MAYBE_THERE,
            sentence=_were_made(result),
            reason=_PLACE_REASONS["place_gone"],
            outcomes=(_not_again("Look in the folder first"),),
            notes=_notes(progress),
            buttons=_buttons("open_folder", "go_back"),
            first_button="open_folder",
            folder=self._new_folder(result),
        )

    def _not_found(self, result: TaskExecutionResult, progress: RunProgress) -> RunStory:
        """The PDFs were saved, but nothing is where they were put. So there is nothing to open."""

        return RunStory(
            title="Your PDFs are not where they were saved",
            sentence=_were_made(result),
            reason=StoryText(
                "The new folder is gone or empty.", "It may have been moved during the save."
            ),
            outcomes=(_not_again("Look for them first"),),
            notes=_notes(progress),
            buttons=_buttons("go_back"),
            first_button="go_back",
        )

    def _new_folder(self, result: TaskExecutionResult) -> Path:
        return self._place(next((path.parent for path in result.output_paths), None))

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
            "Keep the sheets in different places", "With people or in places you trust"
        )
        if self.recovery is None:
            keep = StoryStep("Hide the recovery guide well", "Who finds it can open the backup")
        return (
            StoryStep(
                "Open and print at 100% size",
                "With 'fit to page' codes may not scan",
                act="open_pdfs",
            ),
            StoryStep(
                "Test a printed page", "Scan a page or a sheet, pick the scan", act="test_pdfs"
            ),
            StoryStep(
                "Copy the fingerprint",
                "Keep it to check what is newest later",
                act="copy_fingerprint",
            ),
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


def _were_made(result: TaskExecutionResult) -> str:
    made = len(result.output_paths)
    return f"{format_count(made, 'PDF')} {'was' if made == 1 else 'were'} made"


def _buttons(*acts: StoryAct) -> tuple[StoryButton, ...]:
    return tuple(StoryButton(act, _LABELS[act]) for act in acts)


def _way_on(failure: RunFailure) -> tuple[StoryAct, StoryAct]:
    """What to offer, with the act that helps most first."""

    if failure.reason in _FILE_REASONS or failure.reason == "not_ready":
        return "go_back", "try_again"
    if failure.reason in _PLACE_REASONS:
        return "choose_folder", "try_again"
    if failure.reason == "document_unreadable" and failure.document == "backup":
        return "larger_codes", "try_again"
    return "try_again", "go_back"


def _stages(progress: RunProgress, *, reached: StepState) -> tuple[StoryStep, ...]:
    """The stages of a run that goes no further. ``reached`` marks the one it was in."""

    return tuple(
        StoryStep(stage.name, state=reached if stage.state == "running" else stage.state)
        for stage in progress.stages
    )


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
    if failure.stage is None:
        return "It failed before it began"
    if failure.document is not None and progress.pdfs is not None:
        return f"at PDF {len(progress.finished) + 1} of {progress.pdfs}"
    return f"It failed at '{failure.stage}'"


def _fingerprint(result: TaskExecutionResult) -> tuple[str, ...]:
    value = next((detail.value for detail in result.details if detail.key == "doc_hash"), None)
    if not isinstance(value, str):
        return ()
    return tuple(value[start : start + 4] for start in range(0, len(value), 4))


__all__ = ["BackupStories"]
