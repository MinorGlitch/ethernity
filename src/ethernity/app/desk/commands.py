"""What the command palette offers. Textual adds nothing of its own to it."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from textual.app import SystemCommand
from textual.command import DiscoveryHit, Hit, Hits, Provider
from textual.screen import Screen

from ethernity.app.desk.diagnostics import Diagnostics, can_look_inside

if TYPE_CHECKING:
    # The app is built on this.
    from ethernity.app.desk.app import DeskApp


def desk_commands(app: DeskApp, screen: Screen[object]) -> Iterable[SystemCommand]:
    """What works on ``screen``, the one below the palette.

    Textual's own commands are left out: Settings has the themes, and a screenshot could show a
    passphrase.
    """

    yield SystemCommand("Quit", "Close Ethernity", app.action_quit)

    def look_inside() -> None:
        app.push_screen(Diagnostics(app.tasks.backup))

    if not isinstance(screen, Diagnostics) and can_look_inside(
        app.tasks.backup, app.tasks.settings
    ):
        yield SystemCommand("Backup diagnostics", "What the new backup will hold", look_inside)


@runtime_checkable
class OffersCommands(Protocol):
    """A screen with commands of its own."""

    def commands(self) -> Iterable[SystemCommand]: ...


class ScreenCommands(Provider):
    """The commands of the screen below the palette. Such a screen names this in ``COMMANDS``."""

    def _offered(self) -> Iterable[SystemCommand]:
        return self.screen.commands() if isinstance(self.screen, OffersCommands) else ()

    async def discover(self) -> Hits:
        for command in self._offered():
            yield DiscoveryHit(command.title, command.callback, help=command.help)

    async def search(self, query: str) -> Hits:
        matcher = self.matcher(query)
        for command in self._offered():
            if (score := matcher.match(command.title)) > 0:
                shown = matcher.highlight(command.title)
                yield Hit(score, shown, command.callback, help=command.help)


__all__ = ["OffersCommands", "ScreenCommands", "desk_commands"]
