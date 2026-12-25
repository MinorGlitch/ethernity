"""The logo on Home, read from the lines it draws."""

from __future__ import annotations

import asyncio

from textual.containers import Horizontal

from ethernity.app.desk.pictures import Logo
from tests.support.desk import Drawing, drawing
from tests.support.desk_sampler import stand


def _drawn(theme: str = "ethernity-desk") -> tuple[Drawing, dict[str, str]]:
    async def run() -> tuple[Drawing, dict[str, str]]:
        logo = Logo()
        async with stand(Horizontal(logo)) as opened:
            opened.desk.app.theme = theme
            await opened.pilot.pause()
            return drawing(logo), opened.desk.app.get_css_variables()

    return asyncio.run(run())


def test_the_logo_is_a_loop_that_falls_apart_into_squares() -> None:
    logo, colours = _drawn()
    ground = colours["background"].lower()
    rows = ["".join(" " if c == ground else "#" for c in row) for row in logo.halves]
    assert len(rows) == 18
    assert {len(row) for row in rows} == {42}
    assert rows[0].strip() == "#####                  ##  ##"
    # The loop is open in the middle of the left half, and no colour is lost at the lower edge.
    assert rows[8].startswith("####             ###")
    assert rows[16].strip() == "######                ####  #"
    assert rows[17].strip() == ""


def test_the_logo_turns_from_the_first_colour_of_the_theme_to_the_second() -> None:
    logo, colours = _drawn()
    widest = logo.halves[8]
    assert widest[0] == colours["accent"].lower()
    assert widest[41] == colours["secondary"].lower()
    blues = [int(row[7][1:3], 16) for row in logo.halves if row[7] != colours["background"].lower()]
    assert len(set(blues)) == 1


def test_the_logo_follows_the_theme() -> None:
    logo, colours = _drawn("nord")
    assert logo.halves[8][0] == colours["accent"].lower()
