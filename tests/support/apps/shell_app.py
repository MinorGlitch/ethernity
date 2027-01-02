"""A small app that uses only what the process shell offers every app."""

from __future__ import annotations

from textual.app import App, ComposeResult
from textual.widgets import Static

from ethernity.app.desktop_session import DesktopShutdownRequested, publish_activity


class ShellApp(App[None]):
    def compose(self) -> ComposeResult:
        yield Static("The app that was asked for")

    def on_ready(self) -> None:
        publish_activity(self, running=True)
        publish_activity(self, running=False)

    def on_desktop_shutdown_requested(self, _event: DesktopShutdownRequested) -> None:
        self.exit()


if __name__ == "__main__":
    ShellApp().run()
