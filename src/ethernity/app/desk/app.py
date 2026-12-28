"""The desk as an app: its tasks, its look, and how it ends."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from threading import Thread
from time import monotonic
from typing import Literal, NamedTuple

import rich
from rich.traceback import Traceback
from textual import on, work
from textual.app import App, SystemCommand
from textual.binding import Binding
from textual.color import Color
from textual.filter import LineFilter
from textual.message import Message
from textual.reactive import reactive
from textual.screen import Screen

from ethernity.app.desk.backup import Backup
from ethernity.app.desk.commands import desk_commands
from ethernity.app.desk.dialogs import DeskScreen, QuitDialog, ScreensApp, TaskScreen, TooSmall
from ethernity.app.desk.help import Help, keys_of
from ethernity.app.desk.home import TASK_NAMES, Home
from ethernity.app.desk.kit import Kit
from ethernity.app.desk.look import DESK_THEME, OWN_COLOURS, WithoutGround, theme_of
from ethernity.app.desk.open_desk import OpenDesk
from ethernity.app.desk.papers import SeenDesign
from ethernity.app.desk.run_screen import RunScreen
from ethernity.app.desk.settings import Settings, SettingsSaves
from ethernity.app.desk.setup import Setup, SetupEnd
from ethernity.app.desk.updates import LookDialog, UpdateDialog, UpdateNews
from ethernity.app.desktop_session import (
    DesktopShutdownRequested,
    publish_activity,
    request_desktop_quit,
)
from ethernity.core.execution_control import ExecutionControl
from ethernity.security.resource_worker import prepare_disposable_worker_runtime
from ethernity.tasks import palettes
from ethernity.tasks.add_files import AddFilesTaskState
from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.first_setup import FirstSetup, SetupAnswers
from ethernity.tasks.held_work import held_work
from ethernity.tasks.kit import PrintKitTaskState
from ethernity.tasks.models import TaskExecutionResult, TaskIssue
from ethernity.tasks.open_backup import OpenBackup
from ethernity.tasks.rebuild import RebuildTaskState
from ethernity.tasks.replace_recovery_docs import ReplaceRecoveryDocsTaskState
from ethernity.tasks.restore import RestoreTaskState
from ethernity.tasks.run_progress import RunProgress
from ethernity.tasks.saved_defaults import (
    follow_saved_settings,
    load_saved_settings_or_problem,
    state_from_saved_defaults,
)
from ethernity.tasks.settings import SettingsTaskState, themes_folder
from ethernity.tasks.task_types import TaskKey, TaskState
from ethernity.tasks.update_check import Release, UpdateCheck
from ethernity.tasks.update_ways import Installed


class _WantedLook(NamedTuple):
    """What the settings ask for."""

    theme: str
    folder: Path
    see_through: bool


class _FoundLook(NamedTuple):
    """What to show for that. Without a ``palette`` it is the usual look."""

    palette: palettes.Palette | None
    see_through: bool
    problem: str = ""


@dataclass(slots=True)
class TaskModels:
    """What the user has entered so far, one model for each task, in the order Home lists them."""

    backup: BackupTaskState
    restore: RestoreTaskState
    add_files: AddFilesTaskState
    replace_recovery_docs: ReplaceRecoveryDocsTaskState
    rebuild: RebuildTaskState
    kit: PrintKitTaskState
    settings: SettingsTaskState

    @classmethod
    def fresh(cls, settings: SettingsTaskState) -> TaskModels:
        """Start every task from the saved settings."""

        return cls(
            state_from_saved_defaults(BackupTaskState, {}, settings),
            state_from_saved_defaults(RestoreTaskState, {}, settings),
            state_from_saved_defaults(AddFilesTaskState, {}, settings),
            state_from_saved_defaults(ReplaceRecoveryDocsTaskState, {}, settings),
            state_from_saved_defaults(RebuildTaskState, {}, settings),
            state_from_saved_defaults(PrintKitTaskState, {}, settings),
            settings,
        )

    def by_key(self) -> dict[TaskKey, TaskState]:
        return {
            "backup": self.backup,
            "restore": self.restore,
            "add_files": self.add_files,
            "replace_recovery_docs": self.replace_recovery_docs,
            "rebuild": self.rebuild,
            "kit": self.kit,
            "settings": self.settings,
        }

    def with_fresh(self, task: TaskKey) -> TaskModels:
        """The same tasks, but this one as it starts under the saved settings."""

        return replace(self, **{task: self.fresh(self.settings).by_key()[task]})


class DeskApp(ScreensApp):
    """The desk.

    Prepared ``tasks`` bring their own settings, so ``settings_file`` is then not read.
    Offers ``tasks``, ``result``, ``busy``, ``progress`` and ``request_cancel()`` to the terminal,
    desktop and browser shells and to tests. A screen that writes files brackets its worker with
    ``begin_run()`` and ``end_run()``. ``clock`` is for the button there that starts the run.
    Without ``updates`` the app neither looks for new versions nor asks whether it may, and without
    ``setup`` it never shows the first setup. ``terminal`` asks the terminal for its colours. That
    happens here at once, and only when the saved theme is the one that has them.
    """

    class UpdateStep(Message):
        """What to show about new versions. ``wanted`` is whether the app could look for them."""

        def __init__(self, step: Literal["question"] | Release | None, *, wanted: bool) -> None:
            super().__init__()
            self.step = step
            self.wanted = wanted

    TITLE = "ethernity"
    CSS_PATH = [
        Path(__file__).with_name(name)
        for name in (
            "base.tcss",
            "controls.tcss",
            "dialogs.tcss",
            "home.tcss",
            "desk.tcss",
            "run.tcss",
        )
    ]
    BINDINGS = [Binding("ctrl+c", "quit", "Quit", show=False)]

    # Whether the ground is left to the terminal, whose own background then shows.
    see_through: reactive[bool] = reactive(False)

    # Textual puts this class on every screen that another one covers.
    SUSPENDED_SCREEN_CLASS = "-covered"

    def __init__(
        self,
        tasks: TaskModels | None = None,
        *,
        settings_file: Path | None = None,
        clock: Callable[[], float] = monotonic,
        updates: UpdateCheck | None = None,
        setup: FirstSetup | None = None,
        terminal: Callable[[], palettes.Palette | None] | None = None,
    ) -> None:
        # A task runs part of its work in child processes. Without this none of them starts.
        prepare_disposable_worker_runtime()
        super().__init__()
        self.register_theme(DESK_THEME)
        self.theme = DESK_THEME.name
        self._clock = clock

        self._settings_problem: TaskIssue | None = None
        if tasks is None:
            settings, self._settings_problem = load_saved_settings_or_problem(settings_file)
            tasks = TaskModels.fresh(settings)
        self.tasks = tasks
        # With a settings file that can't be read, nobody knows whether to look for new versions.
        self._updates = updates if self._settings_problem is None else None
        self._setup = setup
        self._finding_step = False
        self._asked_to_look = False
        # What was found while the user was elsewhere. It waits for Home.
        self._update_step: Literal["question"] | Release | None = None
        # What the four tasks on an opened backup share. It outlives their screen.
        self.opened_backup = OpenBackup()
        # How the papers of a backup look in the design that was set last. None while unread.
        self._seen_design: SeenDesign | None = None
        # A save of the settings goes on when their screen is left.
        self.settings_saves = SettingsSaves()
        # Where the last look was asked for. Its result leads back there.
        self._asked_from: TaskScreen | None = None
        self.result: TaskExecutionResult | None = None
        # The last report of the run. None until a run has reported something.
        self.progress: RunProgress | None = None
        self._control: ExecutionControl | None = None
        # No run starts from the question about quitting to its answer, nor after a yes.
        self._asking = False
        self._leaving = False

        self._look = self._wanted_look()
        # The terminal can only be asked before the app has started.
        asked = terminal is not None and self._look.theme == palettes.TERMINAL
        self._terminal = terminal() if terminal is not None and asked else None
        self._no_terminal_colours = (
            "This terminal doesn't tell its colours, so this is the usual look."
            if asked
            else "The colours of this terminal show from the next start on."
        )
        # The theme that was told of last, and what is wrong with it.
        self._told = ("", "")
        self._first_look = self._find_look(self._look)
        self._show_look(self._first_look)
        self._usual_animations = self.animation_level
        self._apply_animations()

    # Look

    def get_theme_variable_defaults(self) -> dict[str, str]:
        return OWN_COLOURS

    def get_default_screen(self) -> Screen[None]:
        return Home(self.task_states)

    def on_mount(self) -> None:
        self.screen_change_signal.subscribe(self, self._lock_when_leaving)
        if self.is_web:
            # The browser already turns the distance of a wheel into steps.
            self.scroll_sensitivity_x = self.scroll_sensitivity_y = 1
        if self._settings_problem is not None:
            self.notify(self._settings_problem.message, severity="warning", markup=False)
        self._tell_theme_problem(self._look, self._first_look)
        self._offer_setup()

    def get_line_filters(self) -> Sequence[LineFilter]:
        # Public, although textual/filter.py calls filters internal. See it at each new Textual.
        filters = super().get_line_filters()
        top = self.screen
        if top.is_modal and top.styles.background.a < 1:
            # That dialog leaves the ground out, also of the screen that it lets through.
            return filters
        return [*filters, *self.ground_filters]

    @property
    def ground_filters(self) -> tuple[LineFilter, ...]:
        if not self.see_through or self.is_web:
            return ()
        ground = Color.parse(self.current_theme.background)
        return (WithoutGround((ground.monochrome if self.no_color else ground).rich_color),)

    def _wanted_look(self) -> _WantedLook:
        settings = self.tasks.settings
        see_through = settings.setting_value("ui_see_through") is True
        return _WantedLook(settings.theme, themes_folder(settings.config_path), see_through)

    def _find_look(self, wanted: _WantedLook) -> _FoundLook:
        """Read the colours of a theme. One that can't be used leaves the usual look."""

        try:
            if wanted.theme == palettes.USUAL:
                return _FoundLook(None, wanted.see_through)
            if wanted.theme != palettes.TERMINAL:
                return _FoundLook(palettes.find(wanted.theme, wanted.folder), wanted.see_through)
        except palettes.ThemeError as error:
            return _FoundLook(None, wanted.see_through, str(error))
        # A ground like that of the terminal is best left to the terminal itself.
        if self._terminal is not None:
            return _FoundLook(self._terminal, see_through=True)
        return _FoundLook(None, wanted.see_through, self._no_terminal_colours)

    def _show_look(self, found: _FoundLook) -> None:
        theme = DESK_THEME if found.palette is None else theme_of(found.palette)
        if theme != self.current_theme:
            self.register_theme(theme)
            if self.theme == theme.name:
                # The name is the same, but the colours are not.
                self.mutate_reactive(App.theme)
            else:
                self.theme = theme.name
        self.see_through = found.see_through

    def _tell_theme_problem(self, wanted: _WantedLook, found: _FoundLook) -> None:
        # The background can change while the same theme is still wrong in the same way.
        told, self._told = self._told, (wanted.theme, found.problem)
        if told == self._told:
            return
        # The settings of the browser are those of the terminal, where this theme may work.
        if found.problem and not (self.is_web and wanted.theme == palettes.TERMINAL):
            self.notify(found.problem, severity="warning", markup=False)

    @work(group="look", exclusive=True, description="Read the theme")
    async def _change_look(self, wanted: _WantedLook) -> None:
        found = await asyncio.to_thread(self._find_look, wanted)
        self._show_look(found)
        self._tell_theme_problem(wanted, found)

    def _apply_animations(self) -> None:
        still = self.tasks.settings.setting_value("ui_no_animations") is True
        self.animation_level = "none" if still else self._usual_animations

    # Home

    def task_states(self) -> Mapping[TaskKey, TaskState]:
        """Everything the user has entered, as it is now."""
        return self.tasks.by_key()

    @on(Home.Opened)
    def open_from_home(self, event: Home.Opened) -> None:
        # A second key can arrive before the first one has opened its screen.
        if not isinstance(self.screen, Home):
            return
        match event.what:
            case "backup":
                self.push_screen(Backup(self.task_states))
            case "kit":
                self.push_screen(Kit(self.task_states))
            case "settings":
                if self._settings_problem is not None:
                    # It says what Settings itself says at its top.
                    self.clear_notifications()
                    self._settings_problem = None
                self.push_screen(Settings(self.task_states, self.settings_saves))
            case "help":
                self.push_screen(Help("home", keys_of(self.screen)))
            case task:
                self.push_screen(
                    OpenDesk(self.task_states, self.opened_backup, task, seen=self._seen_design)
                )

    @on(OpenDesk.DesignSeen)
    def keep_design(self, message: OpenDesk.DesignSeen) -> None:
        self._seen_design = message.seen

    # The first setup. It lies on Home, so what waits for Home waits for its end too.

    def _offer_setup(self) -> None:
        settings, setup = self.tasks.settings, self._setup
        if setup is None or not setup.is_due(settings):
            return
        self.push_screen(
            Setup(SetupAnswers.usual_ones(settings), setup.count_pages), self._end_setup
        )

    def _end_setup(self, end: SetupEnd | None) -> None:
        if end == "restore":
            # Home takes this once it is on top again.
            self.post_message(Home.Opened("restore"))
        elif isinstance(end, TaskIssue):
            self.notify(end.message, severity="warning", markup=False)
        elif end is not None:
            self._save_settings(end)

    # What the screens of the tasks ask for. A message can arrive after its screen was left.

    @on(TaskScreen.RunAsked)
    def open_last_look(self, message: TaskScreen.RunAsked) -> None:
        screen = self.screen
        if isinstance(screen, TaskScreen):
            self._asked_from = screen
            self.push_screen(RunScreen(message.job, self, clock=self._clock))

    @on(RunScreen.Left)
    def go_on_after_result(self, message: RunScreen.Left) -> None:
        """Lead back to the task that ran, which knows what comes next."""

        if self._asked_from is not None:
            self._asked_from.go_on_after(message.ending, message.act)

    @on(TaskScreen.HelpAsked)
    @on(RunScreen.HelpAsked)
    def open_help(self) -> None:
        if isinstance(self.screen, TaskScreen | RunScreen):
            self.push_screen(Help("back", keys_of(self.screen)))

    # Settings

    def apply_defaults(self, defaults: SettingsTaskState) -> None:
        """Take over changed settings: what the user has not set follows them."""

        before, tasks = self.tasks.settings, self.tasks
        self.tasks = TaskModels(
            follow_saved_settings(tasks.backup, before, defaults),
            follow_saved_settings(tasks.restore, before, defaults),
            follow_saved_settings(tasks.add_files, before, defaults),
            follow_saved_settings(tasks.replace_recovery_docs, before, defaults),
            follow_saved_settings(tasks.rebuild, before, defaults),
            follow_saved_settings(tasks.kit, before, defaults),
            defaults,
        )
        self._apply_animations()
        if (wanted := self._wanted_look()) != self._look:
            self._look = wanted
            self._change_look(wanted)

    @on(TaskScreen.SettingsChanged)
    def take_settings(self, message: TaskScreen.SettingsChanged) -> None:
        self.apply_defaults(message.settings)
        self._note_saved_answer()
        # The user may be back on Home before the settings are saved.
        if isinstance(self.screen, Home):
            self.screen.read_tasks()

    def _save_settings(self, changed: SettingsTaskState) -> None:
        """Use changed settings from now on, and save them as their own screen does."""

        asked = changed.not_saved_yet()
        self.settings_saves.last = asked
        self.apply_defaults(asked.model_copy(deep=True))
        self.run_worker(
            partial(self.settings_saves.write, self, asked),
            group="save",
            description="Save the settings",
            thread=True,
        )

    # New versions. Nothing about them shows over a task, only on Home.

    @property
    def _looks_for_updates(self) -> bool:
        return self.tasks.settings.setting_value("check_for_updates") is True

    def _note_saved_answer(self) -> None:
        """Once it is saved that the app may look, the question is answered."""

        saved = not self.tasks.settings.save_pending
        if self._updates is not None and self._looks_for_updates and saved:
            self._updates.note_answered()

    @on(Home.Shown)
    def think_of_updates(self) -> None:
        if self._update_step is not None:
            self._show_update_step()
        elif self._updates is not None and not self._finding_step:
            self._finding_step = True
            self._note_saved_answer()
            # The app must be able to close while this waits for the network.
            Thread(
                target=self._find_update_step,
                args=(self._updates, self._looks_for_updates),
                name="new versions",
                daemon=True,
            ).start()

    def _find_update_step(self, updates: UpdateCheck, wanted: bool) -> None:
        step = updates.next_step(wanted=wanted)
        with suppress(RuntimeError):
            # The app may have closed its loop by now.
            self.post_message(self.UpdateStep(step, wanted=wanted))

    @on(UpdateStep)
    def take_update_step(self, message: UpdateStep) -> None:
        self._finding_step = False
        if message.wanted == self._looks_for_updates:
            self._update_step = message.step
            self._show_update_step()
        else:
            # The user changed it meanwhile.
            self.think_of_updates()

    def _show_update_step(self) -> None:
        step, updates = self._update_step, self._updates
        if step is None or updates is None or self._leaving or not isinstance(self.screen, Home):
            return
        self._update_step = None
        if step == "question":
            if not (self._asked_to_look or self._looks_for_updates):
                self._asked_to_look = True
                self.push_screen(LookDialog(), self._take_look_answer)
        elif self._looks_for_updates:
            updates.note_shown()
            way = Installed.here().way_to(step.version)
            skip = partial(updates.skip, step)
            self.push_screen(UpdateDialog(UpdateNews(step, updates.installed, way, skip)))

    def _take_look_answer(self, look: bool | None) -> None:
        if look is None or self._updates is None:
            return
        if not look:
            self._updates.note_answered()
            self.notify("Ethernity stays offline. Settings can change that.")
            return
        changed = self.tasks.settings.stepped("check_for_updates", 1)
        if isinstance(changed, TaskIssue):
            self.notify(changed.message, severity="warning", markup=False)
            return
        self._save_settings(changed)
        self.notify("Ethernity looks once a day. Settings can change that.")
        self.think_of_updates()

    # Running a task

    @property
    def busy(self) -> bool:
        """Whether a task is writing files, or still cleaning up after it was stopped."""
        return self._control is not None

    def begin_run(self) -> ExecutionControl | None:
        """Claim the one run at a time. None during another one, and while the user quits."""

        if self.busy or self._asking or self._leaving:
            return None
        self._control = ExecutionControl()
        self.result = None
        self.progress = None
        self.add_class("-busy")
        publish_activity(self, running=True)
        return self._control

    @on(RunScreen.Progressed)
    def note_progress(self, message: RunScreen.Progressed) -> None:
        self.progress = message.progress

    @on(RunScreen.Ended)
    def empty_finished_task(self, message: RunScreen.Ended) -> None:
        """Forget what the user entered for a task that is over. Quitting then loses nothing."""

        if message.ending.task_is_over:
            self.tasks = self.tasks.with_fresh(message.task)

    def end_run(self, result: TaskExecutionResult | None) -> None:
        """Say that the run has ended and cleaned up. ``result`` is None when it was stopped.

        Call it on the thread of the app, not from the worker.
        """

        self._control = None
        self.result = result
        self.remove_class("-busy")
        publish_activity(self, running=False)
        if self._leaving:
            self.exit()

    def request_cancel(self) -> bool:
        """Stop the run if it can still be undone. The files are cleaned up before it ends."""

        return self._control is not None and self._control.request_cancel()

    # Leaving

    async def action_quit(self) -> None:
        """Quit, but not during a run, and not without asking when something would be lost."""

        if self._control is not None:
            if self._control.cancel_requested:
                self.notify("Still stopping. You can quit when that is done.", severity="warning")
            else:
                self.notify("Files are being written. Quit when that is done.", severity="warning")
        elif self._asking:
            # ctrl+q also arrives while the question is already there.
            return
        elif losses := self._losses():
            self._asking = True
            self.push_screen(QuitDialog(losses), self._quit_if)
        else:
            self._quit_if(True)

    def _losses(self) -> list[tuple[str, str]]:
        """What quitting would lose: where it is, and what."""

        held = held_work(self.task_states(), self.tasks.settings)
        losses = [(TASK_NAMES[work.task], work.words) for work in held]
        if isinstance(self.screen, DeskScreen | TooSmall) and self.screen.just_typed:
            losses.append(("Just typed", self.screen.just_typed))
        if isinstance(self.screen, DeskScreen) and self.screen.just_changed:
            losses.append(("Just now", self.screen.just_changed))
        return losses

    def _quit_if(self, sure: bool | None) -> None:
        self._asking = False
        if not sure:
            return
        # The app goes on for a moment, and a press of a button can still be on its way.
        self._leaving = True
        # In the desktop app the launcher ends every window, and tells this one to close.
        if not request_desktop_quit(self):
            self.exit()

    def on_desktop_shutdown_requested(self, event: DesktopShutdownRequested) -> None:
        self._leaving = True
        # Also when an earlier request without cancel_write is still waiting for the run.
        if event.cancel_write:
            self.request_cancel()
        if self.busy:
            self._lock_when_leaving(self.screen)
        else:
            self.exit()

    def _lock_when_leaving(self, screen: Screen[object]) -> None:
        """Take no more work, neither here nor on a screen that comes to the top later."""
        if self._leaving:
            screen.disabled = True

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if self._leaving:
            return False
        if action == "command_palette" and (self.busy or isinstance(self.screen, TooSmall)):
            return False
        return super().check_action(action, parameters)

    def get_system_commands(self, screen: Screen[object]) -> Iterable[SystemCommand]:
        return desk_commands(self, screen)

    def _fatal_error(self) -> None:
        """Report an unhandled error without the values of local variables.

        Textual's own report shows them, and they can hold a passphrase.
        """
        self.bell()
        self.panic(Traceback(show_locals=False, width=None, suppress=[rich]))


__all__ = ["DeskApp", "TaskModels"]
