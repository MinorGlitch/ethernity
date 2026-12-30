"""Dialogs of the desk, and the message for a window that is too small."""

from __future__ import annotations

from collections.abc import Callable, Generator, Iterable, Sequence
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import Literal, TypeVar

from textual import events, on
from textual.app import App, ComposeResult
from textual.await_complete import AwaitComplete
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.content import Content
from textual.filter import LineFilter
from textual.geometry import Size
from textual.message import Message
from textual.reactive import reactive
from textual.screen import ModalScreen, Screen
from textual.signal import Signal
from textual.widget import Widget
from textual.widgets import Button, Input, Label, Static

from ethernity.app.desk.execution.endings import StoryAct
from ethernity.app.desk.execution.job import RunJob
from ethernity.app.desk.execution.outcome import RunEnding
from ethernity.app.desk.shown_text import shown_lines, shown_text
from ethernity.app.desk.task_types import TaskModels
from ethernity.app.desk.widgets.choices import ChoiceRow
from ethernity.app.desk.widgets.controls import DetailedValueList, ValueRow
from ethernity.app.desk.widgets.key_row import KeyRow
from ethernity.jobs.backup.request import passphrase_problem
from ethernity.jobs.shared.issues import TaskIssue

_Answer = TypeVar("_Answer")
_Asked = TypeVar("_Asked")

_CHOOSE = Binding.Group("choose", compact=True)

# For entry fields, which draw their text as it is: no code in it can reach the terminal.
NO_CODES = r"[^\x00-\x1f\x7f-\x9f]*"

# The three columns of a task need this much room.
SMALLEST_WINDOW = Size(116, 34)


def _is_too_small(window: Size) -> bool:
    return window.width < SMALLEST_WINDOW.width or window.height < SMALLEST_WINDOW.height


class TooSmall(ModalScreen[None]):
    """Cover everything until the window is large enough.

    As a dialog it keeps keys and clicks away from what is below, and Textual gives the focus
    back when it closes. A dialog or a running task below is not disturbed: when that closes
    itself meanwhile, it does so once the window is large again.

    While a task writes, ctrl+c does not quit. dialogs.tcss then shows the other last line.
    ``just_typed`` is that of the screen it covers.
    """

    # As on DeskScreen: each change of the window writes the lines in here anew.
    ALLOW_SELECT = False
    BINDINGS = [Binding("ctrl+c", "app.quit", "Quit", show=False)]

    window: reactive[Size] = reactive(Size(0, 0), recompose=True)

    def __init__(self, window: Size, just_typed: str = "") -> None:
        super().__init__()
        self.just_typed = just_typed
        self.set_reactive(TooSmall.window, window)

    def compose(self) -> ComposeResult:
        yield Label("Make the window larger", classes="what-to-do")
        yield Label(
            f"{self.window.width} x {self.window.height} now, "
            f"{SMALLEST_WINDOW.width} x {SMALLEST_WINDOW.height} needed",
            classes="sizes",
        )
        yield Label("Nothing is lost. ctrl+c quits.", classes="note while-idle")
        yield Label("Nothing is lost. You can quit when the task ends.", classes="note while-busy")

    def on_resize(self, event: events.Resize) -> None:
        self.window = event.size
        self._close_when_large_enough()

    def on_screen_resume(self) -> None:
        # The window may have grown while another screen lay on top of this one.
        self._close_when_large_enough()

    def _close_when_large_enough(self) -> None:
        # dismiss() closes whichever screen is on top, so only close when that is this one.
        if self.is_active and not _is_too_small(self.app.size):
            self.dismiss()


class ScreensApp(App[None]):
    """An app that also draws what changes on a screen while a dialog covers it.

    A widget that writes its lines anew holds all drawing back for that time, on every screen.
    Textual then goes on with the screens that something else happens on. On the one behind a
    dialog that can be nothing for long, and what had changed there stayed out of sight.
    """

    def __init__(self) -> None:
        super().__init__()
        self.drawing_goes_on: Signal[None] = Signal(self, "drawing goes on")

    @property
    def ground_filters(self) -> tuple[LineFilter, ...]:
        """What leaves the ground to the terminal, while the user wants to see through it."""

        return ()

    @contextmanager
    def batch_update(self) -> Generator[None, None, None]:
        try:
            with super().batch_update():
                yield
        finally:
            self.drawing_goes_on.publish(None)


