"""What Recovery kit says before, during and after its run."""

from __future__ import annotations

from dataclasses import dataclass, replace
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
from ethernity.tasks.kit import ApprovedKit
from ethernity.tasks.models import TaskExecutionResult
from ethernity.tasks.run_ending import FailureReason, RunFailure, SuccessKind
from ethernity.tasks.run_progress import RunProgress

# "look_again" and "larger_codes" are of the kit: its screen looks at the place of the file once
# more, or opens the options.
_LABELS: dict[StoryAct, str] = {
    "go_back": "Back to the kit",
    "start_again": "Start again",
    "try_again": "Try again",
    "look_again": "Look again",
    "larger_codes": "Use larger codes",
    "choose_folder": "Choose another folder",
    "open_folder": "Open the folder",
    "open_pdfs": "Open the PDF",
}

_PLACE_REASONS: dict[FailureReason, StoryText] = {
    "disk_full": StoryText("The disk is full.", "Make room, or save the kit somewhere else."),
    "place_refused": StoryText("This folder is read-only.", "Save the kit somewhere else."),
    "place_gone": StoryText("This folder can't be reached.", "The drive may have been unplugged."),
}

_ANOTHER_RUN = "Another run asks before it replaces a file."
_ERROR_HINT = "e shows the error itself"

_NEXT_STEPS = (
    StoryStep(
        "Open and print at 100% size", "With 'fit to page' codes may not scan", act="open_pdfs"
    ),
    StoryStep("Scan it once and see that it opens", "The kit works without a network"),
    StoryStep(
        "Keep it with your backup",
        "You still need your backup documents and passphrase or recovery sheets.",
    ),
)


