"""The list of values to change with the arrow keys, for the key, the options and Settings."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace

import pytest
from textual.widgets import Input, ListView

from ethernity.app.desk.widgets.choices import ChoiceRow
from ethernity.app.desk.widgets.controls import DetailedValueList, ValueList, ValueRow
from tests.support.cells import OpenStand, stand

SHEETS = ChoiceRow(
    key="sheets", label="Shards", value="3", changed=False, can_go_down=True, can_go_up=True
)
NEEDED = ChoiceRow(
    key="needed", label="Needed", value="3", changed=True, can_go_down=True, can_go_up=False
)
FOLDER = ChoiceRow(
    key="base",
    label="Keep paths from",
    value="[bold]Tax[/bold] [2026]",
    hint="Shorter [names] inside",
    changed=False,
    can_go_down=False,
    can_go_up=False,
    kind="pick",
)
LAYOUT = ChoiceRow(
    key="layout", label="Layout", value="A4", changed=False, can_go_down=False, can_go_up=True
)
ROWS = ("Key", SHEETS, NEEDED, "", "Files", FOLDER, LAYOUT)


def filled(kind: type[ValueList] = ValueList, **options: object) -> ValueList:
    values = kind(**options)  # type: ignore[arg-type]
    values.rows = ROWS
    return values


def changed(opened: OpenStand) -> list[tuple[str, int]]:
    return [(said.choice.key, said.step) for said in opened.screen.heard(ValueRow.Changed)]


def picked(opened: OpenStand) -> list[str]:
    return [said.choice.key for said in opened.screen.heard(ValueRow.Picked)]


def lit(values: ValueList) -> str | None:
    row = values.highlighted_child
    return row.choice.key if isinstance(row, ValueRow) else None


def value_row(values: ValueList, key: str) -> ValueRow:
    return next(row for row in values.query(ValueRow) if row.choice.key == key)


def with_values(
    check: Callable[[OpenStand, ValueList], Awaitable[None]], values: ValueList | None = None
) -> None:
    async def run() -> None:
        control = filled() if values is None else values
        async with stand(control, Input()) as opened:
            await check(opened, control)

    asyncio.run(run())


def test_it_shows_names_values_and_headings_letter_by_letter() -> None:
    async def check(opened: OpenStand, values: ValueList) -> None:
        assert opened.desk.sees("Shards", "Needed", "Files", "[bold]Tax[/bold] [2026]")
        # What a choice does, and what differs from the default, only where there is room.
        assert not opened.desk.sees("Shorter")
        assert not opened.desk.sees("●")

    async def detailed(opened: OpenStand, values: ValueList) -> None:
        assert opened.desk.sees("Shorter [names] inside")
        (line,) = [line for line in opened.desk.text.splitlines() if "●" in line]
        assert "Needed" in line

    with_values(check)
    with_values(detailed, filled(DetailedValueList))


def test_details_stand_in_columns_and_the_lit_name_is_bold() -> None:
    async def check(opened: OpenStand, values: ValueList) -> None:
        def bold(key: str) -> bool:
            name = value_row(values, key).query_one(".name")
            return bool(name.styles.text_style.bold)

        # A short number takes as much room as a long value, so all arrows are below each other.
        shown = [line for line in opened.desk.text.splitlines() if "›" in line]
        assert len(shown) == 3
        assert len({line.index("›") for line in shown}) == 1
        assert bold("sheets") and not bold("needed")

    with_values(check, filled(DetailedValueList))


def test_up_and_down_skip_headings_and_gaps() -> None:
    async def check(opened: OpenStand, values: ValueList) -> None:
        seen = [lit(values)]
        for _ in range(4):
            await opened.press("down")
            seen.append(lit(values))
        assert seen == ["sheets", "needed", "base", "layout", "layout"]
        await opened.press("up", "up", "up", "up")
        assert lit(values) == "sheets"

    with_values(check)


def test_left_and_right_ask_for_the_next_value_and_change_nothing() -> None:
    async def check(opened: OpenStand, values: ValueList) -> None:
        await opened.press("right", "left", "left")
        assert changed(opened) == [("sheets", 1), ("sheets", -1), ("sheets", -1)]
        assert value_row(values, "sheets").choice == SHEETS

    with_values(check)


def test_a_step_that_is_not_possible_is_not_asked_for() -> None:
    async def check(opened: OpenStand, values: ValueList) -> None:
        await opened.press("down", "right")
        await opened.click(value_row(values, "needed").query_one(".more"))
        await opened.click(value_row(values, "layout").query_one(".less"))
        assert changed(opened) == []
        await opened.press("up", "up")
        await opened.press("left")
        assert changed(opened) == [("needed", -1)]

    with_values(check)


def test_a_click_on_an_arrow_changes_and_lights_its_row() -> None:
    async def check(opened: OpenStand, values: ValueList) -> None:
        await opened.click(value_row(values, "layout").query_one(".more"))
        assert changed(opened) == [("layout", 1)]
        assert lit(values) == "layout"
        assert values.has_focus
        await opened.click(value_row(values, "needed").query_one(".less"))
        assert changed(opened)[1:] == [("needed", -1)]

    with_values(check)


def test_a_click_beside_the_arrows_only_lights_the_row() -> None:
    async def check(opened: OpenStand, values: ValueList) -> None:
        await opened.click(value_row(values, "needed").query_one(".name"))
        assert lit(values) == "needed"
        assert changed(opened) == [] and picked(opened) == []

    with_values(check)


def test_enter_or_a_click_opens_what_is_picked_in_a_dialog() -> None:
    async def check(opened: OpenStand, values: ValueList) -> None:
        await opened.wait_to_see("←→ change")
        assert not opened.desk.sees("enter choose")
        await opened.press("enter")
        assert picked(opened) == []

        await opened.press("down", "down")
        await opened.wait_to_see("enter choose")
        assert not opened.desk.sees("←→ change")
        await opened.press("enter", "left", "right")
        assert picked(opened) == ["base"]
        assert changed(opened) == []

        await opened.click(value_row(values, "base").query_one(".value"))
        assert picked(opened) == ["base", "base"]

    with_values(check)


def test_the_last_line_names_the_keys_in_the_approved_order() -> None:
    def expect(words: str, for_a_pick: str) -> Callable[[OpenStand, ValueList], Awaitable[None]]:
        def last_line(opened: OpenStand) -> str:
            return " ".join(opened.desk.text.splitlines()[-1].split())

        async def check(opened: OpenStand, values: ValueList) -> None:
            # The line of keys is drawn after the list has the focus.
            await opened.desk.until(lambda: last_line(opened) == words, words)
            await opened.press("down", "down")
            await opened.desk.until(lambda: last_line(opened) == for_a_pick, for_a_pick)

        return check

    with_values(expect("←→ change ↑↓ move", "↑↓ move enter choose"))
    detailed = expect("↑↓ move ←→ change", "↑↓ move enter choose")
    with_values(detailed, filled(DetailedValueList))


@pytest.mark.parametrize("kind", [ValueList, DetailedValueList])
def test_a_list_higher_than_its_place_scrolls_with_the_page_keys(kind: type[ValueList]) -> None:
    values = kind()
    values.rows = tuple(replace(SHEETS, key=str(n), label=f"Value {n:02}") for n in range(90))
    values.styles.max_height = 10

    async def check(opened: OpenStand, values: ValueList) -> None:
        # This is about where the list ends up. Moving there takes a while in a long one.
        opened.desk.app.animation_level = "none"
        for key, row in (("end", "89"), ("home", "00")):
            await opened.press(key)
            await opened.pilot.wait_for_animation()
            assert opened.desk.sees(f"Value {row}")
        await opened.press("pagedown")
        await opened.pilot.wait_for_animation()
        assert not opened.desk.sees("Value 00")

    with_values(check, values)


def test_a_disabled_list_does_nothing() -> None:
    async def check(opened: OpenStand, values: ValueList) -> None:
        await opened.click(value_row(values, "sheets").query_one(".more"))
        await opened.press("right")
        assert changed(opened) == []
        assert not values.has_focus

    with_values(check, filled(disabled=True))


def test_a_new_value_keeps_the_row_and_the_focus() -> None:
    async def check(opened: OpenStand, values: ValueList) -> None:
        values.focus()
        await opened.press("down")
        row = values.highlighted_child
        values.rows = ("Key", SHEETS, replace(NEEDED, value="2", can_go_up=True), *ROWS[3:])
        await opened.pilot.pause()
        assert values.highlighted_child is row
        assert values.has_focus
        assert ["Needed", "‹", "2", "›"] in [line.split() for line in opened.desk.text.splitlines()]
        await opened.press("right")
        assert changed(opened) == [("needed", 1)]

    with_values(check)


def test_focus_and_row_stay_when_rows_come_and_go() -> None:
    async def check(opened: OpenStand, values: ValueList) -> None:
        values.focus()
        await opened.press("down", "down")
        more = replace(SHEETS, key="more", label="More")
        values.rows = (more, *ROWS)
        await opened.pilot.pause()
        assert lit(values) == "base"
        assert values.has_focus

        # Its own row is gone: the nearest one that can be used is lit, not the heading.
        values.rows = ("Key", SHEETS, NEEDED, "", "Files")
        await opened.pilot.pause()
        assert lit(values) == "needed"
        await opened.press("left")
        assert changed(opened) == [("needed", -1)]

    with_values(check)


def test_the_screen_is_not_told_of_an_empty_list_while_rows_are_replaced() -> None:
    async def check(opened: OpenStand, values: ValueList) -> None:
        values.rows = ROWS[1:3]
        await opened.pilot.pause()
        assert None not in [said.item for said in opened.screen.heard(ListView.Highlighted)]
        values.rows = ()
        await opened.pilot.pause()
        assert opened.screen.heard(ListView.Highlighted)[-1].item is None
        await opened.press("left", "right", "enter", "up", "down")
        assert changed(opened) == [] and picked(opened) == []

    with_values(check)


def test_quick_changes_end_with_the_last_rows() -> None:
    async def check(opened: OpenStand, values: ValueList) -> None:
        for rows in ((SHEETS,), (NEEDED, SHEETS), (), (LAYOUT, NEEDED)):
            values.rows = rows
        await opened.pilot.pause()
        assert [row.choice for row in values.query(ValueRow)] == [LAYOUT, NEEDED]

    with_values(check)
