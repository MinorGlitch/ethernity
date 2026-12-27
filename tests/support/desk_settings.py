"""Open Settings on a file of the test's own, and use it the way a person does."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from textual.widget import Widget
from textual.widgets import Label

from ethernity.app.desk.app import DeskApp
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.tasks.settings import SettingsTaskState, read_settings_file
from tests.support.desk import Desk, open_desk

BUILT_IN = DEFAULT_CONFIG_PATH.read_text(encoding="utf-8")


class OpenSettings:
    """Settings on screen, and the file that they are saved in."""

    def __init__(self, desk: Desk, file: Path) -> None:
        self.desk = desk
        self.file = file

    async def press(self, *keys: str) -> None:
        await self.desk.press(*keys)

    async def wait_to_see(self, *words: str) -> None:
        await self.desk.until(lambda: self.desk.sees(*words), " and ".join(map(repr, words)))

    async def wait_until_gone(self, words: str) -> None:
        await self.desk.until(lambda: not self.desk.sees(words), f"{words!r} to go")

    def saved(self, key: str) -> object:
        """What the file has for a setting now."""
        return read_settings_file(self.file).settings.setting_value(key)

    async def wait_until_saved(self, key: str, value: object) -> None:
        await self.desk.until(
            lambda: self.saved(key) == value and not self.app_has.save_pending,
            f"{key} to be saved as {value!r}",
        )

    @property
    def app_has(self) -> SettingsTaskState:
        """The settings that the tasks follow."""
        return self.desk.tasks.settings

    async def light(self, name: str) -> None:
        """Go through the list to a setting, with all the keys at once."""
        # It shows the top of the list. Another row is not lit by it.
        await self.press("home")
        names = self.names
        if name not in names or self.lit is None:
            raise AssertionError(f"{name!r} is not in the list. Screen:\n{self.desk.text}")
        rows = names.index(name) - names.index(self.lit)
        await self.desk.press_at_once(*["down" if rows > 0 else "up"] * abs(rows))
        await self.desk.until(lambda: self.lit == name, f"{name!r} to be lit")

    @property
    def lit(self) -> str | None:
        """The name of the setting under the cursor."""
        lit = self.desk.app.screen.query("ValueRow.-highlight .name")
        return str(lit.first().visual) if lit else None

    @property
    def names(self) -> list[str]:
        """The names of all settings, from the top. A heading is none."""
        return [
            str(name.visual) for name in self.desk.app.screen.query("ValueRow .name").results(Label)
        ]

    @property
    def lit_is_whole_in_view(self) -> bool:
        """Whether no line or column of the lit row is cut off by the edge of its list."""
        row = self.desk.app.screen.query_one("ValueRow.-highlight")
        around = row.parent
        assert isinstance(around, Widget)
        return row.region.area > 0 and around.content_region.contains_region(row.region)

    def row(self, name: str) -> str:
        """The line of a setting, with one space between its words."""
        lines = [line for line in self.desk.text.splitlines() if name in line]
        return " ".join(lines[0].split("▎")[1].split()) if lines else ""

    async def command(self, words: str) -> None:
        """Give a command by typing its name."""
        await self.press("ctrl+p")
        await self.desk.until(lambda: self.desk.sees("Search for commands"), "the commands")
        await self.desk.type(words)
        await self.wait_to_see(words)
        # This one is in the list until the search has ended.
        await self.wait_until_gone("Close Ethernity")
        await self.press("down", "enter")


@asynccontextmanager
async def open_settings(
    folder: Path, *, text: str = BUILT_IN, size: tuple[int, int] = (120, 36)
) -> AsyncIterator[OpenSettings]:
    """Start the desk with a settings file that has this text, and open Settings."""
    file = folder / "config.toml"
    file.write_text(text, encoding="utf-8")
    async with open_desk(DeskApp(settings_file=file), size=size) as desk:
        opened = OpenSettings(desk, file)
        await desk.press("comma")
        await desk.until(lambda: opened.lit is not None, "the settings")
        yield opened


__all__ = ["BUILT_IN", "OpenSettings", "open_settings"]