@dataclass(frozen=True, slots=True, kw_only=True)
class KitStories:
    """The words for one kit.

    - ``folder`` is the PDF itself: a kit is one file. "open_folder" opens the folder it is in.
    - ``pages`` is None when they are not known.
    - ``replaces`` is whether a file was there in the last look.
    - ``own_density`` is whether the user chose how much each code holds.
    """

    folder: Path
    pages: int | None
    replaces: bool
    own_density: bool

    @classmethod
    def of(cls, kit: ApprovedKit, pages: int | None) -> KitStories:
        return cls(
            folder=kit.output_path,
            pages=pages,
            replaces=kit.may_replace,
            own_density=kit.chunk_size is not None,
        )

    @property
    def marked(self) -> tuple[Path, ...]:
        """A kit is made from nothing of the user."""

        return ()

    @property
    def reports_pdfs(self) -> bool:
        return True

    def confirm(self) -> RunStory:
        """The last look before the run."""

        pages = "" if self.pages is None else format_count(self.pages, "page")
        create = StoryButton("create", f"Create {pages or '1 PDF'}")
        story = RunStory(
            title="Create this kit?",
            sentence="Works offline in any browser",
            outcomes=(StoryText("1 PDF", pages),),
            buttons=(create, StoryButton("go_back", "Go back")),
            first_button="create",
            folder=self.folder,
            place="file",
        )
        if not self.replaces:
            return story
        return replace(
            story,
            title="Replace the file that is here?",
            sentence=f"{self.folder.name} already exists",
            notes=(StoryText("The old file will be gone."),),
            buttons=(replace(create, label="Replace it"), StoryButton("go_back", "Go back")),
            first_button="go_back",
            risky=True,
        )

    def running(self, progress: RunProgress) -> RunStory:
        """The run itself, also while it is saving or stopping."""

        if progress.stopping:
            return RunStory(
                title="Stopping",
                sentence="The step that is running has to end first",
                steps=_stages(progress, "waiting"),
                hint="Nothing will be saved.",
            )
        return RunStory(
            title="Making your kit",
            sentence="Saved once everything is checked",
            steps=_stages(progress, "running"),
            hint=(
                "esc stops and saves nothing"
                if progress.can_stop
                else "Saving. This can't be stopped now."
            ),
            folder=self.folder,
            place="file",
        )

    def stopped(self, progress: RunProgress) -> RunStory:
        return RunStory(
            title="Stopped",
            sentence="before anything was saved",
            outcomes=(self._nothing_saved(),),
            steps=_stages(progress, "waiting"),
            buttons=_buttons("go_back", "start_again"),
            first_button="go_back",
        )

    def failed(self, failure: RunFailure, progress: RunProgress) -> RunStory:
        where = f"It failed at '{failure.stage}'" if failure.stage else "It failed before it began"
        steps = _stages(progress, "failed")
        if failure.saved != "nothing":
            there = failure.saved == "there"
            return RunStory(
                title=(
                    "Your kit is there, but the save was not confirmed"
                    if there
                    else "Your kit may be there"
                ),
                sentence=where,
                reason=None if there else self._reason(failure),
                outcomes=(StoryText("Look at the PDF first", _ANOTHER_RUN),),
                steps=steps,
                buttons=_buttons("open_folder", "go_back"),
                first_button="open_folder",
                hint=_ERROR_HINT,
                folder=self.folder,
                place="file",
            )
        acts = self._way_on(failure)
        return RunStory(
            title="The kit was not replaced" if self.replaces else "The kit was not made",
            sentence=where,
            reason=self._reason(failure),
            outcomes=(self._nothing_saved(),),
            steps=steps,
            buttons=_buttons(*acts),
            first_button=acts[0],
            hint=_ERROR_HINT,
        )

    def done(
        self, kind: SuccessKind, result: TaskExecutionResult, progress: RunProgress
    ) -> RunStory:
        match kind:
            case "done" | "done_with_notes" | "done_uncounted":
                return self._ready(result, progress)
            case "save_unknown":
                # The drive may only be away for a moment, so there may be something to open.
                return replace(
                    _not_seen("Your kit may be there", _PLACE_REASONS["place_gone"]),
                    buttons=_buttons("open_folder", "go_back"),
                    first_button="open_folder",
                    folder=self.folder,
                    place="file",
                )
            case "partly_done" | "saved_not_found":
                reason = StoryText("The PDF is gone.", "It may have been moved during the save.")
                return _not_seen("Your kit is not where it was saved", reason)

    def _ready(self, result: TaskExecutionResult, progress: RunProgress) -> RunStory:
        pages = next((document.pages for document in result.documents), None)
        counted = "" if pages is None else f", {format_count(pages, 'page')}"
        return RunStory(
            title="Your kit is ready",
            sentence=f"1 PDF{counted}, checked",
            notes=tuple(
                StoryText(warning.message)
                for warning in progress.warnings
                if warning.severity == "warning"
            ),
            steps=_NEXT_STEPS,
            buttons=_buttons("open_pdfs"),
            first_button="open_pdfs",
            folder=self.folder,
            place="file",
        )

    def _nothing_saved(self) -> StoryText:
        detail = (
            "The file that was here is unchanged."
            if self.replaces
            else "Everything you chose is still there."
        )
        return StoryText("Nothing was saved", detail)

    def _reason(self, failure: RunFailure) -> StoryText:
        if failure.reason == "not_ready":
            return StoryText(
                failure.message or "Something you chose no longer works.",
                "It was found just before the kit was made.",
            )
        if failure.reason == "document_unreadable":
            return StoryText("The kit can't be read back.", "Every PDF is read back before saving.")
        return _PLACE_REASONS.get(
            failure.reason, StoryText("Something unexpected went wrong.", "Your files are safe.")
        )

    def _way_on(self, failure: RunFailure) -> tuple[StoryAct, StoryAct]:
        """What to offer, with the act that helps most first."""

        if failure.reason == "not_ready":
            # The same run would be refused again, so the kit has to be looked at once more.
            return "look_again", "go_back"
        if failure.reason in _PLACE_REASONS:
            return "choose_folder", "try_again"
        if failure.reason == "document_unreadable" and self.own_density:
            return "larger_codes", "try_again"
        return "try_again", "go_back"


def _not_seen(title: str, reason: StoryText) -> RunStory:
    """The kit was saved, but it can't be seen now."""

    return RunStory(
        title=title,
        sentence="1 PDF was made",
        reason=reason,
        outcomes=(StoryText("Look for it first", _ANOTHER_RUN),),
        buttons=_buttons("go_back"),
        first_button="go_back",
    )


def _buttons(*acts: StoryAct) -> tuple[StoryButton, ...]:
    return tuple(StoryButton(act, _LABELS[act]) for act in acts)


def _stages(progress: RunProgress, now: StepState) -> tuple[StoryStep, ...]:
    """The stages of the run, with ``now`` for the one it is in."""

    states = [now if stage.state == "running" else stage.state for stage in progress.stages]
    names = [stage.name for stage in progress.stages]
    return tuple(StoryStep(name, state=state) for name, state in zip(names, states, strict=True))


__all__ = ["KitStories"]
