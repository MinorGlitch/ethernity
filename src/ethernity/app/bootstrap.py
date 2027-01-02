from __future__ import annotations

import asyncio
import signal
import sys
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from functools import partial
from typing import Any

from textual.app import App

from ethernity.app.desktop_session import stop_app


@contextmanager
def _shutdown_signals(app: App[Any]) -> Iterator[None]:
    """Clean up after an active write before a closed terminal or SIGTERM ends the app."""
    # An else, not a return: the type check for Windows leaves out a branch, but reads on
    # after a return.
    if sys.platform == "win32":
        yield
    else:
        drawing = ExitStack()

        def hang_up() -> None:
            # Textual's output thread dies with the terminal. Further drawing would fill
            # its queue and block the event loop, so the app would never exit.
            drawing.enter_context(app.batch_update())
            stop_app(app)

        handlers: dict[signal.Signals, Callable[[], None]] = {
            signal.SIGTERM: partial(stop_app, app)
        }
        # nohup asks for the app to outlive its terminal.
        if signal.getsignal(signal.SIGHUP) != signal.SIG_IGN:
            handlers[signal.SIGHUP] = hang_up

        loop = asyncio.get_running_loop()
        with drawing:
            for shutdown_signal, handler in handlers.items():
                loop.add_signal_handler(shutdown_signal, handler)
            try:
                yield
            finally:
                for shutdown_signal in handlers:
                    loop.remove_signal_handler(shutdown_signal)


async def _run_app(app: App[Any]) -> None:
    with _shutdown_signals(app):
        await app.run_async()


def run_app(app: App[Any]) -> None:
    """Run an app in this terminal until it exits, also when the terminal goes away.

    A crash, which Textual has reported by then, ends the process with an error code.
    """
    asyncio.run(_run_app(app))
    if app.return_code:
        raise SystemExit(app.return_code)
