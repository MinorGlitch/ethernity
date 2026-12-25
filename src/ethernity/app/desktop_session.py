"""Session activity and shutdown carried over Textual's existing process pipe."""

from __future__ import annotations

import asyncio
import signal
import sys
from dataclasses import dataclass
from typing import Any, Protocol, cast

from textual.app import App
from textual.drivers.web_driver import WebDriver
from textual.message import Message

from ethernity.app.execution_controller import ExecutionController


@dataclass(frozen=True)
class DesktopStatus:
    text: str = "Ready"
    busy: bool = False


class DesktopShutdownRequested(Message):
    """Wait for any active write to end, then exit the app."""


class _WritingApp(Protocol):
    execution_controller: ExecutionController


def stop_app(app: App[Any]) -> None:
    """Cancel a write that can still be undone, wait for its cleanup, then exit."""

    def cancel_write() -> None:
        cast(_WritingApp, app).execution_controller.request_cancel()

    # Cancel after the app stops accepting new work, so a write that is about to
    # start is cancelled too.
    app.post_message(DesktopShutdownRequested())
    app.call_later(cancel_write)


class BrowserDriver(WebDriver):
    """Let the local server close a session without interrupting its write."""

    def start_application_mode(self) -> None:
        super().start_application_mode()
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
