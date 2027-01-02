"""Session activity and shutdown carried over Textual's existing process pipe."""

from __future__ import annotations

import asyncio
import signal
import sys
from dataclasses import dataclass
from typing import Any

from textual import events
from textual.app import App
from textual.drivers.web_driver import WebDriver
from textual.message import Message


@dataclass(frozen=True)
class DesktopStatus:
    text: str = "Ready"
    busy: bool = False


class DesktopShutdownRequested(Message):
    """Wait for any active write to end, then exit the app.

    With ``cancel_write``, first cancel a write that can still be undone. The app does that
    after it stops accepting new work, so a write that is about to start is cancelled too,
    and also when an earlier request without ``cancel_write`` is still waiting.
    """

    def __init__(self, *, cancel_write: bool = False) -> None:
        super().__init__()
        self.cancel_write = cancel_write


def stop_app(app: App[Any]) -> None:
    """Cancel a write that can still be undone, wait for its cleanup, then exit."""
    app.post_message(DesktopShutdownRequested(cancel_write=True))


def publish_activity(app: App[Any], *, running: bool) -> None:
    """Show in the desktop launcher whether a task runs. Without a launcher, do nothing."""
    driver = app._driver
    if isinstance(driver, DesktopDriver):
        driver.publish_status("Running" if running else "Ready", busy=running)


def request_desktop_quit(app: App[Any]) -> bool:
    """Ask the desktop launcher to end every session, this one too. False without a launcher.

    The launcher answers with a DesktopShutdownRequested for each session, so do not exit here.
    """
    driver = app._driver
    if not isinstance(driver, DesktopDriver):
        return False
    driver.request_quit()
    return True


class BrowserDriver(WebDriver):
    """Let the local server close a session without interrupting its write."""

    def start_application_mode(self) -> None:
        super().start_application_mode()
        # Textual queues a blur here, for a page that takes the focus later. Ours has it from
        # the start and may say so before that blur. Without the focus the first screen would
        # select nothing, and the arrow keys and enter would do nothing.
        self._app.call_later(self._app.post_message, events.AppFocus())
        if sys.platform != "win32":
            # Ctrl+C in the server's terminal also reaches every session, as does SIGTERM
            # when the system shuts down. Textual would exit at once and abandon a save
            # that can no longer be cancelled.
            loop = asyncio.get_running_loop()
            for shutdown_signal in (signal.SIGINT, signal.SIGTERM):
                loop.add_signal_handler(shutdown_signal, stop_app, self._app)

    def on_meta(self, packet_type: str, payload: dict[str, object]) -> None:
        if packet_type == "ethernity.shutdown":
            self._app.post_message(DesktopShutdownRequested())
        else:
            super().on_meta(packet_type, payload)


class DesktopDriver(BrowserDriver):
    """Report activity to the desktop launcher, which owns quitting every session."""

    def publish_status(self, text: str, *, busy: bool) -> None:
        self.write_meta({"type": "ethernity.status", "text": text, "busy": busy})

    def request_quit(self) -> None:
        self.write_meta({"type": "ethernity.quit"})
