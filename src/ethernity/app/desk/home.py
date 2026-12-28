"""Home: the tasks, what each of them still holds, and the papers it is about."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Literal

from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.reactive import reactive
from textual.widgets import Label, ListItem, ListView

from ethernity.app.desk.dialogs import DeskScreen
from ethernity.app.desk.key_row import KeyRow
from ethernity.app.desk.pictures import Arrangement, Fan, Logo, PageFan, Paper
from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.held_work import HeldWork, held_work
from ethernity.tasks.saved_defaults import state_from_saved_defaults
from ethernity.tasks.settings import SettingsTaskState
from ethernity.tasks.task_story import TaskStory, short_held_words, task_story
from ethernity.tasks.task_types import TaskKey, TaskState, require_state

_MOVE = Binding.Group("choose", compact=True)


@dataclass(frozen=True, slots=True)
class HomeTask:
    """One row of Home."""

    task: TaskKey
    name: str
    about: str
    letter: str
    arrangement: Arrangement


HOME_TASKS = (
    HomeTask("backup", "New backup", "Turn files into pages", "n", "backup"),
    HomeTask("restore", "Restore", "Get the files back", "r", "restore"),
    HomeTask("add_files", "Add files", "Print an update", "a", "add_files"),
    HomeTask("replace_recovery_docs", "Replace shards", "When one is lost", "s", "replace"),
    HomeTask("rebuild", "Rebuild", "Fold updates into one", "b", "rebuild"),
    HomeTask("kit", "Recovery kit", "Works without this app", "k", "kit"),
)

# The user's names for the tasks.
TASK_NAMES: dict[TaskKey, str] = {
    **{row.task: row.name for row in HOME_TASKS},
    "settings": "Settings",
}


def _lay_out(
    stories: Mapping[TaskKey, TaskStory], design: str, paper_size: str
) -> dict[TaskKey, Fan]:
    """Lay out the papers of every task. This reads the files of the design."""
    return {
        row.task: Fan(
            row.arrangement,
            tuple(
                Paper(paper.first_page(design, paper_size), paper.name)
                for paper in stories[row.task].papers
            ),
        )
        for row in HOME_TASKS
    }


class Claim(Horizontal):
    """The name of the app, and what it is for."""

    def compose(self) -> ComposeResult:
        yield Label("ethernity", classes="product")
        yield Label("backups that live on paper")


class TaskRow(ListItem):
    """A task to open. It says what the task still holds, or else what the task is for."""

    held: reactive[tuple[HeldWork, ...]] = reactive((), recompose=True)

    def __init__(self, row: HomeTask) -> None:
        super().__init__()
        self.row = row

    def compose(self) -> ComposeResult:
        words = next(
            (short_held_words(held) for held in self.held if held.task == self.row.task), None
        )
        yield Label(self.row.name, classes="name")
        yield Label(
            self.row.about if words is None else words,
            classes="about" if words is None else "about -held",
            markup=False,
        )
        yield Label(self.row.letter, classes="letter")


class TaskMenu(ListView, inherit_bindings=False):
    """The tasks. It has the stock keys of a list, and names them in the bottom line."""

    BINDINGS = [
        Binding("up", "cursor_up", "up", group=_MOVE),
        Binding("down", "cursor_down", "down", group=_MOVE),
        Binding("enter", "select_cursor", "open", key_display="enter"),
    ]


class Explanation(Vertical):
    """Two lines about a task."""

    lines: reactive[tuple[str, str]] = reactive(("", ""), recompose=True)

    def compose(self) -> ComposeResult:
        first, second = self.lines
        yield Label(first, classes="first")
        yield Label(second, classes="second")


class Home(DeskScreen[None]):
    """The first screen.

    It asks ``read_states`` for the tasks each time it comes to the top, and keeps none of them.
    ``Opened`` says what the user wants to see. The app opens it.
    """

    BINDINGS = [
        *(Binding(row.letter, f"open('{row.task}')", row.name, show=False) for row in HOME_TASKS),
        Binding("comma", "open('settings')", "settings", key_display=","),
        Binding("question_mark", "open('help')", "help", key_display="?"),
        Binding("q", "app.quit", "quit"),
    ]
    # The window is -broad and -tall when the larger edition fits, -mid when rows fit as bars.
    HORIZONTAL_BREAKPOINTS = [(0, "-narrow"), (200, "-broad")]
    VERTICAL_BREAKPOINTS = [(0, "-low"), (44, "-mid"), (54, "-tall")]

    class Opened(Message):
        """The user opens a task, the settings or the help."""

        def __init__(self, what: TaskKey | Literal["help"]) -> None:
            super().__init__()
            self.what = what

    class Shown(Message):
        """Home came to the top, at the start or when something above it closed."""

    chosen: reactive[TaskKey] = reactive[TaskKey]("backup")
    held: reactive[tuple[HeldWork, ...]] = reactive(())
    settings: reactive[SettingsTaskState | None] = reactive(None, always_update=True)
    stories: reactive[Mapping[TaskKey, TaskStory]] = reactive[Mapping[TaskKey, TaskStory]]({})
    fans: reactive[Mapping[TaskKey, Fan]] = reactive[Mapping[TaskKey, Fan]]({})
    fan: reactive[Fan | None] = reactive(None)
    lines: reactive[tuple[str, str]] = reactive(("", ""))
    # The logo moves only while Home is on top.
    on_top: reactive[bool] = reactive(False)

    def __init__(self, read_states: Callable[[], Mapping[TaskKey, TaskState]]) -> None:
        super().__init__()
        self._read_states = read_states

    def compose(self) -> ComposeResult:
        with Horizontal():
            with Vertical(classes="tasks"):
                yield Logo().data_bind(moves=Home.on_top)
                with Vertical(classes="column"):
                    yield Claim()
                    backup, *others = (TaskRow(row).data_bind(Home.held) for row in HOME_TASKS)
                    caption = ListItem(Label("or open a backup you have"), disabled=True)
                    yield TaskMenu(backup, caption, *others)
            with Vertical(classes="papers"):
                yield PageFan().data_bind(Home.fan)
                yield Explanation().data_bind(Home.lines)
        yield KeyRow()

    # Textual also calls the method of this name in DeskScreen.
    def on_screen_resume(self) -> None:
        self.on_top = True
        self.read_tasks()
        self.post_message(self.Shown())

    def on_screen_suspend(self) -> None:
        self.on_top = False

    def read_tasks(self) -> None:
        """Show the tasks and the settings as they are now."""

        states = self._read_states()
        settings = require_state(states["settings"], SettingsTaskState)
        self.settings = settings
        self.held = held_work(states, settings)

    @on(ListView.Highlighted)
    def show_task(self, event: ListView.Highlighted) -> None:
        if isinstance(event.item, TaskRow):
            self.chosen = event.item.row.task

    def watch_settings(self) -> None:
        if self.settings is None:
            return
        new_backup = state_from_saved_defaults(BackupTaskState, {}, self.settings)
        recovery = new_backup.facts().recovery
        self.stories = {row.task: task_story(row.task, recovery) for row in HOME_TASKS}
        self.read_pages(new_backup.design, new_backup.paper_size)

    @work(exclusive=True, description="Read how the pages of each task look")
    async def read_pages(self, design: str, paper_size: str) -> None:
        self.fans = await asyncio.to_thread(_lay_out, self.stories, design, paper_size)

    def watch_chosen(self) -> None:
        self._show_chosen()

    def watch_stories(self) -> None:
        self._show_chosen()

    def watch_fans(self) -> None:
        self._show_chosen()

    def _show_chosen(self) -> None:
        self.fan = self.fans.get(self.chosen)
        if story := self.stories.get(self.chosen):
            self.lines = story.lines

    @on(ListView.Selected)
    def open_row(self, event: ListView.Selected) -> None:
        if isinstance(event.item, TaskRow):
            self.post_message(self.Opened(event.item.row.task))

    def action_open(self, what: TaskKey | Literal["help"]) -> None:
        self.post_message(self.Opened(what))


__all__ = ["HOME_TASKS", "TASK_NAMES", "Claim", "Explanation", "Home", "HomeTask"]