class DeskScreen(Screen[_Answer]):
    """A full screen of the desk. It asks for a larger window when it does not fit."""

    # Textual fails when a press of the mouse selects text in a widget that was just removed.
    ALLOW_SELECT = False

    def __init__(
        self, name: str | None = None, id: str | None = None, classes: str | None = None
    ) -> None:
        super().__init__(name, id, classes)
        self._late_answer: tuple[_Answer | None] | None = None

    @property
    def just_typed(self) -> str:
        """What the user typed in here that no task has yet, such as "a passphrase".

        The question before quitting names it, so these are words for it and never the text itself.
        Nothing is asked when it is empty.
        """

        return ""

    @property
    def just_changed(self) -> str:
        """What the user changed in here a moment ago that is still being stored, in a few words.

        The question before quitting names it too, and nothing is asked when it is empty.
        """

        return ""

    def dismiss(self, result: _Answer | None = None) -> AwaitComplete:
        """Close this screen with an answer, at once or as soon as it is on top.

        A background job can end while the message for a small window, or another dialog, covers
        its screen. Textual would then close what is on top instead. The first answer counts.
        """

        if self.is_active:
            return super().dismiss(result)
        if self._late_answer is None:
            self._late_answer = (result,)
        return AwaitComplete.nothing()

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        """Refuse the keys of this screen while it is disabled, as it is when the app is leaving.

        Textual then stops only typing and clicks. A screen with rules of its own for its keys
        asks this one too.
        """

        return not self.disabled and super().check_action(action, parameters)

    def watch_disabled(self, disabled: bool) -> None:
        super().watch_disabled(disabled)
        if disabled:
            # Otherwise the keys of the list or button with the focus go on working.
            self.set_focus(None)

    def ask(
        self, dialog: DeskDialog[_Asked], take: Callable[[_Asked | None], None] | None = None
    ) -> None:
        """Open a dialog. A second key can arrive before the first one has opened its own."""

        if self.is_active:
            self.app.push_screen(dialog, take)

    def tell(self, words: str) -> None:
        """Say in a notice what can't be done."""

        self.notify(shown_text(words), severity="warning", markup=False)

    def on_mount(self) -> None:
        if isinstance(self.app, ScreensApp):
            self.app.drawing_goes_on.subscribe(self, self._draw_what_waits, immediate=True)

    def _draw_what_waits(self, _: None) -> None:
        # A screen draws when it is idle. One with nothing to draw does nothing then.
        self.check_idle()

    def on_resize(self) -> None:
        self._ask_for_room()

    def on_screen_resume(self) -> None:
        if self._late_answer is not None and self.is_active:
            super().dismiss(self._late_answer[0])
            return
        # A line of keys that was made anew under a dialog has the keys of that dialog.
        self.refresh_bindings()
        self._ask_for_room()

    def _ask_for_room(self) -> None:
        window, top = self.app.size, self.app.screen
        # The question before quitting fits in a small window, and must stay on top there.
        if _is_too_small(window) and not isinstance(top, TooSmall | QuitDialog):
            typed = top.just_typed if isinstance(top, DeskScreen) else ""
            self.app.push_screen(TooSmall(window, typed))


class TaskScreen(DeskScreen[None]):
    """A screen that the app opens from Home: one task, a few that belong together, or the settings.

    The messages are what it asks of the app. Any widget on it can post them, and the app takes
    them only while this screen is on top. ``go_on_after`` is what the app tells it.

    Read requests from ``tasks`` when needed. The app replaces them after a save or a run.
    """

    class RunAsked(Message):
        """The task can run. The app opens the last look at ``job``, and the run after it."""

        def __init__(self, screen: TaskScreen, job: RunJob) -> None:
            super().__init__()
            self.screen = screen
            self.job = job

    class HelpAsked(Message):
        """The user wants the help. It opens over this screen."""

    def __init__(self, tasks: TaskModels) -> None:
        super().__init__()
        self.tasks = tasks

    def action_help(self) -> None:
        self.post_message(TaskScreen.HelpAsked())

    def go_on_after(self, ending: RunEnding, act: StoryAct | None) -> None:
        """Go on after a run, which has closed its own screen.

        ``act`` is what the user chose there. None means that the task is over, and this goes back
        to Home. A task whose results lead to one of its choices opens that choice here, and one
        whose results lead to another task opens that one. When ``ending.task_is_over`` the app has
        already emptied the task that ran, also when there is an ``act``.
        """

        if act is None:
            self.dismiss()


