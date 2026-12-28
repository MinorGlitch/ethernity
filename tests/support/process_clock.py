"""An exact process clock and a whole sleep for Textual's wait for an idle app, on Windows.

A test that pauses sleeps for a moment and goes on when the app used next to no processor time
meanwhile. On Windows both halves of that were off, and the test read a screen that was not
finished.

Windows counts processor time in steps of about 16 ms, so the app mostly seemed to have used none.
It also counts the processor cycles of a process, exactly. The clock here is made of those.

The clock of asyncio has the same steps on Windows before Python 3.13, and a sleep ends as soon as
it is within one step of its end. A sleep of 20 ms could end at once, before the timer that draws
the screen came. The sleep here is slept in a thread, where it lasts as long as it says.
"""

from __future__ import annotations

import asyncio
import ctypes
import sys
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

import textual._wait as textual_wait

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


__all__ = ["CycleClock", "cost_of_a_sleep", "use_an_exact_process_clock", "whole_sleep"]
