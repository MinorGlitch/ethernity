"""How long a test waits, and a pause that ends when the app is calm, however busy the machine is.

Textual ends a pause when the process used next to no processor time for 20 ms. Where every core
is taken, the app is kept from the processor for longer than that with work still to do. The
pause then ended early and the test read a screen that was not finished, and which test met
that changed from run to run.

Here a pause also waits until the app handled no message for those 20 ms, has none waiting, and
is not in the middle of building or laying out a part of the screen. A machine that keeps the app
waiting keeps its messages waiting too, so they are still seen.

Textual's pause ends by drawing the screen. What a part of the screen asked to do after that, such
as writing its line of keys anew, only starts then. Here the pause goes on until a drawing sets
nothing more going.

What a thread works out is not waited for: tests hold such work back on purpose. A test waits for
its outcome instead.

On Windows both halves of Textual's wait were off. It counts processor time in steps of about
16 ms, so the app mostly seemed to have used none. It also counts the processor cycles of a
process, exactly, and the clock here is made of those. The clock of asyncio has the same steps
there before Python 3.13, and a sleep ends as soon as it is within one step of its end. A sleep of
20 ms could end at once, before the timer that draws the screen came. The sleep here is slept in a
thread, where it lasts as long as it says.

``conftest.py`` imports this before it sets the folders of the run, so it imports nothing of
``ethernity``.
"""

from __future__ import annotations

import asyncio
import ctypes
import sys
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import perf_counter

import textual._wait as textual_wait
import textual.app
import textual.pilot
from textual import events, messages
from textual._context import active_app, message_hook
from textual.app import App
from textual.message import Message
from textual.message_pump import MessagePump
from textual.pilot import Pilot

# Seconds of work that the speed of the processor is measured on, and how often. Another process
# can take the processor in the middle of one, so the fastest of them counts.
_MEASURED, _TIMES = 0.01, 5


class CycleClock:
    """The processor time of this process in seconds, from the cycles Windows counted for it."""

    def __init__(self) -> None:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetCurrentProcess.restype = ctypes.c_void_p
        kernel.QueryProcessCycleTime.restype = ctypes.c_int
        kernel.QueryProcessCycleTime.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_ulonglong),
        ]
        # The library is kept with the function that is called in it.
        self._kernel, self._ask = kernel, kernel.QueryProcessCycleTime
        self._process = kernel.GetCurrentProcess()
        self._in_a_second = max(self._speed() for _ in range(_TIMES))
        if self._in_a_second <= 0:
            raise OSError("Windows counted no processor cycles for this process")

    def cycles(self) -> int:
        counted = ctypes.c_ulonglong()
        if not self._ask(self._process, ctypes.byref(counted)):
            raise ctypes.WinError(ctypes.get_last_error())
        return counted.value

    def _speed(self) -> float:
        """Cycles in a second, from a short while of nothing but work."""
        before, started = self.cycles(), time.perf_counter()
        while (spent := time.perf_counter() - started) < _MEASURED:
            pass
        return (self.cycles() - before) / spent

    def seconds(self) -> float:
        return self.cycles() / self._in_a_second

    @property
    def cycles_in_a_second(self) -> float:
        return self._in_a_second


# Threads of their own, so that a sleep never waits behind work that a test holds back.
_SLEEPERS = ThreadPoolExecutor(max_workers=2, thread_name_prefix="test-sleep")


async def whole_sleep(seconds: float) -> None:
    """Sleep as long as it says, while the app goes on. The sleep of a thread is exact."""
    await asyncio.get_running_loop().run_in_executor(_SLEEPERS, time.sleep, seconds)


def cost_of_a_sleep(clock: Callable[[], float]) -> float:
    """The processor time in seconds that one whole sleep takes by itself, the middle of five.

    The wait counts it as work of the app. Near Textual's limit for an idle app, no pause would end
    before its longest time.
    """

    async def one() -> float:
        before = clock()
        await whole_sleep(textual_wait.SLEEP_GRANULARITY)
        return clock() - before

    async def five() -> list[float]:
        return sorted([await one() for _ in range(5)])

    return asyncio.run(five())[2]


def use_an_exact_process_clock() -> str:
    """Let Textual wait with a clock and a sleep that are exact on Windows. Elsewhere its own are.

    It says which clock the tests have, for the head of the report. Where Windows does not give
    the exact one the tests keep Textual's, since a run with a coarse clock tells more than none.
    """
    if sys.platform != "win32":
        return ""
    assert hasattr(textual_wait, "process_time"), "Textual reads another clock now"
    assert hasattr(textual_wait, "sleep"), "Textual sleeps another way now"
    # By name, since the sleep of asyncio can also give a result back and this one can not.
    setattr(textual_wait, "sleep", whole_sleep)  # noqa: B010
    try:
        clock = CycleClock()
    except (OSError, AttributeError) as error:
        return f"process clock: Textual's own, Windows refused the exact one: {error!r}"
    textual_wait.process_time = clock.seconds
    cost, limit = cost_of_a_sleep(clock.seconds) * 1000, textual_wait.SLEEP_IDLE * 1000
    return (
        f"process clock: processor cycles, {clock.cycles_in_a_second:.3g} in a second; "
        f"a sleep costs {cost:.2f} ms of them, idle is below {limit:.0f} ms"
    )


