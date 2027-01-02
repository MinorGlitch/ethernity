"""Pictures of the first setup: its three questions, and what their answers change."""

from __future__ import annotations

from tests.support.samples import DOUBLE_WINDOW, LARGE_WINDOW, SMALLEST_WINDOW, USUAL_WINDOW
from tests.support.screens import DESIGN, PAPER, SHEETS, NewComputer, see
from tests.support.snapshots import Scene, Take
from tests.visual.setup import home_with


def _after(*keys: str, sees: str) -> Take:
    """The setup of a new user who pressed these keys. The page counts are made up."""

    async def take(scene: Scene) -> list[str]:
        with home_with({}):
            async with NewComputer().start(scene.size) as opened:
                await see(opened, PAPER)
                await opened.press(*keys)
                await see(opened, sees)
                return await scene.capture(opened)

    return take


async def _usual_choices(scene: Scene) -> list[str]:
    with home_with({}):
        async with NewComputer().start(scene.size) as opened:
            await see(opened, PAPER)
            images = await scene.capture(opened)
            for key, words in (("enter", DESIGN), ("enter", SHEETS), ("down", "any 3 of 5")):
                await opened.resize(*scene.size)
                await opened.press(key)
                await see(opened, words)
                images.extend(await scene.capture(opened))
            return images


EVERY_SIZE = (USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW, DOUBLE_WINDOW)
SCENES = [
    Scene(
        "setup-paper",
        _usual_choices,
        EVERY_SIZE,
        then=("setup-design", "setup-sheets", "setup-sheets-5"),
    ),
    Scene("setup-paper-letter", _after("down", sees="Use Letter")),
    Scene("setup-paper-a5", _after("down", "down", sees="Use A5"), EVERY_SIZE),
    Scene("setup-design-forge", _after("enter", "down", "down", sees="Use Forge")),
    Scene("setup-design-on-a5", _after("down", "down", "enter", sees=DESIGN)),
]
