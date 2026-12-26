"""Letters and other canvases on a canvas, read from the strips it gives to Textual."""

from __future__ import annotations

from unicodedata import normalize

import pytest
from hypothesis import given, strategies as st
from rich.cells import cell_len
from textual.color import Color
from textual.geometry import Region

from ethernity.app.desk.pictures import Canvas, letters_of
from tests.support.press_drawing import Cells, cells_of, hex_of, text_of, words_of

GROUND, PAPER, INK = Color.parse("#101010"), Color.parse("#f0f0f0"), Color.parse("#204060")
WIDE = "日本"


def _canvas(width: int = 6, height: int = 2, ground: Color = GROUND) -> Canvas:
    return Canvas(width, height, ground)


def _read(canvas: Canvas) -> Cells:
    cells = cells_of(canvas.strips())
    assert {len(line) for line in cells} == {canvas.area.width}
    return cells


def _written(x: int, words: str, y: int = 0) -> list[str]:
    canvas = _canvas()
    canvas.write(x, y, words, INK)
    return words_of(_read(canvas)).split("\n")


def test_a_wide_letter_takes_two_cells_and_the_next_one_stands_behind_it() -> None:
    canvas = _canvas(8)
    canvas.write(1, 2, f"a{WIDE}b", INK, bold=True)
    above, line = _read(canvas)
    assert [cell.letter for cell in line] == [" ", "a", "日", "", "本", "", "b", " "]
    assert text_of(above).isspace()
    assert {(cell.ink, cell.bold) for cell in line[1:7]} == {(hex_of(INK), True)}


@pytest.mark.parametrize(
    ("x", "words", "shown"),
    [
        (4, "abc", "    ab"),
        (4, "日b", "    日"),
        # Half a letter would be outside, so none of it is there.
        (5, "日", "      "),
        (3, WIDE, "   日 "),
        (-1, "abc", "bc    "),
        (-1, "日b", " b    "),
        (-2, "日b", "b     "),
        (6, "abc", "      "),
        (-9, "abc", "      "),
        (0, "", "      "),
    ],
)
def test_words_end_at_the_edge_and_no_half_letter_is_left(x: int, words: str, shown: str) -> None:
    assert _written(x, words) == [shown, "      "]


@pytest.mark.parametrize("y", [-2, 4, 40])
def test_words_above_and_below_the_canvas_are_left_out(y: int) -> None:
    assert _written(0, "abc", y) == ["      ", "      "]


@given(
    x=st.integers(-8, 14),
    words=st.text(st.sampled_from("ab 日本한👍❤\ufe0f\u200d\u0301\u1112\u1161\u093f"), max_size=12),
    width=st.integers(1, 12),
)
def test_a_line_is_as_long_as_the_canvas_whatever_is_written(
    x: int, words: str, width: int
) -> None:
    canvas = _canvas(width)
    canvas.write(x, 0, words, INK)
    _read(canvas)
    # Textual measures each piece as a whole, with its own rules for joined letters.
    strip = canvas.strips()[0]
    assert sum(segment.cell_length for segment in strip) == width
    assert sum(cells for _, cells in letters_of(words)) == sum(
        map(cell_len, normalize("NFC", words))
    )


@pytest.mark.parametrize(
    ("words", "shown"),
    [
        ("cafe\u0301", "caf\u00e9"),
        ("\u1112\u1161\u11ab", "\ud55c"),
        ("x\u0301", "x\u0301"),
        ("\u0939\u093f", "\u0939\u093f"),
        ("👩\u200d👧", "👩👧"),
        ("❤\ufe0f", "❤"),
        ("\u0301a", "a"),
        ("a\x1bb", "ab"),
    ],
    ids=["accent", "korean", "only in parts", "vowel", "joined", "emoji", "mark first", "code"],
)
def test_marks_stay_with_their_letter_and_nothing_is_joined(words: str, shown: str) -> None:
    assert "".join(letter for letter, _ in letters_of(words)) == shown
    assert _written(0, words)[0].rstrip() == shown


@pytest.mark.parametrize("x", [1, 2])
def test_a_letter_on_one_half_of_a_wide_one_takes_all_of_it_away(x: int) -> None:
    canvas = _canvas()
    canvas.write(1, 0, "日", INK)
    canvas.write(x, 0, "a", INK)
    assert text_of(_read(canvas)[0]).strip() == "a"


@pytest.mark.parametrize("x", [1, 2])
def test_a_colour_on_one_half_of_a_wide_letter_takes_all_of_it_away(x: int) -> None:
    canvas = _canvas()
    canvas.write(1, 0, "日", INK)
    canvas.fill(Region(x, 0, 1, 2), PAPER)
    assert text_of(_read(canvas)[0]).isspace()


def test_a_colour_beside_a_wide_letter_leaves_it_alone() -> None:
    canvas = _canvas()
    canvas.write(2, 0, "日", INK)
    for region in (Region(0, 0, 2, 2), Region(4, 0, 2, 2), Region(3, 0, 0, 2)):
        canvas.fill(region, PAPER)
    assert text_of(_read(canvas)[0]) == "  日  "


# A canvas on another one


