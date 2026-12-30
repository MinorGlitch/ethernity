"""The panels about new versions: whether to look for them, and what to do about one."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace

from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.content import Content
from textual.screen import Screen
from textual.widgets import Button, Label, Static

from ethernity.app.desk.shown_text import shown_text
from ethernity.app.desk.update_check import RELEASES_PAGE, Release
from ethernity.app.desk.update_ways import UpdateWay
from ethernity.app.desk.widgets.dialogs import AnswerButton, DeskDialog
from ethernity.app.desk.widgets.key_row import KeyRow
from ethernity.app.output_paths import open_page

# Each character in rows of dots, from the top.
_CHARACTERS = {
    "0": "111 101 101 101 111",
    "1": "110 010 010 010 111",
    "2": "111 001 111 100 111",
    "3": "111 001 111 001 111",
    "4": "101 101 111 001 001",
    "5": "111 100 111 001 111",
    "6": "111 100 111 101 111",
    "7": "111 001 001 001 001",
    "8": "111 101 111 101 111",
    "9": "111 101 111 001 111",
    ".": "0 0 0 0 1",
}
_ROWS = 5
_MOST_DOTS = 32


@dataclass(frozen=True, slots=True)
class UpdateNews:
    """A new version, and how this copy gets it. ``skip`` says nothing more about the version."""

    release: Release
    installed: str
    way: UpdateWay
    skip: Callable[[], None]


class BigVersion(Static):
    """A version in blocks, in the colours of the logo."""

    COMPONENT_CLASSES = {"big--start", "big--end"}

    def __init__(self, version: str) -> None:
        super().__init__(classes="big")
        self.version = version

    def render(self) -> Content:
        rows = [
            "0".join(_CHARACTERS[char].split()[y] for char in self.version) for y in range(_ROWS)
        ]
        if len(rows[0]) > _MOST_DOTS:
            return Content.styled(self.version, "bold")
        start = self.get_component_styles("big--start").color
        end = self.get_component_styles("big--end").color
        last = len(rows[0]) - 1
        lines = [
            Content.assemble(
                *(
                    ("██" if dot == "1" else "  ", start.blend(end, x / last).hex)
                    for x, dot in enumerate(row)
                )
            )
            for row in rows
        ]
        return Content("\n").join(lines)


class PanelButton(AnswerButton, inherit_bindings=False):
    """An answer whose keys are not named in the last line. These panels have few words."""

    BINDINGS = [
        replace(binding, show=False)
        for binding in AnswerButton.BINDINGS
        if isinstance(binding, Binding)
    ]


class LookDialog(DeskDialog[bool]):
    """Ask once whether to look for new versions."""

    CSS_PATH = "styles/updates.tcss"
    AUTO_FOCUS = "#yes"
    BINDINGS = [Binding("escape", "dismiss(False)", "no", show=False, key_display="esc")]

    def compose(self) -> ComposeResult:
        with Vertical(classes="box"):
            yield Label("Look for new versions once a day?", classes="ask")
            yield Label(
                "GitHub sees your IP address, but nothing about your backups.",
                classes="reason note",
            )
            with Horizontal(classes="answers"):
                yield PanelButton("No", id="no")
                yield PanelButton("Yes", id="yes")

    @on(Button.Pressed)
    def answer(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "yes")


class _NewsPanel(DeskDialog[None]):
    """What the panels about one new version have in common."""

    CSS_PATH = "styles/updates.tcss"

    def __init__(self, news: UpdateNews) -> None:
        super().__init__()
        self.news = news

    def open_release(self) -> None:
        """Open the page of the version. The panel stays, for what it says to do then."""

        address = self.news.release.page
        if self.app.is_web:
            self.app.open_url(address)
        else:
            self._open_page(address)

    @work(thread=True, exclusive=True, description="Open the release page")
    def _open_page(self, address: str) -> None:
        app = self.app
        try:
            open_page(address)
        except OSError:
            # The whole address would be cut in two in a notice.
            words = f"No browser opened. The page is\n{RELEASES_PAGE.removeprefix('https://')}"
            app.call_from_thread(app.notify, words, severity="warning", timeout=20, markup=False)

    def show_instead(self, panel: Screen[None]) -> None:
        # A second key can arrive before the first one has changed the panel.
        if self.is_active:
            self.app.switch_screen(panel)


class UpdateDialog(_NewsPanel):
    """A new version is out, and this is how to get it."""

    AUTO_FOCUS = "#yes"
    BINDINGS = [
        Binding("w", "whats_new", "what's new"),
        Binding("x", "skip", "skip this version"),
        Binding("escape", "dismiss", "later", show=False, key_display="esc"),
    ]

    def compose(self) -> ComposeResult:
        way = self.news.way
        with Vertical(classes="box"):
            with Horizontal(classes="top"):
                yield Label("A new version is out", classes="ask")
                yield Label(
                    f"you have {shown_text(self.news.installed)}", classes="reason", markup=False
                )
            yield BigVersion(self.news.release.version)
            if way.command is not None:
                yield Label(way.command, classes="command", markup=False)
            with Horizontal(classes="answers" if way.command else "answers -apart"):
                yield PanelButton("Later", id="no")
                words = "Open the download" if way.needs_download else "Copy the command"
                yield PanelButton(words, id="yes")
            yield KeyRow()

    @on(Button.Pressed)
    def answer(self, event: Button.Pressed) -> None:
        way = self.news.way
        if event.button.id != "yes":
            self.dismiss()
        elif way.needs_download or way.command is None:
            self.open_release()
        else:
            self.app.copy_to_clipboard(way.command)
            # Whether the terminal took it is not known, so the command is said once more.
            self.app.notify(
                f"Sent to the clipboard. Quit Ethernity, then run it:\n{way.command}",
                timeout=20,
                markup=False,
            )
            self.dismiss()

    def action_skip(self) -> None:
        self.news.skip()
        version = self.news.release.version
        self.app.notify(f"You won't see {version} again. The next version will show.")
        self.dismiss()

    def action_whats_new(self) -> None:
        if self.news.release.highlights:
            self.show_instead(NewsDialog(self.news))
        else:
            self.open_release()


class NewsDialog(_NewsPanel):
    """The main points of a new version. It has the size of the panel that it came from."""

    BINDINGS = [
        Binding("o", "all_notes", "all notes on GitHub"),
        Binding("escape", "back", "back", key_display="esc"),
    ]

    def compose(self) -> ComposeResult:
        release = self.news.release
        with Vertical(classes="box"):
            with Horizontal(classes="top"):
                yield Label("What's new in", classes="ask")
            yield BigVersion(release.version)
            with Vertical(classes="news"):
                for point in release.highlights:
                    with Horizontal(classes="point"):
                        yield Label(point.name, classes="name", markup=False)
                        yield Label(point.words, classes="reason", markup=False)
            yield KeyRow()

    def action_all_notes(self) -> None:
        self.open_release()

    def action_back(self) -> None:
        self.show_instead(UpdateDialog(self.news))


__all__ = ["LookDialog", "NewsDialog", "UpdateDialog", "UpdateNews"]
