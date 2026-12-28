"""Themes in the running app: at the start, changed in Settings, and see-through."""

from __future__ import annotations

import re
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from textual.color import Color

from ethernity.app.desk.app import DeskApp
from ethernity.app.desk.dialogs import QuitDialog
from ethernity.app.desk.look import DESK_THEME, theme_of
from ethernity.tasks import palettes
from ethernity.tasks.palettes import Palette
from tests.support.desk import Desk, open_desk
from tests.support.desk_backup import on_the_desk
from tests.support.desk_settings import BUILT_IN, OpenSettings, open_settings

NORD = theme_of(palettes.find("nord", Path("unused")))
LATTE = theme_of(palettes.find("catppuccin-latte", Path("unused")))
READY_MADE = [name for name in palettes.names() if name not in (palettes.USUAL, palettes.TERMINAL)]
OF_THE_TERMINAL = Palette(background="#101820", foreground="#f0f0f0")


class BrowserDesk(DeskApp):
    """The desk as the browser shows it. Only the driver of a real page says so."""

    @property
    def is_web(self) -> bool:
        return True


def _file(theme: str, *, see_through: bool = False) -> str:
    text = BUILT_IN.replace('theme = "ethernity"', f"theme = {theme!r}")
    text = text.replace("no_animations = false", "no_animations = true")
    return text.replace("see_through = false", f"see_through = {str(see_through).lower()}")


@asynccontextmanager
async def _themed(
    folder: Path,
    theme: str,
    *,
    see_through: bool = False,
    terminal: Palette | None = None,
    kind: type[DeskApp] = DeskApp,
) -> AsyncIterator[Desk]:
    """Open the desk with this theme saved, in a terminal that tells these colours."""

    file = folder / "config.toml"
    file.write_text(_file(theme, see_through=see_through), encoding="utf-8")
    async with open_desk(kind(settings_file=file, terminal=lambda: terminal)) as desk:
        yield desk


def _behind(desk: Desk) -> set[str]:
    """Every colour that is behind something on screen. The ground of the terminal is none."""

    picture = desk.app.export_screenshot().lower()
    return set(re.findall(r'<rect fill="(#[0-9a-f]{6})" x', picture))


# At the start


@on_the_desk
async def test_a_saved_theme_is_there_from_the_start(tmp_path: Path) -> None:
    async with _themed(tmp_path, "nord") as desk:
        assert desk.app.current_theme == NORD
        assert "#2e3440" in desk.colours and "#0e1017" not in desk.colours


@on_the_desk
async def test_a_theme_of_the_user_is_a_file_beside_the_settings(tmp_path: Path) -> None:
    (tmp_path / "themes").mkdir()
    # Textual would read this name as a list of themes, with one of its own in it.
    mine = tmp_path / "themes" / "mine, nord.toml"
    mine.write_text('background = "#203040"\nforeground = "#ffffff"\n', encoding="utf-8")

    async with _themed(tmp_path, "mine, nord") as desk:
        assert "#203040" in desk.colours


@pytest.mark.parametrize(
    "theme,words",
    [
        ("gone", "There is no theme gone, so this is the usual look."),
        ("../config", "There is no theme ../config"),
        ("broken", "The theme broken can't be used:"),
        ("folder", "The theme folder can't be used: it is not a file."),
        ("[red]x", "There is no theme [red]x"),
        ("terminal", "This terminal doesn't tell its colours"),
    ],
)
@on_the_desk
async def test_without_its_theme_the_desk_has_the_usual_look(
    tmp_path: Path, theme: str, words: str
) -> None:
    (tmp_path / "themes" / "folder.toml").mkdir(parents=True)
    (tmp_path / "themes" / "broken.toml").write_text('background = "red', encoding="utf-8")

    async with _themed(tmp_path, theme) as desk:
        assert desk.app.current_theme == DESK_THEME
        await desk.until(lambda: desk.sees(words), "why it is not that theme")


@pytest.mark.parametrize("theme,asked", [("terminal", 1), ("TERMINAL", 1), ("ethernity", 0)])
def test_the_terminal_is_only_asked_for_its_own_theme(
    tmp_path: Path, theme: str, asked: int
) -> None:
    file = tmp_path / "config.toml"
    file.write_text(_file(theme, see_through=True), encoding="utf-8")
    questions: list[str] = []

    DeskApp(settings_file=file, terminal=lambda: questions.append("colours"))

    assert len(questions) == asked