# Turns of the event loop after the sleep, for messages that were on their way when it ended.
_TURNS = 3
# Seconds after which a pause ends whatever the app does, as in Textual.
_LONGEST = 1.0
# No work of the app: the tick of a clock, a part that has nothing left to do, and the wish to be
# drawn again, which the pause grants at its end.
_NO_WORK = (events.Timer, events.Idle, messages.Update)


class Handled:
    """How many messages the app of the test has handled."""

    def __init__(self) -> None:
        self.count = 0

    def note(self, message: Message) -> None:
        """Count a message. For the hook that an app under test is run with."""
        if not isinstance(message, _NO_WORK):
            self.count += 1


HANDLED = Handled()


class Waits:
    """How many waits for a calm app there were, and how many gave up at their longest time.

    A wait that gives up ends with the app still at work, as Textual's does. Many of them say
    that the machine is too slow for the tests, which a single failed test does not.
    """

    def __init__(self) -> None:
        self.all = 0
        self.given_up = 0

    def add(self, others: tuple[int, int]) -> None:
        self.all += others[0]
        self.given_up += others[1]

    @property
    def counted(self) -> tuple[int, int]:
        return self.all, self.given_up


WAITS = Waits()


def hear_every_message(hook: Callable[[Message], None]) -> None:
    """Let the hook of an app also hear the screens that the test itself opens.

    Textual gives the hook to what the app starts. A screen that a test pushes is started by the
    test, and it and its parts would go unheard.
    """
    message_hook.set(hook)


async def wait_until_calm(
    min_sleep: float = textual_wait.SLEEP_GRANULARITY, max_sleep: float = _LONGEST
) -> None:
    """Textual's wait for an idle app, which also asks that no message was handled meanwhile."""
    start = perf_counter()
    WAITS.all += 1
    while True:
        handled, worked = HANDLED.count, textual_wait.process_time()
        await textual_wait.sleep(textual_wait.SLEEP_GRANULARITY)
        await _turns()
        worked = textual_wait.process_time() - worked
        waited = perf_counter() - start

        if waited >= max_sleep:
            WAITS.given_up += 1
            break
        idle = worked < textual_wait.SLEEP_IDLE and HANDLED.count == handled
        if waited > min_sleep and idle and not _has_work_waiting(active_app.get(None)):
            break


def _has_work_waiting(app: App[object] | None) -> bool:
    """Whether a part of the screen is being built anew, or a message waits to be handled."""
    # An app that closes leaves its last batch open for good.
    if app is None or app._exit or app._closed:
        return False
    if app._batch_count:
        return True
    stack = app.screen_stack
    screen = stack[-1] if stack else None
    if screen is not None and (
        screen._callbacks or screen._layout_required or screen._recompose_required
    ):
        return True
    return any(_has_a_message(pump) for pump in (app, *app._registry))


def _has_a_message(pump: MessagePump) -> bool:
    # A message that was taken out to look at it is waiting too.
    waiting = pump._message_queue.qsize() or pump._pending_message is not None
    return bool(waiting or pump._next_callbacks)


async def _turns() -> None:
    for _ in range(_TURNS):
        await asyncio.sleep(0)


_PAUSE = Pilot.pause


async def pause_until_drawn(pilot: Pilot[object], delay: float | None = None) -> None:
    """Textual's pause, again and again until drawing the screen sets nothing more going."""
    if delay is not None:
        await _PAUSE(pilot, delay)
        return
    start = perf_counter()
    while True:
        await pilot._wait_for_screen()
        await wait_until_calm(0)
        screen = pilot.app.screen
        # What parts of the screen asked to do after the next drawing. It starts with this one.
        asked, handled = bool(screen._callbacks), HANDLED.count
        screen._on_timer_update()
        await _turns()
        set_going = asked or HANDLED.count != handled or _has_work_waiting(pilot.app)
        if not set_going:
            break
        if perf_counter() - start >= _LONGEST:
            WAITS.given_up += 1
            break


def pause_until_calm() -> None:
    """Let every pause and every press of a test wait with the rules above."""
    for module in (textual.app, textual.pilot):
        assert hasattr(module, "wait_for_idle"), "Textual waits another way now"
        setattr(module, "wait_for_idle", wait_until_calm)  # noqa: B010
    setattr(Pilot, "pause", pause_until_drawn)  # noqa: B010


# Seconds a test waits for an outcome before it fails. A passing test never waits this long. On a
# machine with every core taken, opening one screen took nine seconds, so ten was too few.
PATIENCE = 60
# Seconds that work a test holds back waits to be let go. The driver gives up before that, so held
# work never goes on by itself in the middle of a slow test.
HOLD = 2 * PATIENCE


def wait_for_the_test(go_on: Event, what: str) -> None:
    """Hold work back until the test lets it go on. Work that nobody lets go is the test's fault."""
    if not go_on.wait(HOLD):
        raise AssertionError(f"The test never let {what} go on.")


__all__ = [
    "CycleClock",
    "HANDLED",
    "HOLD",
    "Handled",
    "PATIENCE",
    "WAITS",
    "Waits",
    "cost_of_a_sleep",
    "hear_every_message",
    "pause_until_calm",
    "use_an_exact_process_clock",
    "wait_for_the_test",
    "wait_until_calm",
    "whole_sleep",
]