def _sheet(words: str = "ab") -> Canvas:
    sheet = _canvas(2, 2, PAPER)
    sheet.write(0, 0, words, INK)
    sheet.write(0, 2, "cd", INK)
    return sheet


def _colours(cells: Cells) -> list[str]:
    """Each half line, with "#" where the paper is and "?" where it is only partly seen."""

    signs = {hex_of(GROUND): ".", hex_of(PAPER): "#"}
    halves = [
        [getattr(cell, half) for cell in line] for line in cells for half in ("upper", "lower")
    ]
    return ["".join(signs.get(colour, "?") for colour in half) for half in halves]


def test_a_canvas_is_laid_at_its_corner_with_its_letters() -> None:
    canvas = _canvas(5, 3)
    canvas.put(2, 2, _sheet(), rows=4, through=GROUND)
    cells = _read(canvas)
    assert _colours(cells) == [".....", ".....", "..##.", "..##.", "..##.", "..##."]
    assert [text_of(line) for line in cells] == ["     ", "  ab ", "  cd "]
    assert cells[1][2].ink == hex_of(INK)


def test_only_the_first_half_lines_are_laid() -> None:
    canvas = _canvas(5, 3)
    canvas.put(0, 0, _sheet(""), rows=1, through=GROUND)
    assert _colours(_read(canvas))[:3] == ["##...", ".....", "....."]
    canvas = _canvas(5, 3)
    canvas.put(0, 0, _sheet(), rows=2, through=GROUND)
    cells = _read(canvas)
    assert _colours(cells)[:3] == ["##...", "##...", "....."]
    assert "ab" in words_of(cells) and "cd" not in words_of(cells)
    canvas = _canvas(5, 3)
    canvas.put(0, 0, _sheet(), rows=0, through=GROUND)
    assert set(_colours(_read(canvas))) == {"....."}


def test_a_canvas_between_two_lines_has_its_colours_and_no_letters() -> None:
    canvas = _canvas(5, 3)
    canvas.put(0, 1, _sheet(), rows=4, through=GROUND)
    cells = _read(canvas)
    assert _colours(cells) == [".....", "##...", "##...", "##...", "##...", "....."]
    assert words_of(cells).isspace()


@pytest.mark.parametrize(
    ("x", "y", "colours", "letters"),
    [
        (-1, 0, ["#....", "#....", "#....", "#...."], ["b    ", "d    "]),
        (4, 0, ["....#", "....#", "....#", "....#"], ["    a", "    c"]),
        (0, -2, ["##...", "##...", ".....", "....."], ["cd   ", "     "]),
        (0, 2, [".....", ".....", "##...", "##..."], ["     ", "ab   "]),
        (5, 0, ["....."] * 4, ["     "] * 2),
        (0, 9, ["....."] * 4, ["     "] * 2),
        (-2, -4, ["....."] * 4, ["     "] * 2),
    ],
)
def test_what_lies_outside_is_left_out(
    x: int, y: int, colours: list[str], letters: list[str]
) -> None:
    canvas = _canvas(5, 2)
    canvas.put(x, y, _sheet(), rows=4, through=GROUND)
    cells = _read(canvas)
    assert _colours(cells) == colours
    assert [text_of(line) for line in cells] == letters


@pytest.mark.parametrize("x", [-1, 4])
def test_a_wide_letter_that_is_half_outside_is_not_laid(x: int) -> None:
    canvas = _canvas(5, 2)
    canvas.put(x, 0, _sheet("日"), rows=2, through=GROUND)
    assert text_of(_read(canvas)[0]).isspace()


@pytest.mark.parametrize("x", [0, 1, 2, 3])
def test_a_canvas_covers_the_letters_below_it(x: int) -> None:
    canvas = _canvas(5, 2)
    canvas.write(2, 0, "日", INK)
    canvas.put(x, 0, _sheet("日"), rows=2, through=GROUND)
    # A letter that is partly covered is gone, and one beside the canvas is still there.
    assert text_of(_read(canvas)[0]).split() == (["日日"] if x == 0 else ["日"])


def test_a_wide_letter_is_laid_whole() -> None:
    canvas = _canvas(5, 2)
    canvas.put(3, 0, _sheet("日"), rows=2, through=GROUND)
    assert [cell.letter for cell in _read(canvas)[0]] == [" ", " ", " ", "日", ""]


def test_a_part_that_is_seen_lies_between_the_two_colours() -> None:
    def laid(seen: float) -> tuple[str, str]:
        canvas = _canvas(5, 2)
        canvas.put(0, 0, _sheet(), rows=4, seen=seen, through=GROUND)
        cell = _read(canvas)[0][0]
        return cell.upper, cell.ink

    assert laid(0) == (hex_of(GROUND), hex_of(GROUND))
    assert laid(1) == (hex_of(PAPER), hex_of(INK))
    assert laid(0.5) == (hex_of(GROUND.blend(PAPER, 0.5)), hex_of(GROUND.blend(INK, 0.5)))


def test_laying_a_canvas_does_not_change_it() -> None:
    sheet = _sheet()
    before = _read(sheet)
    _canvas().put(1, 0, sheet, rows=3, seen=0.4, through=GROUND)
    assert _read(sheet) == before