class ReviewRequest:
    """One press can wait for edits, counts and disk checks, and open at most one review.

    The screen can resume after an unrelated dialog. In that case the press still waits.
    A completion that arrives after cancellation must never reopen the review.
    """

    def __init__(self) -> None:
        self._state: Literal["idle", "pending", "submitted"] = "idle"

    def ask(self) -> bool:
        if self._state != "idle":
            return False
        self._state = "pending"
        return True

    @property
    def pending(self) -> bool:
        return self._state == "pending"

    def cancel(self) -> None:
        self._state = "idle"

    def submit(self, owner: Widget, job: RunJob) -> None:
        if not self.pending or not owner.is_attached:
            return
        screen = owner.screen
        if isinstance(screen, TaskScreen) and screen.is_active:
            self._state = "submitted"
            owner.post_message(TaskScreen.RunAsked(screen, job))

    def resume(self) -> bool:
        if self._state != "submitted":
            return False
        self._state = "idle"
        return True


class Masthead(Horizontal):
    """The first line of a screen: the app, and where in it the user is."""

    here: reactive[str] = reactive("", recompose=True)

    def __init__(self, here: str = "") -> None:
        super().__init__(classes="masthead")
        self.set_reactive(Masthead.here, here)

    def compose(self) -> ComposeResult:
        yield Label("∞", classes="mark")
        yield Label("ethernity", classes="product")
        yield Label("›", classes="step")
        yield Label(self.here, markup=False)


class DeskDialog(ModalScreen[_Answer], DeskScreen[_Answer]):
    """A dialog of the desk. It asks for room and closes the way a full screen does.

    A dialog ends the search for a key, so the app's own ctrl+c is named here again.
    """

    BINDINGS = [Binding("ctrl+c", "app.quit", "Quit", show=False)]

    def get_line_filters(self) -> Sequence[LineFilter]:
        # What it lets through is darkened first, so only the dialog on top can find the ground.
        filters = super().get_line_filters()
        if isinstance(self.app, ScreensApp) and self.app.screen is self:
            return [*filters, *self.app.ground_filters]
        return filters


class AnswerButton(Button, inherit_bindings=False):
    """One of the two answers of a question."""

    BINDINGS = [
        Binding("left", "screen.focus('#no')", "no", group=_CHOOSE),
        Binding("right", "screen.focus('#yes')", "yes", group=_CHOOSE),
        Binding("enter", "press", "go", key_display="enter"),
    ]


class Confirm(DeskDialog[bool]):
    """A question before something that can't be undone. The harmless answer is selected.

    It closes with True only when the user chooses ``yes``. What is between the question and the
    answers scrolls when it does not fit.
    """

    # The harmless answer comes first.
    AUTO_FOCUS = "AnswerButton"
    BINDINGS = [Binding("escape", "dismiss(False)", "back", key_display="esc")]

    def __init__(self, question: str, reason: str, *, yes: str, no: str) -> None:
        super().__init__()
        self.question = question
        self.reason = reason
        self.yes = yes
        self.no = no

    def compose(self) -> ComposeResult:
        # The answers keep the focus. Up and down still scroll, because they are inside.
        with VerticalScroll(classes="box question", can_focus=False):
            yield Label(shown_text(self.question), classes="ask", markup=False)
            yield Label(shown_lines(self.reason), classes="reason", markup=False)
            yield from self.compose_details()
            with Vertical(classes="decision"):
                with Horizontal(classes="answers"):
                    yield AnswerButton(Content(shown_text(self.no)), id="no")
                    yield AnswerButton(Content(shown_text(self.yes)), id="yes")
                yield KeyRow()

    def compose_details(self) -> ComposeResult:
        """What stands between the reason and the answers. Nothing, unless a subclass has some."""
        yield from ()

    @on(Button.Pressed)
    def answer(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "yes")


