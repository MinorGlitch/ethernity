"""What a screen says before, during and after a run. The screen only draws it."""

from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Literal, TypeAlias

from ethernity.app.desk.shown_text import shown_text
from ethernity.jobs.shared.file_summary import format_count

if TYPE_CHECKING:
    from ethernity.app.desk.execution.outcome import FailureReason, RunFailure
    from ethernity.app.desk.execution.progress import RunProgress
    from ethernity.jobs.shared.documents import CreatedDocument

# What a button or a step does. The story knows when it is right.
#
# These the run screen does itself:
# - "create" starts the run that was looked over.
# - "try_again" and "start_again" run it once more. That makes a second backup when the first one
#   was saved after all, so ``run_ending`` takes them out of every ending unless nothing was saved.
# - "open_folder", "open_pdfs", "test_pdfs" and "copy_fingerprint" do something with the result.
#
# With any other name the run screen closes, and the task gets the name in its ``go_on_after``. A
# task names its own, such as "larger_codes" for one of its choices. "go_back" is the one without a
# choice. When something was saved, only an ending that offers "go_back" keeps what the user
# entered: see ``RunEnding.task_is_over``.
StoryAct: TypeAlias = str
ACTS_OF_THE_RUN_SCREEN: frozenset[StoryAct] = frozenset(
    {
        "create",
        "try_again",
        "start_again",
        "open_folder",
        "open_pdfs",
        "test_pdfs",
        "copy_fingerprint",
    }
)
StepState = Literal["waiting", "running", "done", "failed"]

# What stands at the bottom when an ending has the text of an error.
ERROR_HINT = "e shows the error itself"


@dataclass(frozen=True, slots=True)
class StoryText:
    """A short statement and what there is to know about it.

    ``state`` is for an outcome that is one of several, when some were made and others not.
    """

    text: str
    detail: str = ""
    state: Literal["done", "failed"] | None = None


@dataclass(frozen=True, slots=True)
class StoryStep:
    """A stage of the run, with ``state``, or something to do after it, with ``act``."""

    text: str
    detail: str = ""
    act: StoryAct | None = None
    state: StepState | None = None


FOLDER_GONE = StoryText("This folder can't be reached.", "The drive may have been unplugged.")
PRINT_PDFS = StoryStep(
    "Open and print at 100% size", "With 'fit to page' codes may not scan", act="open_pdfs"
)
COPY_FINGERPRINT = StoryStep(
    "Copy the fingerprint", "Keep it to check what is newest later", act="copy_fingerprint"
)


def save_problems(what: str) -> dict[FailureReason, StoryText]:
    return {
        "disk_full": StoryText(
            "The disk is full.", f"Make room, or save the {what} somewhere else."
        ),
        "place_refused": StoryText("This folder is read-only.", f"Save the {what} somewhere else."),
        "place_gone": FOLDER_GONE,
    }


_PAGE_REASONS: dict[FailureReason, tuple[str, str]] = {
    "file_refused": ("can't be opened.", "Allow Ethernity to read it, or load a copy."),
    "file_missing": ("is gone.", "Load it again from where it is now."),
    "file_unreadable": ("can't be read any more.", "Is its drive still plugged in?"),
}


def page_problem(failure: RunFailure) -> StoryText | None:
    """An old page or shard that could not be opened."""
    if failure.reason not in _PAGE_REASONS:
        return None
    what, detail = _PAGE_REASONS[failure.reason]
    name = shown_text(failure.path.name) if failure.path is not None else "One of the pages"
    return StoryText(f"{name} {what}", detail)


def stages(progress: RunProgress, current: StepState, *, detail: str = "") -> tuple[StoryStep, ...]:
    """Show the current stage as waiting when stopped, or failed after an error."""

    return tuple(
        StoryStep(name, detail, state=current)
        if index == progress.stage_index
        else StoryStep(name, state="done" if index < progress.stage_index else "waiting")
        for index, name in enumerate(progress.stages)
    )


def saving_hint(progress: RunProgress) -> str:
    if progress.can_stop:
        return "esc stops and saves nothing"
    return "Saving. This can't be stopped now."


def failed_at(stage: str | None) -> str:
    return f"It failed at '{stage}'" if stage else "It failed before it began"


def reported_warnings(progress: RunProgress) -> tuple[StoryText, ...]:
    return tuple(
        StoryText(issue.message) for issue in progress.warnings if issue.severity == "warning"
    )


def pdf_summary(documents: tuple[CreatedDocument, ...]) -> str:
    """Leave out the page total if any PDF could not be counted."""

    pdfs = format_count(len(documents), "PDF")
    pages = [doc.pages for doc in documents if doc.pages is not None]
    if len(pages) != len(documents):
        return pdfs
    return f"{pdfs}, {format_count(sum(pages), 'page')}"


@dataclass(frozen=True, slots=True)
class StoryButton:
    act: StoryAct
    label: str


BACK_TO_BACKUP = StoryButton("go_back", "Back to the backup")
BACK_TO_FILES = StoryButton("go_back", "Back to the files")
OPEN_FOLDER = StoryButton("open_folder", "Open the folder")
OPEN_PDFS = StoryButton("open_pdfs", "Open the PDFs")
TRY_AGAIN = StoryButton("try_again", "Try again")
CHOOSE_FOLDER = StoryButton("choose_folder", "Choose another folder")
LARGER_CODES = StoryButton("larger_codes", "Use larger codes")


