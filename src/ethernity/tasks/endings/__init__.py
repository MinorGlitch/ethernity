"""What a screen says before, during and after a run. The screen only draws it."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, TypeAlias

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
_BUTTON_LABELS: Mapping[StoryAct, str] = {
    "choose_folder": "Choose another folder",
    "larger_codes": "Use larger codes",
    "open_folder": "Open the folder",
    "open_pdfs": "Open the PDFs",
    "start_again": "Start again",
    "try_again": "Try again",
}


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


@dataclass(frozen=True, slots=True)
class StoryButton:
    act: StoryAct
    label: str


def story_buttons(own: Mapping[StoryAct, str], *acts: StoryAct) -> tuple[StoryButton, ...]:
    """The buttons for ``acts``. ``own`` has the labels that differ from task to task."""

    labels = {**_BUTTON_LABELS, **own}
    return tuple(StoryButton(act, labels[act]) for act in acts)


@dataclass(frozen=True, slots=True, kw_only=True)
class RunStory:
    """Everything a screen says about a run at one moment.

    - ``outcomes`` are what comes out of it, or came out. There are two for an update with new
      sheets, because each is saved on its own.
    - ``reason`` is why it failed, and what helps.
    - ``notes`` are things to know: warnings before the run, or what the run reported.
    - ``steps`` are the stages while it runs and when it did not finish, and what to do next when
      it is done.
    - ``first_button`` has the focus. None when there are no buttons.
    - ``risky`` is True when the first act can't be undone or leaves the user with less.
    - ``left`` says what is drawn beside it: the pages of the PDFs or the files.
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
    first_button: StoryAct | None = None
    risky: bool = False
    left: Literal["pages", "files"] = "pages"
    careful: bool = False
    hint: str = ""
    error: str = field(default="", repr=False)
    folder: Path | None = None
    place: Literal["folder", "file"] = "folder"
    fingerprint: tuple[str, ...] = ()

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


def place_name(name: str) -> str:
    """The name of a new folder or file, as it is written.

    Before a run a new backup has a sample name, with a place in it that the run fills in. Real
    names stay as they are, whatever is in them.
    """

    return "backup-‹id›" if name == "backup-<id>" else name


__all__ = [
    "ACTS_OF_THE_RUN_SCREEN",
    "ERROR_HINT",
    "RunStory",
    "StepState",
    "StoryAct",
    "StoryButton",
    "StoryStep",
    "StoryText",
    "place_name",
    "story_buttons",
]