class QuitDialog(Confirm):
    """Ask before quitting, and name what would be lost.

    ``losses`` has the name of each task and what it holds. A window that is too small shows this
    dialog too, or there would be no way to quit in one. The question, the first loss and both
    answers are in view from 20 columns and 4 lines on.
    """

    BINDINGS = [Binding("escape", "dismiss(False)", "stay", key_display="esc")]
    HORIZONTAL_BREAKPOINTS = [(0, "-narrow"), (60, "-usual")]
    VERTICAL_BREAKPOINTS = [(0, "-low"), (20, "-high")]

    def __init__(self, losses: Iterable[tuple[str, str]]) -> None:
        super().__init__(
            "Quit and lose this?",
            "Nothing here has been printed or saved yet.",
            yes="Quit",
            no="Stay",
        )
        self.losses = tuple(losses)

    def compose_details(self) -> ComposeResult:
        with Vertical(classes="losses"):
            for name, words in self.losses:
                with Horizontal(classes="loss"):
                    yield Label(shown_text(name), classes="name", markup=False)
                    yield Label(shown_text(words), classes="words", markup=False)


class OptionsDialog(DeskDialog[None]):
    """The choices of a task that few people need.

    A choice changes at once, so closing the dialog keeps what is on screen. ``rows`` gives the
    choices as they are now, and is asked again after every change. ``step`` changes the one with
    that key to the value after it (1) or before it (-1). For a choice that is picked, ``ask``
    makes the dialog and ``store`` takes its answer; leaving that dialog stores nothing. What the
    task refuses is told in a notice.
    """

    AUTO_FOCUS = "DetailedValueList"
    BINDINGS = [Binding("escape", "dismiss", "close", key_display="esc")]

    rows: reactive[tuple[ChoiceRow | str, ...]] = reactive(())

    def __init__(
        self,
        question: str,
        note: str = "",
        *,
        rows: Callable[[], tuple[ChoiceRow | str, ...]],
        step: Callable[[str, int], TaskIssue | None],
        ask: Callable[[str], DeskDialog[tuple[Path, ...]]] | None = None,
        store: Callable[[str, tuple[Path, ...]], TaskIssue | None] | None = None,
    ) -> None:
        super().__init__()
        self.question = question
        self.note = note
        self._read_rows = rows
        self._step = step
        self._make_dialog = ask
        self._store = store
        self.set_reactive(OptionsDialog.rows, rows())

    def compose(self) -> ComposeResult:
        with Vertical(classes="box"):
            with Horizontal(classes="head"):
                yield Label(shown_text(self.question), classes="ask", markup=False)
                yield Label(shown_text(self.note), classes="note", markup=False)
            yield DetailedValueList().data_bind(OptionsDialog.rows)
            yield KeyRow()

    @on(ValueRow.Changed)
    def change(self, event: ValueRow.Changed) -> None:
        self._show_outcome(self._step(event.choice.key, event.step))

    @on(ValueRow.Picked)
    def pick(self, event: ValueRow.Picked) -> None:
        if self._make_dialog is not None:
            key = event.choice.key
            self.ask(self._make_dialog(key), partial(self._picked, key))

    def _picked(self, key: str, paths: tuple[Path, ...] | None) -> None:
        if paths is not None and self._store is not None:
            self._show_outcome(self._store(key, paths))

    def _show_outcome(self, issue: TaskIssue | None) -> None:
        self.rows = self._read_rows()
        if issue is not None:
            self.tell(issue.message)


class _WithoutValue(Message):
    """A message of a field that does not say in its repr what was typed.

    Textual writes the repr of every message to its log, when it has one.
    """

    def __repr__(self) -> str:
        return f"{type(self).__name__}()"


