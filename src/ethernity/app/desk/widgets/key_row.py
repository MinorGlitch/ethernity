"""The line of keys at the bottom. When it is too long, some keys give way."""

from __future__ import annotations

from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.widget import Widget
from textual.widgets import Footer

# Textual has no public names for the parts of its Footer. tests/ui/desk/test_key_row.py fails
# when a new Textual changes them or their sizes.
from textual.widgets._footer import FooterKey, FooterLabel, KeyGroup

# The way out and the help. The help has all keys, so what gives way is still told there.
# A screen that has no key for the help keeps all its keys.
_ALWAYS = frozenset({"escape", "question_mark"})
# These give way last: they work on every task, and nothing else on screen tells them.
_LATE = frozenset({"tab", "m", "enter", "space"})
# This gives way first: the bar above shows the folder already, and the help has the key.
_EARLY = frozenset({"w"})


# A key with its words, or the keys of a group with theirs.
_Key = tuple[Widget, ...]
_Visible = tuple[tuple[Binding, bool, str], ...]


class KeyRow(Footer):
    """The keys that work now, as many as fit."""

    def __init__(self) -> None:
        super().__init__(show_command_palette=False)
        self._displayed: _Visible = ()

    def _visible_keys(self) -> _Visible:
        # Retaining the binding owners would keep old widgets alive.
        return tuple(
            (binding, enabled, tooltip)
            for _, binding, enabled, tooltip in self.screen.active_bindings.values()
            if binding.show
        )

    def compose(self) -> ComposeResult:
        # Bindings can change while Textual awaits removal of the old keys.
        yield from super().compose()
        # On the first mount the rest of the screen may not exist yet.
        if self.is_mounted:
            self._displayed = self._visible_keys()

    async def recompose(self) -> None:
        if not self.is_attached or (self.children and self._visible_keys() == self._displayed):
            return
        with self.app.batch_update():
            await super().recompose()
            self._fit()

    def on_resize(self, _event: events.Resize) -> None:
        self._fit()

    def _fit(self) -> None:
        keys = _keys_of(self)
        # Without the help nothing would tell a key that gave way. So all stay there, and the
        # line can be moved as Textual's can.
        gives_way = any("question_mark" in _names(key) for key in keys)
        self.set_class(gives_way, "-fitted")
        room = self.size.width
        shown = _fitting(keys, room) if gives_way and room > 0 else keys
        for key in keys:
            for widget in key:
                widget.display = key in shown


def _fitting(keys: list[_Key], room: int) -> list[_Key]:
    """The keys that have room, in their order."""

    shown, gone = list(keys), []
    while _length(shown) > room:
        free = [key for key in shown if not _names(key) & _ALWAYS]
        if not free:
            break
        out = max(free, key=lambda key: (_order(key), keys.index(key)))
        shown.remove(out)
        gone.append(out)
    # A long key that went late can leave room for a short one that went before it.
    for key in reversed(gone):
        back = sorted([*shown, key], key=keys.index)
        if _length(back) <= room:
            shown = back
    return shown


def _keys_of(row: Footer) -> list[_Key]:
    """Each key with its words. The keys of a group and the words after them are one."""

    keys: list[_Key] = []
    for child in row.children:
        if isinstance(child, FooterLabel) and keys:
            keys[-1] = (*keys[-1], child)
        elif isinstance(child, (FooterKey, KeyGroup)):
            keys.append((child,))
    return keys


def _names(key: _Key) -> set[str]:
    first = key[0]
    return {
        part.key for part in ([first] if isinstance(first, FooterKey) else first.query(FooterKey))
    }


def _order(key: _Key) -> int:
    """How soon a key gives way: the highest first, and of two alike the one further right."""

    names = _names(key)
    return 2 if names & _EARLY else 0 if names & _LATE else 1


def _length(keys: list[_Key]) -> int:
    """The columns up to the last letter. The gap after it can lie outside the line."""

    if not keys:
        return 0
    last = keys[-1][-1]
    text = last.render().plain if isinstance(last, FooterKey) else ""
    gap = last.styles.margin.right + len(text) - len(text.rstrip())
    return sum(map(_width, keys)) - gap


def _width(key: _Key) -> int:
    return sum(_wide(widget) for widget in key)


def _wide(widget: Widget) -> int:
    if isinstance(widget, KeyGroup):
        inside = sum(_wide(child) for child in widget.children)
    elif isinstance(widget, FooterKey):
        inside = widget.render().cell_len
    else:
        inside = len(str(widget.render()))
    return inside + widget.styles.gutter.width + widget.styles.margin.width


__all__ = ["KeyRow"]