# See-through


@on_the_desk
async def test_the_terminal_itself_is_the_ground_of_its_theme(tmp_path: Path) -> None:
    async with _themed(tmp_path, "terminal", terminal=OF_THE_TERMINAL) as desk:
        assert desk.app.current_theme == theme_of(OF_THE_TERMINAL)
        await desk.until(lambda: "#101820" not in _behind(desk), "the terminal")


@pytest.mark.parametrize("theme,ground", [("ethernity", "#0e1017"), ("nord", "#2e3440")])
@on_the_desk
async def test_a_see_through_desk_leaves_only_the_ground_out(
    tmp_path: Path, theme: str, ground: str
) -> None:
    async def colours(*keys: str, see_through: bool) -> list[set[str]]:
        async with _themed(tmp_path, theme, see_through=see_through) as desk:
            await desk.until(lambda: desk.fan is not None, "the papers")
            seen = [_behind(desk)]
            for key in keys:
                await desk.press(key)
                await desk.settle()
                seen.append(_behind(desk))
            return seen

    # Home, a dialog over it, and the files of a new backup.
    solid = await colours("question_mark", "escape", "n", see_through=False)
    clear = await colours("question_mark", "escape", "n", see_through=True)

    for with_ground, without in zip(solid, clear, strict=True):
        assert ground in with_ground
        # Where half a cell was the ground, the other half is no longer behind it.
        assert without and without <= with_ground - {ground}


@on_the_desk
async def test_a_dialog_darkens_the_desk_and_not_the_terminal(tmp_path: Path) -> None:
    async def colours(*, see_through: bool) -> set[str]:
        async with _themed(tmp_path, "ethernity", see_through=see_through) as desk:
            await desk.until(lambda: desk.fan is not None, "the papers")
            desk.tasks.kit.output_path = tmp_path / "kit.pdf"
            await desk.press("ctrl+c")
            await desk.until(lambda: desk.sees("Quit"), "the question")
            await desk.settle()
            return _behind(desk)

    assert await colours(see_through=True) == await colours(see_through=False) - {"#0e1017"}


@on_the_desk
async def test_a_dialog_over_a_dialog_leaves_only_the_ground_out(tmp_path: Path) -> None:
    async def colours(*, see_through: bool) -> set[str]:
        async with _themed(tmp_path, "ethernity", see_through=see_through) as desk:
            await desk.until(lambda: desk.fan is not None, "the papers")
            for losses in (4, 1):
                await desk.show(QuitDialog([("New backup", "its files")] * losses))
            await desk.settle()
            return _behind(desk)

    assert await colours(see_through=True) == await colours(see_through=False) - {"#0e1017"}


@on_the_desk
async def test_a_desk_without_colours_can_be_see_through_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    grey = Color.parse("#0e1017").monochrome.hex.lower()

    async with _themed(tmp_path, "ethernity") as desk:
        assert grey in _behind(desk)
    async with _themed(tmp_path, "ethernity", see_through=True) as desk:
        assert grey not in _behind(desk)


@on_the_desk
async def test_the_browser_has_no_terminal_to_show(tmp_path: Path) -> None:
    async with _themed(tmp_path, "nord", see_through=True, kind=BrowserDesk) as desk:
        assert "#2e3440" in _behind(desk)

    async with _themed(tmp_path, "terminal", see_through=True, kind=BrowserDesk) as desk:
        await desk.settle()
        assert desk.app.current_theme == DESK_THEME
        # The terminal may well have its theme, so this is not a mistake to tell of.
        assert not desk.sees("This terminal")
        assert "#0e1017" in _behind(desk)


# In Settings


@on_the_desk
async def test_a_theme_shows_as_soon_as_it_is_chosen(tmp_path: Path) -> None:
    async with open_settings(tmp_path) as settings:
        app = settings.desk.app
        await settings.light("Theme")
        await settings.press("right", "right")

        await settings.desk.until(lambda: app.current_theme == LATTE, "the light theme")
        await settings.wait_until_saved("ui_theme", "catppuccin-latte")
        assert not app.current_theme.dark
        assert "#eff1f5" in settings.desk.colours and "#0e1017" not in settings.desk.colours

        await settings.press("right", "right")
        await settings.desk.until(lambda: app.current_theme == NORD, "another theme")
        assert "#2e3440" in settings.desk.colours and "#eff1f5" not in settings.desk.colours

        await settings.press("left", "left", "left", "left")
        await settings.desk.until(lambda: app.current_theme == DESK_THEME, "the usual look")
        await settings.wait_until_saved("ui_theme", "ethernity")


