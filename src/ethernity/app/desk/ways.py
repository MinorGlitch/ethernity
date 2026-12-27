"""A list of things the user can do next, each with its key. The screen has the bindings."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from textual.binding import Binding
from textual.content import Content
from textual.message import Message
from textual.reactive import reactive
from textual.style import Style
from textual.theme import Theme
from textual.widgets import OptionList
from textual.widgets.option_list import Option

from ethernity.tasks.shown_text import shown_text

WayKey = Literal[
    "open_files",
    "open_another",
    "choose_another",
    "type_text",
    "add_sheets",
    "add_signing_sheets",
    "add_signing_pages",
    "add_files",
    "type_passphrase",
    "change_passphrase",
    "allow_unsigned",
    "newest_last",
    "load_newer",
    "check_fingerprint",
    "change_answer",
]

# The letter that does the same from anywhere on the desk.
KEYS: dict[WayKey, str] = {
    "open_files": "o",
    "open_another": "o",
    "choose_another": "o",
    "type_text": "t",
    "add_sheets": "a",
    "add_signing_sheets": "a",
    "add_signing_pages": "a",
    "add_files": "a",
    "type_passphrase": "p",
    "change_passphrase": "p",
    "allow_unsigned": "u",
    "newest_last": "n",
    "load_newer": "y",
    "check_fingerprint": "f",
    "change_answer": "n",
}


@dataclass(frozen=True, slots=True)
class Way:
    """One thing the user can do. ``words`` say it."""

    key: WayKey
    words: str

    @property
    def letter(self) -> str:
        return KEYS[self.key]


class WayList(OptionList):
    """Things to do. ``OptionSelected`` has the ``WayKey`` as the id of its option.

    With ``open_question`` none is lit at first, so that enter alone answers nothing.
    """

    COMPONENT_CLASSES = {"way-list--key"}
    BINDINGS = [Binding("enter", "select", "choose", key_display="enter")]

    class Shown(Message):
        """The list has other lines now, at least one."""

        def __init__(self, *, open_question: bool) -> None:
            super().__init__()
            self.open_question = open_question

    ways: reactive[tuple[Way, ...]] = reactive(())

    def __init__(self, *, open_question: bool = False) -> None:
        # Without lines it is not there, so nothing can lead the focus to it.
        super().__init__(classes="-none")
        self._open_question = open_question

    def watch_ways(self, ways: tuple[Way, ...]) -> None:
        key = self.get_visual_style("way-list--key")
        options: list[Option | None] = []
        for way in ways:
            options += [Option(_prompt(way, key), id=way.key), None]
        self.set_options(options[:-1])
        self.set_class(not ways, "-none")
        if ways:
            self.highlighted = None if self._open_question else 0
            self.post_message(self.Shown(open_question=self._open_question))

    def on_mount(self) -> None:
        self.app.theme_changed_signal.subscribe(self, self._show_theme)

    def _show_theme(self, _theme: Theme) -> None:
        # A line keeps the colours it was made with, and another theme has others.
        key = self.get_visual_style("way-list--key")
        for way in self.ways:
            self.replace_option_prompt(way.key, _prompt(way, key))


def _prompt(way: Way, key: Style) -> Content:
    return Content.styled(f" {way.letter} ", key) + Content(f" {shown_text(way.words)}")


__all__ = ["KEYS", "Way", "WayKey", "WayList"]
