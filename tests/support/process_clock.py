"""An exact process clock for Textual's wait for an idle app, on Windows.

A test that pauses waits until the app has used next to no processor time for a moment. Windows
counts that time in steps of about 16 ms, so a pause there mostly ended at its first look, in the
middle of the work, and the test read a screen that was not finished. Windows also counts the
processor cycles of a process, exactly. This clock is made of those.
"""

from __future__ import annotations

import ctypes
import sys
import time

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


def use_an_exact_process_clock() -> str:
    """Let Textual wait with a clock that Windows keeps exactly. Elsewhere its own one is.

    It says which clock the tests have, for the head of the report. Where Windows does not give
    the exact one the tests keep Textual's, since a run with a coarse clock tells more than none.
    """
    if sys.platform != "win32":
        return ""
    assert hasattr(textual_wait, "process_time"), "Textual reads another clock now"
    try:
        clock = CycleClock()
    except (OSError, AttributeError) as error:
        return f"process clock: Textual's own, Windows refused the exact one: {error!r}"
    textual_wait.process_time = clock.seconds
    return f"process clock: processor cycles, {clock.cycles_in_a_second:.3g} in a second"


__all__ = ["CycleClock", "use_an_exact_process_clock"]
