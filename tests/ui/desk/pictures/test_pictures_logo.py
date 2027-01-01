"""The logo on Home, read from the lines it draws."""

from __future__ import annotations

from typing import Literal

import pytest
from textual.containers import Horizontal

from ethernity.app.desk.pictures.logo import Logo
from tests.support.cells import drawing, stand


@pytest.mark.parametrize("moves,animations", [(True, "full"), (True, "none"), (False, "full")])
async def test_the_logo_only_moves_when_animations_are_allowed(
    moves: bool, animations: Literal["full", "none"]
) -> None:
    logo = Logo()
    async with stand(Horizontal(logo)) as opened:
        opened.desk.app.animation_level = animations
        still = drawing(logo)
        logo.moves = moves
        logo.step_on()
        first = drawing(logo)
        logo.step_on()
        second = drawing(logo)
        if moves and animations == "full":
            assert first != still
            assert second != first
        else:
            assert still == first == second


class _Counted(Logo):
    """A logo that counts how often its clock asks it to step on."""

    steps = 0

    def step_on(self) -> None:
        self.steps += 1
        super().step_on()


async def test_the_logo_steps_on_by_itself_until_it_may_no_longer_move() -> None:
    logo, other = _Counted(), _Counted()
    async with stand(Horizontal(logo, other)) as opened:
        until = opened.desk.until
        assert logo.frame is None
        logo.moves = other.moves = True
        await until(lambda: logo.frame is not None and logo.frame > 1, "several steps")
        logo.moves = False
        await until(lambda: logo.frame is None, "the logo to stand still")
        # A last step can still be on its way. The other logo tells when it must have come.
        seen = other.steps
        await until(lambda: other.steps > seen, "a step of the other logo")
        steps, goal = logo.steps, other.steps + 5
        await until(lambda: other.steps >= goal, "the other logo to step on")
        # The clock itself rests, not only the picture.
        assert logo.steps == steps


async def test_the_logo_moves_again_when_animations_come_back() -> None:
    logo = Logo()
    async with stand(Horizontal(logo)) as opened:
        app, until = opened.desk.app, opened.desk.until
        logo.moves = True
        await until(lambda: logo.frame is not None, "the logo to move")
        app.animation_level = "none"
        await until(lambda: logo.frame is None, "the logo to stand still")
        app.animation_level = "full"
        await until(lambda: logo.frame is not None, "the logo to move again")
