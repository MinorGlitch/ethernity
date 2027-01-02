"""What Recovery kit says before, during and after its run."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

from ethernity.app.desk.execution import endings
from ethernity.app.desk.execution.endings import RunStory, StoryButton, StoryStep, StoryText
from ethernity.app.desk.execution.outcome import RunFailure, SuccessKind
from ethernity.app.desk.execution.progress import RunProgress
from ethernity.jobs.kit.service import KitRequest, KitResult
from ethernity.jobs.shared.file_summary import format_count

# "look_again" and "larger_codes" are of the kit: its screen looks at the place of the file once
# more, or opens the options.
_BACK = StoryButton("go_back", "Back to the kit")

_PLACE_REASONS = endings.save_problems("kit")

_ANOTHER_RUN = "Another run asks before it replaces a file."

_NEXT_STEPS = (
    endings.PRINT_PDFS,
    StoryStep("Scan it once and see that it opens", "The kit works without a network"),
    StoryStep(
        "Keep it with your backup",
        "You still need your backup documents and passphrase or shards.",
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

    marked = ()  # A kit uses no input files.
    reports_pdfs = True

    @classmethod
    def of(cls, kit: KitRequest, pages: int | None) -> KitStories:
        return cls(
            folder=kit.output_path,
            pages=pages,
            replaces=kit.may_replace,
            own_density=kit.chunk_size is not None,
        )

    def confirm(self) -> RunStory:
        """The last look before the run."""

        pages = "" if self.pages is None else format_count(self.pages, "page")
        story = RunStory(
            title="Create this kit?",
            sentence="Works offline in any browser",
            outcomes=(StoryText("1 PDF", pages),),
            buttons=endings.confirm_buttons(f"Create {pages or '1 PDF'}"),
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
            buttons=endings.confirm_buttons("Replace it"),
            focus="go_back",
            risky=True,
        )

    def running(self, progress: RunProgress) -> RunStory:
        """The run itself, also while it is saving or stopping."""

        if progress.stopping:
            return endings.stopping(progress)
        return RunStory(
            title="Making your kit",
            sentence="Saved once everything is checked",
            steps=endings.stages(progress, "running"),
            hint=endings.saving_hint(progress),
            folder=self.folder,
            place="file",
        )

    def stopped(self, progress: RunProgress) -> RunStory:
        return endings.stopped(progress, self._nothing_saved(), _BACK)

    def failed(self, failure: RunFailure, progress: RunProgress) -> RunStory:
        if failure.saved != "nothing":
            return failure.after_save(
                progress,
                self._not_seen(
                    "Your kit may be there",
                    self._reason(failure),
                    sentence=endings.failed_at(failure.stage),
                    look="Look at the PDF first",
                ),
                there="Your kit is there, but the save was not confirmed",
            )
        return RunStory(
            title="The kit was not replaced" if self.replaces else "The kit was not made",
            sentence=endings.failed_at(failure.stage),
            reason=self._reason(failure),
            outcomes=(self._nothing_saved(),),
            steps=endings.stages(progress, "failed"),
            buttons=self._way_on(failure),
            hint=endings.ERROR_HINT,
        )

    def done(self, kind: SuccessKind, result: KitResult, progress: RunProgress) -> RunStory:
        match kind:
            case "done" | "done_with_notes" | "done_uncounted":
                return self._ready(result, progress)
            case "save_unknown":
                return self._not_seen("Your kit may be there", endings.FOLDER_GONE)
            case "partly_done" | "saved_not_found":
                reason = StoryText("The PDF is gone.", "It may have been moved during the save.")
                return self._not_seen("Your kit is not where it was saved", reason).missing()

    def _ready(self, result: KitResult, progress: RunProgress) -> RunStory:
        made = endings.pdf_summary(result.documents) if result.pages is not None else "1 PDF"
        return RunStory(
            title="Your kit is ready",
            sentence=f"{made}, checked",
            notes=endings.reported_warnings(progress),
            steps=_NEXT_STEPS,
            buttons=(StoryButton("open_pdfs", "Open the PDF"),),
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

    def _way_on(self, failure: RunFailure) -> tuple[StoryButton, StoryButton]:
        """What to offer, with the act that helps most first."""

        if failure.reason == "not_ready":
            # The same run would be refused again, so the kit has to be looked at once more.
            return StoryButton("look_again", "Look again"), _BACK
        if failure.reason in _PLACE_REASONS:
            return endings.CHOOSE_FOLDER, endings.TRY_AGAIN
        if failure.reason == "document_unreadable" and self.own_density:
            return endings.LARGER_CODES, endings.TRY_AGAIN
        return endings.TRY_AGAIN, _BACK

    def _not_seen(
        self,
        title: str,
        reason: StoryText,
        *,
        sentence: str = "1 PDF was made",
        look: str = "Look for it first",
    ) -> RunStory:
        return RunStory(
            title=title,
            sentence=sentence,
            reason=reason,
            outcomes=(StoryText(look, _ANOTHER_RUN),),
            buttons=(endings.OPEN_FOLDER, _BACK),
            folder=self.folder,
            place="file",
        )


__all__ = ["KitStories"]
