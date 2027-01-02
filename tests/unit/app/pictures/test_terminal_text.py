"""Keep terminal text readable and preserve the parts that identify files."""

import pytest
from hypothesis import given, strategies as st
from rich.cells import cell_len
from textual.color import Color

from ethernity.app.desk.pictures.canvas import Canvas
from ethernity.app.desk.screens.run import PathLines
from ethernity.app.desk.short_names import short_names
from tests.support.cells import stand


@given(
    offset=st.integers(-8, 14),
    name=st.text(st.sampled_from("ab 日本한👍❤\ufe0f\u200d\u0301\u1112\u1161\u093f"), max_size=12),
    width=st.integers(1, 12),
)
def test_clipped_unicode_never_changes_terminal_line_width(
    offset: int, name: str, width: int
) -> None:
    canvas = Canvas(width, 1, Color.parse("black"))
    canvas.write(offset, 0, name, Color.parse("white"))
    (line,) = canvas.strips()
    assert sum(segment.cell_length for segment in line) == width


def test_overwriting_a_wide_letter_leaves_no_half_or_orphan_accent() -> None:
    canvas = Canvas(5, 1, Color.parse("black"))
    ink = Color.parse("white")
    canvas.write(0, 0, "e\u0301日本", ink)
    canvas.write(2, 0, "x", ink)
    assert canvas.strips()[0].text == "é x本"


@pytest.mark.parametrize(
    "names",
    [
        [f"IMG_20240812_1530{n:02}_original.jpg" for n in range(1, 7)],
        [
            f"Tax return {year} for {name}, final.pdf"
            for year in (2024, 2025)
            for name in ("Anna", "Boris")
        ],
    ],
)
def test_abbreviated_file_names_remain_distinct(names: list[str]) -> None:
    rooms = [13, 14] * (len(names) // 2)
    shown = short_names(names, rooms)
    assert len(set(shown)) == len(names)
    assert all(cell_len(text) <= room for text, room in zip(shown, rooms, strict=True))


@pytest.mark.slow
async def test_a_wrapped_windows_destination_can_be_read_in_full() -> None:
    path = r"C:\Users\Ada\日本語\an-unusually-long-folder\backup"
    view = PathLines(path, "parent")
    view.styles.width = 12
    async with stand(view):
        lines = view.render().plain.splitlines()
        assert len(lines) > 1
        assert "".join(lines) == path
        assert all(cell_len(line) <= 12 for line in lines)