@on_the_desk
async def test_a_wrong_file_is_told_when_it_is_chosen(tmp_path: Path) -> None:
    (tmp_path / "themes").mkdir()
    (tmp_path / "themes" / "mine.toml").write_text("", encoding="utf-8")

    async with open_settings(tmp_path) as settings:
        await settings.light("Theme")
        await settings.press(*["right"] * 7)
        await settings.wait_to_see("The theme mine can't be used: background is missing.")
        assert settings.desk.app.current_theme == DESK_THEME


@on_the_desk
async def test_a_wrong_theme_is_told_once_and_not_for_every_other_setting(tmp_path: Path) -> None:
    async with _themed(tmp_path, "gone") as desk:
        await desk.until(lambda: desk.sees("There is no theme gone"), "why it is not that theme")
        desk.app.clear_notifications()
        await desk.press("comma")
        await desk.until(lambda: desk.sees("Background"), "the settings")
        settings = OpenSettings(desk, tmp_path / "config.toml")

        await settings.light("Background")
        await desk.press("right")
        await desk.until(lambda: "#0e1017" not in _behind(desk), "the terminal")
        assert not desk.sees("There is no theme gone")
        await desk.press("left")
        await desk.until(lambda: "#0e1017" in _behind(desk), "the ground")
        assert not desk.sees("There is no theme gone")


@on_the_desk
async def test_another_mistake_in_the_same_theme_is_told(tmp_path: Path) -> None:
    (tmp_path / "themes").mkdir()
    mine = tmp_path / "themes" / "mine.toml"
    mine.write_text("", encoding="utf-8")

    async with _themed(tmp_path, "mine") as desk:
        await desk.until(lambda: desk.sees("background is missing"), "the first mistake")
        desk.app.clear_notifications()
        mine.write_text('background = "#203040"\n', encoding="utf-8")
        await desk.press("comma")
        await desk.until(lambda: desk.sees("Background"), "the settings")
        settings = OpenSettings(desk, tmp_path / "config.toml")

        await settings.light("Background")
        await desk.press("right")
        await desk.until(lambda: desk.sees("foreground is missing"), "the other mistake")


@on_the_desk
async def test_a_terminal_that_cannot_be_asked_is_not_offered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # As on Windows.
    monkeypatch.setattr("ethernity.app.desk.settings.TERMINAL_CAN_BE_ASKED", False)

    async with open_settings(tmp_path) as settings:
        await settings.light("Theme")
        await settings.press(*["right"] * 6)
        await settings.wait_until_saved("ui_theme", READY_MADE[-1])
        assert "see-through" not in settings.row("Background")
        await settings.press("down", "right")
        await settings.wait_until_saved("ui_see_through", True)


@pytest.mark.skipif(
    sys.platform == "win32", reason="a Windows terminal is not asked for its colours"
)
@on_the_desk
async def test_the_colours_of_the_terminal_wait_for_the_next_start(tmp_path: Path) -> None:
    async with open_settings(tmp_path) as settings:
        await settings.light("Theme")
        await settings.press(*["right"] * 6)
        await settings.wait_to_see("The colours of this terminal")
        await settings.wait_until_saved("ui_theme", "terminal")
        assert settings.desk.app.current_theme == DESK_THEME
        await settings.press("down")
        await settings.wait_to_see("This theme always shows the terminal")


@on_the_desk
async def test_see_through_shows_as_soon_as_it_is_chosen(tmp_path: Path) -> None:
    async with open_settings(tmp_path) as settings:
        await settings.light("Background")
        assert "#0e1017" in _behind(settings.desk)

        await settings.press("right")
        await settings.desk.until(lambda: "#0e1017" not in _behind(settings.desk), "the terminal")
        await settings.press("left")
        await settings.desk.until(lambda: "#0e1017" in _behind(settings.desk), "the ground")


@on_the_desk
async def test_the_browser_offers_only_what_it_can_show(tmp_path: Path) -> None:
    async with _themed(tmp_path, "tokyo-night", see_through=True, kind=BrowserDesk) as desk:
        await desk.press("comma")
        await desk.until(lambda: desk.sees("Tokyo Night"), "the settings")
        assert not desk.sees("Background")
        await desk.press("home")
