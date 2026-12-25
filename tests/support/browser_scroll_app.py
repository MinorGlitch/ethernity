"""Synthetic scroll content for the real browser protocol regression test."""

from textual.app import ComposeResult
from textual.screen import Screen
from textual.widgets import Static, TextArea

from ethernity.app.bootstrap import run_app
from ethernity.app.desk.app import DeskApp


class LongText(Screen[None]):
    """A long text under a line that says how far it is scrolled."""

    def compose(self) -> ComposeResult:
        yield Static()
        yield TextArea("\n".join(f"Line {i}" for i in range(300)))

    def on_mount(self) -> None:
        self.watch(self.query_one(TextArea), "scroll_y", self.say_where)

    def say_where(self, line: float) -> None:
        self.query_one(Static).update(f"SCROLL={line:.0f}")


class ScrollDesk(DeskApp):
    def on_ready(self) -> None:
        self.push_screen(LongText())


if __name__ == "__main__":
    run_app(ScrollDesk())