def confirm_buttons(label: str) -> tuple[StoryButton, StoryButton]:
    return StoryButton("create", label), StoryButton("go_back", "Go back")


@dataclass(frozen=True, slots=True, kw_only=True)
class RunStory:
    """Everything a screen says about a run at one moment.

    - ``outcomes`` are what comes out of it, or came out. There are two for an update with new
      sheets, because each is saved on its own.
    - ``reason`` is why it failed, and what helps.
    - ``notes`` are things to know: warnings before the run, or what the run reported.
    - ``steps`` are the stages while it runs and when it did not finish, and what to do next when
      it is done.
    - ``focus`` overrides the usual focus on the first button, for example to avoid overwriting.
    - ``risky`` is True when the first act can't be undone or leaves the user with less.
    - ``careful`` is True when the run went well and the user still has to be careful, for example
      because nothing shows that the files are the right ones.
    - ``hint`` is the text at the bottom. A line that begins with a key shows it as one.
    - ``error`` is the text of an error that a result holds, for a run that only did a part. Only
      ``done`` sets it, as it came. ``run_ending`` takes it out, and keeps what can be shown in its
      ``detail``.
    - ``folder`` is where the result is or will be, as a whole path. Before the run its last part
      is a sample name. After the run it is only set when something is there or may be. So whenever
      an ending has one, the screen offers to open it with a key, also when no button does.
    - ``place`` says whether that is a folder or one file.
    - ``fingerprint`` is in groups of four. Join them to copy it.
    """

    title: str
    sentence: str
    outcomes: tuple[StoryText, ...] = ()
    reason: StoryText | None = None
    notes: tuple[StoryText, ...] = ()
    steps: tuple[StoryStep, ...] = ()
    buttons: tuple[StoryButton, ...] = ()
    focus: StoryAct | None = None
    risky: bool = False
    careful: bool = False
    hint: str = ""
    error: str = field(default="", repr=False)
    folder: Path | None = None
    place: Literal["folder", "file"] = "folder"
    fingerprint: tuple[str, ...] = ()

    def missing(self) -> RunStory:
        """There is nothing to open. Keep the task so the user can go back to it."""

        back = tuple(button for button in self.buttons if button.act == "go_back")
        return replace(self, folder=None, place="folder", buttons=back)

    @property
    def first_button(self) -> StoryAct | None:
        """Which button to focus after any unsafe retries have been removed."""

        if self.focus is not None and any(button.act == self.focus for button in self.buttons):
            return self.focus
        return self.buttons[0].act if self.buttons else None

    @property
    def folder_to_open(self) -> Path | None:
        """The folder to show the user: the result itself, or the folder that holds the one file."""

        if self.folder is None or self.place == "folder":
            return self.folder
        return self.folder.parent

    @property
    def offered(self) -> frozenset[StoryAct]:
        """What the buttons and the steps do."""

        acts = (thing.act for thing in (*self.buttons, *self.steps))
        return frozenset(act for act in acts if act is not None)

    @property
    def place_words(self) -> tuple[str, str] | None:
        """What is around the result, and the result itself, as they are written.

        A folder ends in a slash.
        """

        if self.folder is None:
            return None
        name = place_name(self.folder.name)
        return (
            os.path.join(self.folder.parent, ""),
            name if self.place == "file" else os.path.join(name, ""),
        )


def stopping(
    progress: RunProgress,
    *,
    outcomes: tuple[StoryText, ...] = (),
    folder: Path | None = None,
) -> RunStory:
    return RunStory(
        title="Stopping",
        sentence="The step that is running has to end first",
        outcomes=outcomes,
        steps=stages(progress, "waiting"),
        hint="Nothing will be saved.",
        folder=folder,
    )


def stopped(
    progress: RunProgress,
    outcome: StoryText,
    back: StoryButton,
    *,
    sentence: str = "before anything was saved",
) -> RunStory:
    return RunStory(
        title="Stopped",
        sentence=sentence,
        outcomes=(outcome,),
        steps=stages(progress, "waiting"),
        buttons=(back, StoryButton("start_again", "Start again")),
    )


def place_name(name: str) -> str:
    """The name of a new folder or file, as it is written.

    Before a run a new backup has a sample name, with a place in it that the run fills in. Real
    names stay as they are, whatever is in them.
    """

    return "backup-‹id›" if name == "backup-<id>" else name


__all__ = [
    "ACTS_OF_THE_RUN_SCREEN",
    "BACK_TO_BACKUP",
    "BACK_TO_FILES",
    "CHOOSE_FOLDER",
    "COPY_FINGERPRINT",
    "ERROR_HINT",
    "FOLDER_GONE",
    "LARGER_CODES",
    "OPEN_FOLDER",
    "OPEN_PDFS",
    "PRINT_PDFS",
    "TRY_AGAIN",
    "RunStory",
    "StepState",
    "StoryAct",
    "StoryButton",
    "StoryStep",
    "StoryText",
    "confirm_buttons",
    "failed_at",
    "page_problem",
    "pdf_summary",
    "place_name",
    "reported_warnings",
    "save_problems",
    "saving_hint",
    "stages",
    "stopped",
    "stopping",
]
