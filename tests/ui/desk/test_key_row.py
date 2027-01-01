"""The line of keys: which keys give way when the window has no room for all of them."""

from __future__ import annotations

from collections.abc import Sequence

from textual.app import ComposeResult
from textual.binding import Binding

from ethernity.app.desk.widgets.dialogs import DeskScreen
from ethernity.app.desk.widgets.key_row import KeyRow
from tests.support.desk import Desk, desk
from tests.support.samples import SMALLEST_WINDOW

_MOVE = Binding.Group("move", compact=True)
UP = Binding("up", "note('up')", "up", group=_MOVE)
DOWN = Binding("down", "note('down')", "down", group=_MOVE)
MARK = Binding("space", "note('mark')", "mark this file for the backup")
ADD = Binding("a", "note('add')", "add a file to the backup")
FOLDER = Binding("w", "note('folder')", "change folder")
BIGGEST = Binding("b", "note('biggest')", "the biggest files first")
FIND = Binding("slash", "note('find')", "find a file by its name", key_display="/")
MORE = Binding("m", "note('more')", "more options")
OUT = Binding("escape", "note('out')", "home", key_display="esc")
HELP = Binding("question_mark", "note('help')", "help", key_display="?")
KEYS = (MARK, UP, DOWN, ADD, FOLDER, BIGGEST, FIND, MORE, OUT, HELP)

ALL = [
    "space mark this file for the backup",
    "↑↓ move",
    "a add a file to the backup",
    "w change folder",
    "b the biggest files first",
    "/ find a file by its name",
    "m more options",
    "esc home",
    "? help",
]


def without(*gone: str) -> list[str]:
    return [key for key in ALL if key not in gone]


def screen_with(keys: Sequence[Binding]) -> DeskScreen[None]:
    """A screen with these keys and nothing but its line of keys."""

    class Keys(DeskScreen[None]):
        BINDINGS = list(keys)

        def compose(self) -> ComposeResult:
            yield KeyRow()

        def action_note(self, _key: str) -> None: ...

    return Keys()


def line(opened: Desk) -> str:
    return opened.text.splitlines()[-1].rstrip()


def told(opened: Desk) -> list[str]:
    """The keys in the line, each with its words."""
    return [key.strip() for key in line(opened).split("   ") if key.strip()]


async def wait_for(opened: Desk, keys: list[str]) -> None:
    await opened.until(lambda: told(opened) == keys, f"the keys {keys}")


def room_for(opened: Desk) -> int:
    """The columns that the keys on screen need: the line has an empty column at each end."""
    return len(line(opened)) + 1


async def test_a_key_that_becomes_available_can_be_clicked_without_changing_its_label() -> None:
    class Choice(DeskScreen[None]):
        BINDINGS = [FOLDER]
        available: bool | None = None
        chosen = False

        def compose(self) -> ComposeResult:
            yield KeyRow()

        def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
            return self.available if action == "note" else super().check_action(action, parameters)

        def action_note(self, _key: str) -> None:
            self.chosen = True

    async with desk() as opened:
        screen = Choice()
        await opened.show(screen)
        await wait_for(opened, ["w change folder"])
        await opened.click("change folder")
        assert not screen.chosen

        screen.available = True
        screen.refresh_bindings()
        await opened.settle()
        await opened.click("change folder")
        await opened.until(lambda: screen.chosen, "the newly enabled key to work")

        screen.available = False
        screen.refresh_bindings()
        await wait_for(opened, [])


async def test_all_keys_are_told_where_they_fit_to_the_last_column() -> None:
    async with desk(size=(200, 36)) as opened:
        await opened.show(screen_with(KEYS))
        await wait_for(opened, ALL)
        needed = room_for(opened)
        assert SMALLEST_WINDOW[0] < needed < 200
        # One column too few, and one key goes. With that column back, so is the key.
        await opened.resize(needed - 1, 36)
        await wait_for(opened, without("w change folder"))
        await opened.resize(needed, 36)
        await wait_for(opened, ALL)


async def test_the_folder_goes_first_and_is_back_when_a_longer_key_makes_room() -> None:
    folder, find = "w change folder", "/ find a file by its name"
    async with desk(size=(200, 36)) as opened:
        await opened.show(screen_with(KEYS))
        await wait_for(opened, ALL)
        # Each window is a column narrower than what is on screen needs.
        await opened.resize(room_for(opened) - 1, 36)
        await wait_for(opened, without(folder))
        # Of the other keys the one on the right goes. It is longer, so the folder has room again.
        await opened.resize(room_for(opened) - 1, 36)
        await wait_for(opened, without(find))
        await opened.resize(room_for(opened) - 1, 36)
        await wait_for(opened, without(folder, find))


async def test_the_keys_of_a_group_go_as_one() -> None:
    keys = (MARK, ADD, BIGGEST, FIND, UP, DOWN, MORE, OUT, HELP)
    async with desk(size=(200, 36)) as opened:
        others = without("w change folder", "↑↓ move")
        await opened.show(screen_with(keys))
        await wait_for(opened, [*others[:4], "↑↓ move", *others[4:]])
        await opened.resize(room_for(opened) - 1, 36)
        await wait_for(opened, others)
        assert "move" not in line(opened)


async def test_the_keys_of_every_task_go_last() -> None:
    """The key on the right stays, because every task has it and nothing else on screen tells it."""
    find = Binding("slash", "note('find')", "find one of the files by a part of its name " * 2)
    more = Binding(
        "m", "note('more')", "more of the options that this task has to offer, all of them"
    )
    async with desk(size=SMALLEST_WINDOW) as opened:
        await opened.show(screen_with((find, more, OUT, HELP)))
        await wait_for(opened, [f"m {more.description}", "esc home", "? help"])


async def test_the_way_out_and_the_help_stay_when_nothing_else_fits() -> None:
    more = Binding("m", "note('more')", "more of the options that this task has to offer " * 3)
    async with desk(size=SMALLEST_WINDOW) as opened:
        await opened.show(screen_with((more, OUT, HELP)))
        await wait_for(opened, ["esc home", "? help"])


async def test_a_screen_without_the_help_keeps_all_its_keys() -> None:
    """Nothing would tell a key that gave way there, so the line ends where the window does."""
    keys = [key for key in KEYS if key is not HELP]
    async with desk(size=SMALLEST_WINDOW) as opened:
        await opened.show(screen_with(keys))
        await opened.until(lambda: "w change folder" in line(opened), "the line of keys")
        assert told(opened)[:4] == ALL[:4]
        assert "? help" not in line(opened)
