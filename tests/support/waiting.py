"""Bounded waits for controlled workers and the Windows pilot clock workaround."""

from __future__ import annotations

import asyncio
import ctypes
import sys
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from functools import cache
from threading import Event
from unittest.mock import patch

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


@cache
def _windows_clock() -> CycleClock | None:
    try:
        return CycleClock()
    except (OSError, AttributeError):
        return None


@contextmanager
def pilot_clock() -> Iterator[None]:
    """On older Windows, both the event loop and CPU clock can round away a short pause."""
    if sys.platform != "win32":
        yield
        return

    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="test-sleep") as sleeper:

        async def whole_sleep(seconds: float) -> None:
            await asyncio.get_running_loop().run_in_executor(sleeper, time.sleep, seconds)

        with ExitStack() as stack:
            stack.enter_context(patch.object(textual_wait, "sleep", whole_sleep))
            if clock := _windows_clock():
                stack.enter_context(patch.object(textual_wait, "process_time", clock.seconds))
            yield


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
