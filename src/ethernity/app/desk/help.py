"""Help: the keys of the screen it opened from, and what to do when you are stuck. One page."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Literal

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Grid, Horizontal, VerticalScroll
from textual.screen import Screen
from textual.widgets import Label

from ethernity.app.desk.widgets.dialogs import DeskScreen, Masthead
from ethernity.app.desk.widgets.key_row import KeyRow
from ethernity.version import get_ethernity_version

_TROUBLES = (
    (
        "A page won't scan",
        "Print at 100%, not 'fit to page'. Or type its text from the recovery guide.",
    ),
    (
        "A shard is lost",
        "The others still open the backup while enough are left. Replace shards prints new ones.",
    ),
    (
        "The passphrase is lost",
        "Enough shards open the backup without it. If you made none, nothing does.",
    ),
    (
        "Someone has a shard",
        "Make a new backup and destroy the old pages. New shards are not enough: "
        "the old ones still open the old pages.",
    ),
    (
        "Which updates to keep",
        "The original and the newest. If an update has only the changes since the one before it, "
        "keep every update.",
    ),
)


class Help(DeskScreen[None]):
    CSS_PATH = "styles/settings.tcss"
    BINDINGS = [
        Binding("escape", "leave('home')", "home", key_display="esc"),
        Binding("escape", "leave('back')", "back", key_display="esc"),
    ]

    def __init__(self, leads: Literal["home", "back"], keys: Sequence[tuple[str, str]]) -> None:
        super().__init__()
        self.leads = leads
        self.keys = tuple(keys)

    def compose(self) -> ComposeResult:
        yield Masthead("Help")
        with Horizontal(classes="help"):
            with VerticalScroll(classes="slab keys", can_focus=False):
                yield Label("Keys here", classes="title")
                with Grid():
                    for key, does in self.keys:
                        yield Label(key, classes="key", markup=False)
                        yield Label(does, classes="does", markup=False)
            with VerticalScroll(classes="slab stuck", can_focus=False):
                yield Label("When you're stuck", classes="title")
                for trouble, way in _TROUBLES:
                    yield Label(trouble, classes="trouble")
                    yield Label(way, classes="way", markup=False)
                yield Label(f"Ethernity {get_ethernity_version() or 'dev'}", classes="version")
        yield KeyRow()

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "leave" and parameters != (self.leads,):
            return False
        return super().check_action(action, parameters)

    def action_leave(self, _leads: str) -> None:
        self.dismiss()


def keys_of(screen: Screen[object]) -> tuple[tuple[str, str], ...]:
    """The keys that work on a screen now, as its line of keys names them. A group is one row.

    Only the screen on top can be asked: Textual asks that one whether a key of a widget works.
    """

    return tuple(_keys(screen))


def _keys(screen: Screen[object]) -> Iterable[tuple[str, str]]:
    rows: dict[str, tuple[str, str]] = {}
    has_commands = False
    for _node, binding, enabled, _tip in screen.active_bindings.values():
        has_commands = has_commands or (enabled and binding.action == "command_palette")
        if not binding.show or not enabled or binding.key == "question_mark":
            continue
        name = screen.app.get_key_display(binding)
        if binding.group is None:
            rows.setdefault(binding.action, (name, binding.description))
        else:
            words = binding.group.description
            rows[words] = (rows.get(words, ("", ""))[0] + name, words)
    yield from rows.values()
    if has_commands:
        yield "ctrl+p", "commands"
    if all(does != "quit" for _name, does in rows.values()):
        yield "ctrl+c", "quit"


__all__ = ["Help", "keys_of"]
