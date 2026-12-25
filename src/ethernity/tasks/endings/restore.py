"""What Restore says before, during and after its run."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ethernity.tasks.endings import (
    RunStory,
    StepState,
    StoryAct,
    StoryButton,
    StoryStep,
    StoryText,
)
from ethernity.tasks.file_summary import format_count
from ethernity.tasks.models import TaskExecutionResult
from ethernity.tasks.open_backup import NewestAnswer, OpenBackupSnapshot
from ethernity.tasks.restore import (
    RestoreTaskState,
    chosen_version,
    files_words,
    unverified_words,
    was_verified,
)
from ethernity.tasks.run_ending import RunFailure, SuccessKind
from ethernity.tasks.run_progress import RunProgress, StageState
from ethernity.tasks.shown_text import shown_text

_LABELS: dict[StoryAct, str] = {
    "go_back": "Back to the backup",
    "start_again": "Start again",
    "try_again": "Try again",
    "choose_folder": "Choose another folder",
    "open_folder": "Open the folder",
}

# What is wrong with a page or sheet, and what helps.
_PAGE_REASONS = {
    "file_refused": ("can't be opened.", "Allow Ethernity to read it, or load a copy."),
    "file_missing": ("is gone.", "Load it again from where it is now."),
    "file_unreadable": ("can't be read any more.", "Is its drive still plugged in?"),
}
_FOLDER_REASONS = {
    "disk_full": StoryText("There is no room for the files.", "Make room, or use another disk."),
    "place_refused": StoryText("Nothing can be saved in this folder.", "It may be read-only."),
    "place_gone": StoryText("The folder can't be reached.", "Is its drive still plugged in?"),
}
_STAGE_REASONS = {
    "Read and verify pages": StoryText(
        "The pages could not be read again.", "They may have changed since you loaded them."
    ),
    "Unlock backup": StoryText(
        "The backup did not open.", "Check the passphrase or the sheets, and what you loaded."
    ),
}
_LATER_UPDATE = StoryText(
    "A later update may exist on paper", "Only what you loaded could be restored."
)
_FOREIGN_PAGES = StoryText("Pages of another backup are left out")


@dataclass(frozen=True, slots=True, kw_only=True)
class RestoreStories:
    """The words for restoring one version of an opened backup.

    - ``version`` is None for the newest one that is loaded, when nothing after it is left out.
    - ``left_out`` names loaded updates that can't be used. None when an older version was chosen.
    - ``unsigned`` is why the signatures were not checked. None when they were.
    - ``newest_answer`` is what the user said about newer updates.
    - ``foreign_pages`` is whether pages of another backup were loaded too.
    """

    files: int
    size: int
    version: str | None
    unsigned: StoryText | None
    left_out: StoryText | None
    newest_answer: NewestAnswer | None
    marked: tuple[Path, ...]
    folder: Path
    foreign_pages: bool = False

    @classmethod
    def of(
        cls,
        state: RestoreTaskState,
        snapshot: OpenBackupSnapshot,
        newest_answer: NewestAnswer | None = None,
    ) -> RestoreStories:
        """Take what was approved."""

        version = chosen_version(state, snapshot)
        if version is None or state.output_path is None:
            raise ValueError("Choose a version and a folder first.")
        left_out = snapshot.left_out if version.is_newest else None
        name = version.name if version.index else "the original"
        single = (state.recovery_text_file, state.payloads_file)
        apart = (state.auth_text_file, state.auth_payloads_file)
        return cls(
            files=len(version.files),
            size=version.size,
            version=None if version.is_newest and left_out is None else name,
            unsigned=_not_verified(snapshot) if snapshot.unsigned else None,
            left_out=StoryText(left_out.words, left_out.detail) if left_out is not None else None,
            newest_answer=newest_answer,
            marked=(
                *state.source_paths,
                *state.recovery_documents,
                *state.recovery_payload_files,
                *(path for path in (*single, *apart) if path is not None),
            ),
            folder=state.output_path.expanduser().absolute(),
            foreign_pages=snapshot.foreign_documents > 0,
        )

    @property
    def reports_pdfs(self) -> bool:
        return False

    def confirm(self) -> RunStory:
        """The last look before the run."""

        files = format_count(self.files, "file")
        return RunStory(
            title="Restore these files?",
            sentence=self._what_comes_out(),
            outcomes=(StoryText(files, "in a folder of their own"),),
            notes=(
                *self._cautions(verified=self.unsigned is None),
                *((_FOREIGN_PAGES,) if self.foreign_pages else ()),
            ),
            buttons=(StoryButton("create", f"Restore {files}"), StoryButton("go_back", "Go back")),
            first_button="create",
            left="files",
            folder=self.folder,
        )

    def running(self, progress: RunProgress) -> RunStory:
        """The run itself, also while it is saving or stopping."""

        if progress.stopping:
            title, sentence = "Stopping", "The step that is running has to end first"
            hint = "Nothing will be saved."
        else:
            title, sentence = "Restoring your files", "Saved once all of them are ready"
            hint = "esc stops and saves nothing" if progress.can_stop else "Saving. Please wait."
        return RunStory(
            title=title,
            sentence=sentence,
            outcomes=self._files_done(progress),
            steps=_steps(progress, "waiting" if progress.stopping else "running"),
            hint=hint,
            left="files",
            folder=self.folder,
        )

    def stopped(self, progress: RunProgress) -> RunStory:
        return RunStory(
            title="Stopped",
            sentence=_how_far(progress),
            outcomes=(StoryText("Nothing was saved", "The backup is still open."),),
            steps=_steps(progress, "waiting"),
            left="files",
            buttons=_buttons("go_back", "start_again"),
            first_button="go_back",
        )

    def failed(self, failure: RunFailure, progress: RunProgress) -> RunStory:
        if failure.saved != "nothing":
            return self._perhaps_there(
                "Your files are there, but the save was not confirmed"
                if failure.saved == "there"
                else "Your files may be there",
                reason=None if failure.saved == "there" else self._reason(failure),
                steps=_steps(progress, "failed"),
                hint="e shows the error itself",
            )
        if failure.reason in _FOLDER_REASONS:
            acts = ("choose_folder", "try_again")
        elif failure.stage in _STAGE_REASONS or failure.reason != "other":
            acts = ("go_back", "try_again")
        else:
            acts = ("try_again", "go_back")
        return RunStory(
            title="Your files were not restored",
            sentence=(
                f"It failed at '{failure.stage}'" if failure.stage else "It failed before it began"
            ),
            reason=self._reason(failure),
            outcomes=(StoryText("Nothing was saved", "The backup is still open."),),
            steps=_steps(progress, "failed"),
            hint="e shows the error itself",
            left="files",
            buttons=_buttons(*acts),
            first_button=acts[0],
        )

    def done(
        self, kind: SuccessKind, result: TaskExecutionResult, progress: RunProgress
    ) -> RunStory:
        match kind:
            case "done" | "done_with_notes" | "done_uncounted":
                return self._ready(result, progress)
            case "partly_done":
                return self._perhaps_there(
                    "Not all of your files are back",
                    reason=StoryText(
                        "Some files are missing.", "The folder may have changed during the save."
                    ),
                    notes=_reported(progress),
                )
            case "save_unknown":
                return self._perhaps_there(
                    "Your files may be there",
                    reason=_FOLDER_REASONS["place_gone"],
                    notes=_reported(progress),
                )
            case "saved_not_found":
                return RunStory(
                    title="Your files are not where they were saved",
                    sentence=f"{format_count(self.files, 'file')} restored",
                    reason=StoryText(
                        "The new folder is gone or empty.", "Was it moved during the save?"
                    ),
                    outcomes=(StoryText("Look for it first", "Then restore to another folder."),),
                    notes=_reported(progress),
                    left="files",
                    buttons=_buttons("go_back"),
                    first_button="go_back",
                )

    def _ready(self, result: TaskExecutionResult, progress: RunProgress) -> RunStory:
        verified = was_verified(result)
        steps = (
            StoryStep("Open a few of them", "See that they are the right ones"),
            StoryStep("Keep the paper", "It is still your backup"),
        )
        return RunStory(
            title="Your files are back" if verified else "Your files are back, not verified",
            sentence=self._what_comes_out(),
            notes=(*self._cautions(verified=verified), *_reported(progress)),
            steps=steps,
            careful=not verified,
            left="files",
            folder=self.folder,
            buttons=_buttons("open_folder"),
            first_button="open_folder",
        )

    def _perhaps_there(
        self,
        title: str,
        *,
        reason: StoryText | None,
        notes: tuple[StoryText, ...] = (),
        steps: tuple[StoryStep, ...] = (),
        hint: str = "",
    ) -> RunStory:
        """Something of it is there or may be, so another run is not what helps."""

        return RunStory(
            title=title,
            sentence=self._what_comes_out(),
            reason=reason,
            outcomes=(
                StoryText("Look in the folder first", "Restoring again needs an empty folder."),
            ),
            notes=notes,
            steps=steps,
            hint=hint,
            left="files",
            folder=self.folder,
            buttons=_buttons("open_folder", "go_back"),
            first_button="open_folder",
        )

    def _what_comes_out(self) -> str:
        files = files_words(self.files, self.size)
        return files if self.version is None else f"{files}, from {self.version}"

    def _cautions(self, *, verified: bool) -> tuple[StoryText, ...]:
        left_out = (self.left_out,) if self.left_out is not None else ()
        if not verified:
            return (self.unsigned or _not_verified(None), *left_out)
        if left_out:
            return left_out
        # An older version was chosen on purpose, and a match was made with what the user kept.
        if self.version is not None or self.newest_answer == "fingerprint":
            return ()
        return (_LATER_UPDATE,)

    def _files_done(self, progress: RunProgress) -> tuple[StoryText, ...]:
        total = self.files if progress.files_total is None else progress.files_total
        return (StoryText(str(progress.files_done), f"of {format_count(total, 'file')}"),)

    def _reason(self, failure: RunFailure) -> StoryText:
        if failure.reason in _PAGE_REASONS:
            what, detail = _PAGE_REASONS[failure.reason]
            name = shown_text(failure.path.name) if failure.path is not None else "One of the pages"
            return StoryText(f"{name} {what}", detail)
        if failure.reason in _FOLDER_REASONS:
            return _FOLDER_REASONS[failure.reason]
        if failure.message is not None:
            return StoryText(failure.message)
        return _STAGE_REASONS.get(
            failure.stage or "",
            StoryText("Something unexpected went wrong.", "The error itself may say more."),
        )


def _not_verified(snapshot: OpenBackupSnapshot | None) -> StoryText:
    """Pages without a signature and pages with a wrong one are not the same thing."""

    signatures = snapshot.signatures if snapshot is not None else "missing"
    why = "They may have been changed." if signatures == "wrong" else "They were not signed."
    return StoryText(unverified_words(signatures), f"{why} Check the files before you use them.")


def _reported(progress: RunProgress) -> tuple[StoryText, ...]:
    """The warnings of the run."""

    return tuple(
        StoryText(issue.message) for issue in progress.warnings if issue.severity == "warning"
    )


def _buttons(*acts: StoryAct) -> tuple[StoryButton, ...]:
    return tuple(StoryButton(act, _LABELS[act]) for act in acts)


def _steps(progress: RunProgress, running: StepState) -> tuple[StoryStep, ...]:
    """The stages. ``running`` is what the one that runs, or ran last, looks like."""

    marks: dict[StageState, StepState] = {"waiting": "waiting", "running": running, "done": "done"}
    return tuple(StoryStep(stage.name, state=marks[stage.state]) for stage in progress.stages)


def _how_far(progress: RunProgress) -> str:
    if progress.files_total is not None:
        return f"with {progress.files_done} of {format_count(progress.files_total, 'file')} ready"
    return "before it began" if progress.stage is None else "before any file was ready"


__all__ = ["RestoreStories"]