class PassphraseInput(Input):
    """A field that shows dots. What is hidden can't be copied, and nothing is lost in a paste."""

    class Changed(_WithoutValue, Input.Changed, namespace="input"): ...

    class Submitted(_WithoutValue, Input.Submitted, namespace="input"): ...

    class Blurred(_WithoutValue, Input.Blurred, namespace="input"): ...

    BINDINGS = [
        Binding("enter", "submit", "go on", key_display="enter"),
        Binding("ctrl+r", "screen.show_typed(True)", "show what you typed", key_display="ctrl+r"),
        Binding("ctrl+r", "screen.show_typed(False)", "hide it", key_display="ctrl+r"),
    ]

    def __init__(self, placeholder: str) -> None:
        super().__init__(placeholder=placeholder, password=True, restrict=NO_CODES)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action in ("copy", "cut") and self.password:
            return False
        return super().check_action(action, parameters)

    def on_paste(self, event: events.Paste) -> None:
        # The stock field would take the first line and drop the others without a word.
        if len(event.text.splitlines()) > 1:
            event.prevent_default()
            event.stop()
            self.notify("This is more than one line. A passphrase is one.", severity="warning")

    def restricted(self) -> None:
        self.notify("There is a character in it that can't be typed.", severity="warning")


class PassphraseDialog(DeskDialog[str]):
    """Ask for a passphrase, and close with it, or with None.

    With ``twice`` it is typed a second time, for one that will lock something. The passphrase is
    nowhere but in the fields and in the answer: what the fields tell while the user types has it
    too, and goes no further than this dialog.
    """

    AUTO_FOCUS = "PassphraseInput"
    BINDINGS = [Binding("escape", "dismiss(None)", "close", key_display="esc")]

    shown: reactive[bool] = reactive(False, bindings=True)
    refusal: reactive[str] = reactive("")

    def __init__(self, question: str, reason: str, *, twice: bool = True) -> None:
        super().__init__()
        self.question = question
        self.reason = reason
        self._first = PassphraseInput("Passphrase")
        self._again = PassphraseInput("The same once more") if twice else None

    @property
    def just_typed(self) -> str:
        fields = (self._first, self._again)
        return "a passphrase" if any(field is not None and field.value for field in fields) else ""

    def compose(self) -> ComposeResult:
        with Vertical(classes="box"):
            yield Label(shown_text(self.question), classes="ask", markup=False)
            yield Label(shown_lines(self.reason), classes="reason", markup=False)
            yield self._first
            if self._again is not None:
                yield self._again
            yield RefusalLine().data_bind(words=PassphraseDialog.refusal)
            yield KeyRow()

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "show_typed" and parameters == (self.shown,):
            return False
        return super().check_action(action, parameters)

    def action_show_typed(self, shown: bool) -> None:
        self.shown = shown

    def watch_shown(self) -> None:
        self._first.password = not self.shown
        if self._again is not None:
            self._again.password = not self.shown

    @on(Input.Changed)
    def forget_refusal(self, event: Input.Changed) -> None:
        event.stop()
        self.refusal = ""

    @on(Input.Blurred)
    def keep_to_itself(self, event: Input.Blurred) -> None:
        event.stop()

    @on(Input.Submitted)
    def go_on(self, event: Input.Submitted) -> None:
        event.stop()
        problem = passphrase_problem(self._first.value)
        if problem is not None:
            self.refusal = problem
            self._first.focus()
        elif self._again is None:
            self.dismiss(self._first.value)
        elif event.input is self._first:
            self._again.focus()
        elif self._again.value != self._first.value:
            self.refusal = "The two are not the same."
        else:
            self.dismiss(self._first.value)


class RefusalLine(Static):
    """Why the dialog doesn't go on. The line is always there, so that nothing moves."""

    words: reactive[str] = reactive("")

    def render(self) -> Content:
        return Content(shown_text(self.words))


class ErrorDetail(DeskDialog[None]):
    """The whole text of an error, as it came, to read or to copy."""

    AUTO_FOCUS = "VerticalScroll"
    BINDINGS = [
        Binding("c", "copy_all", "copy"),
        Binding("escape", "dismiss", "close", key_display="esc"),
    ]

    def __init__(self, detail: str) -> None:
        super().__init__()
        self.detail = shown_lines(detail)

    def compose(self) -> ComposeResult:
        with Vertical(classes="box"):
            yield Label("What the error says", classes="ask")
            with VerticalScroll():
                yield Label(self.detail, markup=False)
            yield KeyRow()

    def action_copy_all(self) -> None:
        self.app.copy_to_clipboard(self.detail)
        # Whether the terminal took it is not known.
        self.notify("Sent to the clipboard.")
