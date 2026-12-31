"""The papers of an opened backup, read from the lines they draw."""

from __future__ import annotations

import asyncio
import re
import unicodedata
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path

import pytest
from rich.cells import cell_len
from textual.color import Color
from textual.containers import Container
from textual.geometry import Region, Size

from ethernity.app.desk import palettes
from ethernity.app.desk.look import DESK_THEME, contrast, theme_of
from ethernity.app.desk.opening.papers import TO_OPEN, Paper, PapersFacts, Tone
from ethernity.app.desk.pictures.canvas import Canvas
from ethernity.app.desk.pictures.drawing import KEY_SIZE, draw_key
from ethernity.app.desk.pictures.page import Look, PageDrawing
from ethernity.app.desk.pictures.papers import Papers, PaperSketches, PapersPanel, sketch_papers
from ethernity.app.desk.printing.page_sketch import CodeSlot, PageSketch
from tests.support.cells import SAMPLE_PAGE, Drawing, OpenStand, drawing, stand
from tests.support.opened_backup import things_in
from tests.support.samples import size_id

pytestmark = pytest.mark.slow

# The room for the papers in the smallest window, in the usual one, and in larger ones.
SMALLEST, USUAL, WIDE, TALL, LARGE, HUGE = (
    (65, 14),
    (69, 16),
    (109, 25),
    (65, 40),
    (154, 34),
    (249, 70),
)
ROOMS = [SMALLEST, USUAL, WIDE, TALL, LARGE, HUGE]
FROM_ANOTHER = ("From another backup", "Another backup", "Not used")
NO_SHARD = ("No shard in it", "No shard", "Not used")
# Names of files that a terminal does not show as one letter in each cell, or would follow.
CODES_IN_IT = "ab\x1b[31mX\x9b2J\nc"
ODD_NAMES = [
    CODES_IN_IT,
    "\N{CJK UNIFIED IDEOGRAPH-5199}\N{CJK UNIFIED IDEOGRAPH-771F}" * 20,
    "a" + "\N{CJK UNIFIED IDEOGRAPH-5199}" * 40,
    "u\N{COMBINING DIAERESIS}ber" * 10,
    "\N{COMBINING DIAERESIS}x",
    "\N{WHITE HEAVY CHECK MARK}\N{HEAVY BLACK HEART}\N{VARIATION SELECTOR-16}" * 9,
]
# A page has codes, and a shard has one. Both have a coloured band.
_CODES = tuple(
    CodeSlot(x=x, y=y, width=0.25, height=0.18)
    for y in (0.2, 0.42, 0.64)
    for x in (0.08, 0.37, 0.66)
)
_PAGE = replace(SAMPLE_PAGE, band="#f2a20d", codes=_CODES)
_SHARD = replace(SAMPLE_PAGE, title="SHARD DOCUMENT", band="#3366cc", codes=_CODES[4:5])
EXAMPLES = PaperSketches(first_page=_PAGE, page=_PAGE, shard=_SHARD, signing_shard=_SHARD)


@dataclass(frozen=True)
class Seen:
    """What the papers show: the two colours of each cell, the letters, and whose colour is what."""

    picture: Drawing
    colours: dict[str, str]
    inks: list[list[str]]

    @property
    def text(self) -> str:
        return "\n".join(self.picture.letters)

    def sees(self, *words: str) -> bool:
        return all(word in self.text for word in words)

    def place_of(self, words: str) -> tuple[int, int]:
        """The column and the line where these words begin."""
        lines = enumerate(self.picture.letters)
        return next((line.index(words), y) for y, line in lines if words in line)

    def ink_of(self, words: str) -> str:
        """The name of the colour in which these words are written."""
        column, line = self.place_of(words)
        inks = {ink for ink in self.inks[line][column : column + len(words)]}
        assert len(inks) == 1, inks
        return next(name for name, colour in self.colours.items() if colour in inks)

    @property
    def papers(self) -> list[tuple[int, int]]:
        """The column and the line where each plain paper begins, line by line."""
        halves, paper = self.picture.halves, self.colours["paper"]
        return [
            (x, y // 2)
            for y, row in enumerate(halves)
            for x, colour in enumerate(row)
            if colour == paper
            and (x == 0 or row[x - 1] != paper)
            and (y == 0 or halves[y - 1][x] != paper)
        ]


class Clock:
    """A clock that stands still until the test turns it on."""

    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


def _look_at(papers: Papers) -> Seen:
    parts = ("paper", "waiting", "light", "good", "asks", "wrong", "label", "quiet", "name")
    colours = {
        part: papers.get_component_styles(f"papers--{part}").color.hex.lower() for part in parts
    }
    inks = []
    for y in range(papers.size.height):
        line: list[str] = []
        for text, style, _ in papers.render_line(y):
            assert style is not None and style.color is not None or not text.strip()
            ink = style.color.get_truecolor().hex if style is not None and style.color else ""
            line += [ink] * len(text)
        inks.append(line)
    return Seen(drawing(papers), colours, inks)


async def _put_up(opened: OpenStand, papers: Papers, size: tuple[int, int]) -> None:
    papers.styles.width, papers.styles.height = size
    papers.styles.margin = 0
    await opened.desk.until(lambda: papers.size == size, f"the papers at {size}")


def _drawn(
    facts: PapersFacts,
    size: tuple[int, int] = USUAL,
    *,
    sketches: PaperSketches | None = None,
) -> Seen:
    """The papers when nothing moves."""

    async def run() -> Seen:
        papers = Papers()
        window = (max(size[0], 116), max(size[1] + 1, 34))
        async with stand(Container(papers), size=window) as opened:
            opened.desk.app.animation_level = "none"
            papers.facts, papers.sketches = facts, sketches or PaperSketches()
            await _put_up(opened, papers, size)
            return _look_at(papers)

    return asyncio.run(run())


def _moments(
    clock: Clock,
    *steps: tuple[float, PapersFacts],
    animations: str = "full",
    kind: type[Papers] = Papers,
    sketches: PaperSketches | None = None,
) -> list[Seen]:
    """The papers at these times in seconds, each with the facts that are new then."""

    async def run() -> list[Seen]:
        papers, start = kind(clock=clock), clock.now
        papers.sketches = sketches or PaperSketches()
        async with stand(Container(papers)) as opened:
            opened.desk.app.animation_level = animations
            await _put_up(opened, papers, USUAL)
            seen = []
            for time, facts in steps:
                clock.now = start + time
                papers.facts = facts
                papers.step_on()
                seen.append(_look_at(papers))
            return seen

    return asyncio.run(run())


def _page(number: int, *words: str, tone: Tone = "good") -> Paper:
    file = Path(f"photo-{number}.jpg")
    return Paper(file, "page", tone=tone, number=number, words=words or ("9 codes", "9"))


def _gap(number: int) -> Paper:
    return Paper(None, "gap", number=number, words=(f"page {number}",))


def _left_out(seen: Seen) -> int:
    """How many papers were left out, as the drawing says."""
    counted = re.findall(r"(\d+) more", seen.text)
    assert len(counted) <= 1
    return int(counted[0]) if counted else 0


def _shard(number: int, *, fault: tuple[str, ...] = ()) -> Paper:
    return Paper(
        Path(f"shard-{number}.png"),
        "shard",
        tone="wrong" if fault else "good",
        number=number,
        words=(f"Shard {number}",),
        fault=fault,
    )


def _coming(number: int, state: str = "waiting") -> Paper:
    """A file with a shard that was not read yet."""
    tone: Tone = "busy" if state == "reading" else "quiet"
    file = Path(f"scan-{number}.png")
    return Paper(file, "shard", state, tone, words=(file.stem,))  # type: ignore[arg-type]


def _reading(state: str = "reading") -> PapersFacts:
    tone: Tone = "busy" if state == "reading" else "good"
    return PapersFacts((Paper(Path("a.jpg"), "page", state, tone, words=("photo-1",)),))  # type: ignore[arg-type]


def _pages(count: int, *, without: int = 0) -> tuple[Paper, ...]:
    return tuple(
        _gap(number) if number == without else _page(number) for number in range(1, count + 1)
    )


def _gathered(
    *shards: Paper, places: tuple[str, ...] = (), note: str = "", pages: int = 8
) -> PapersFacts:
    papers = (*_pages(pages or 1), *shards)
    return PapersFacts(papers, gathered=True, pages=pages, places=places, note=note)


# In a row


@pytest.mark.parametrize("size", ROOMS, ids=size_id)
def test_the_papers_lie_side_by_side_with_their_words_below(size: tuple[int, int]) -> None:
    seen = _drawn(PapersFacts(_pages(3)), size)
    labels = [
        (found.start(), y)
        for y, line in enumerate(seen.picture.letters)
        for found in re.finditer("✓ 9 codes", line)
    ]
    assert len(labels) == len(seen.papers) == 3
    for (paper, top), (label, line) in zip(seen.papers, labels, strict=True):
        assert paper == label and top < line
    assert seen.ink_of("✓") == "good"


def test_each_paper_says_by_its_mark_how_it_is() -> None:
    papers = (
        Paper(Path("a.jpg"), "page", "read", "good", words=("7 codes",)),
        Paper(Path("b.jpg"), "page", "read", "asks", words=("7 of 9",)),
        Paper(Path("c.jpg"), "page", "reading", "busy", words=("photo-3",)),
        Paper(Path("d.jpg"), "page", "waiting", "quiet", words=("photo-4",)),
        Paper(Path("e.jpg"), "empty", "read", "quiet", words=("no codes",)),
    )
    seen = _drawn(PapersFacts(papers), WIDE)
    assert seen.sees("✓ 7 codes", "! 7 of 9", "■ photo-3", "  photo-4", "· no codes")
    column, line = seen.place_of("! 7 of 9")
    assert seen.inks[line][column] == seen.colours["asks"]
    assert seen.ink_of("7 of 9") == "asks"
    assert (seen.ink_of("■"), seen.ink_of("photo-4")) == ("light", "quiet")


@pytest.mark.parametrize("size", ROOMS, ids=size_id)
def test_a_wrong_shard_says_why_also_while_the_pages_are_read(size: tuple[int, int]) -> None:
    papers = (_shard(2, fault=FROM_ANOTHER), *_pages(5))
    seen = _drawn(PapersFacts(papers), size)

    words = next(words for words in FROM_ANOTHER if seen.sees(words))
    (column, line), (below, under) = seen.place_of("×"), seen.place_of(words)
    assert (below, under) == (column, line + 1)
    # The line is its own, so a paper below begins after it.
    assert all(top > under or top < line for _, top in seen.papers)


def test_a_paper_that_waits_is_empty_and_one_that_is_read_is_white() -> None:
    waits = _drawn(PapersFacts((Paper(Path("a.jpg"), "page", "waiting", "quiet"),)))
    was_read = _drawn(PapersFacts((_page(1),)))
    assert waits.colours["waiting"] in waits.picture.colours()
    assert waits.colours["paper"] not in waits.picture.colours()
    assert was_read.colours["paper"] in was_read.picture.colours()


@pytest.mark.parametrize("size", ROOMS, ids=size_id)
def test_a_missing_page_is_a_dashed_place_between_its_neighbours(size: tuple[int, int]) -> None:
    seen = _drawn(PapersFacts(_pages(5, without=4)), size)
    assert seen.text.count("╭╌") == seen.text.count("╌╯") == 1
    # From left to right and then line by line, it comes after three pages and before the last.
    (column, line) = seen.place_of("╭")
    before = [paper for paper in seen.papers if (paper[1], paper[0]) < (line, column)]
    assert (len(before), len(seen.papers)) == (3, 4)
    assert seen.ink_of("page 4") == seen.ink_of("╭") == "asks"


@pytest.mark.parametrize(
    "size, labelled",
    [(SMALLEST, False), (USUAL, True), (HUGE, True)],
    ids=["65x14", "69x16", "249x70"],
)
def test_words_are_left_out_when_there_is_no_room_for_them(
    size: tuple[int, int], labelled: bool
) -> None:
    seen = _drawn(PapersFacts(_pages(8, without=4)), size)
    assert seen.sees("9 codes") == labelled
    # The missing page is named even then, as its words are in its place.
    assert seen.sees("page 4")


@pytest.mark.parametrize("size", ROOMS, ids=size_id)
@pytest.mark.parametrize("count", [1, 2, 8, 30, 80])
def test_every_file_has_its_own_paper(count: int, size: tuple[int, int]) -> None:
    assert len(_drawn(PapersFacts(_pages(count)), size).papers) == count


@pytest.mark.parametrize("size", ROOMS, ids=size_id)
@pytest.mark.parametrize("count", [81, 86, 99, 300])
def test_what_there_is_no_room_for_is_counted(count: int, size: tuple[int, int]) -> None:
    seen = _drawn(PapersFacts(_pages(count)), size)
    assert seen.papers
    assert len(seen.papers) + _left_out(seen) == count


@pytest.mark.parametrize("size", ROOMS, ids=size_id)
def test_a_paper_to_look_at_is_in_view_however_many_there_are(size: tuple[int, int]) -> None:
    papers = list(_pages(3000, without=2500))
    papers[2600] = _page(2601, "7 of 9", tone="asks")
    papers[2700] = _shard(1, fault=FROM_ANOTHER)
    papers[2800] = _coming(1, "reading")
    seen = _drawn(PapersFacts(tuple(papers)), size)
    # The gap and the count are dashed. The other three are not white, and nothing hides them.
    assert seen.text.count("╭") == 2
    assert "!" in seen.text
    assert len(seen.papers) + 4 + _left_out(seen) == 3000


@pytest.mark.parametrize(
    "paper, ink",
    [
        (_page(1), "label"),
        (_gap(1), "asks"),
        (_page(1, "7 of 9", tone="asks"), "asks"),
        (_shard(1, fault=FROM_ANOTHER), "wrong"),
    ],
)
def test_the_count_has_the_colour_of_what_it_counts(paper: Paper, ink: str) -> None:
    seen = _drawn(PapersFacts((paper,) * 300), SMALLEST)
    assert seen.ink_of(f"{_left_out(seen)} more") == ink


@pytest.mark.parametrize("size", ROOMS, ids=size_id)
@pytest.mark.parametrize("count", [8, 80])
def test_a_partly_read_page_is_marked_on_the_paper(count: int, size: tuple[int, int]) -> None:
    papers = list(_pages(count))
    papers[count // 2] = _page(count // 2 + 1, "7 of 9", tone="asks")
    seen = _drawn(PapersFacts(tuple(papers)), size)
    assert len(seen.papers) == count - 1
    (column, line), asks = seen.place_of("!"), seen.colours["asks"]
    halves = seen.picture.halves[2 * line]
    assert halves[column] == asks
    # The mark lies on its paper, which has no other white left.
    left = next(x for x in range(column, -1, -1) if x == 0 or halves[x - 1] != asks)
    assert (left, line) not in seen.papers
    assert sum(row.count(asks) for row in seen.picture.halves) == 2 * halves.count(asks)


def test_without_labels_a_partly_read_page_has_its_codes_on_it() -> None:
    papers = list(_pages(8))
    papers[3] = _page(4, "7 of 9", tone="asks")
    seen = _drawn(PapersFacts(tuple(papers)), SMALLEST)
    assert seen.sees("! 7 of 9") and not seen.sees("9 codes")


@pytest.mark.parametrize("size", ROOMS, ids=size_id)
def test_a_file_name_takes_its_own_cells_and_no_codes_get_out(size: tuple[int, int]) -> None:
    waiting = [
        Paper(Path(f"{number}.png"), "page", "waiting", "quiet", words=(name,))
        for number, name in enumerate(ODD_NAMES)
    ]
    lost = [
        Paper(paper.file, "shard", tone="wrong", words=paper.words, fault=NO_SHARD)
        for paper in waiting[:4]
    ]
    for facts in (PapersFacts(tuple(waiting)), _gathered(*lost)):
        seen = _drawn(facts, size)
        assert {cell_len(line) for line in seen.picture.letters} == {size[0]}
        assert seen.sees("ab\N{REPLACEMENT CHARACTER}", "\N{CJK UNIFIED IDEOGRAPH-5199}")
        letters = {letter for line in seen.picture.letters for letter in line}
        assert "Cc" not in map(unicodedata.category, letters)


@pytest.mark.parametrize("name", ODD_NAMES)
def test_what_stands_after_a_file_name_keeps_its_place(name: str) -> None:
    def start(words: str) -> int:
        papers = (Paper(Path("a.png"), "page", "waiting", "quiet", words=(words,)), _page(1))
        lines = _drawn(PapersFacts(papers)).picture.letters
        line = next(line for line in lines if "✓ 9 codes" in line)
        return cell_len(line[: line.index("✓")])

    assert start(name) == start("a plain name")


def test_a_name_is_shown_as_far_as_it_fits() -> None:
    seen = _drawn(PapersFacts((Paper(Path("a"), "page", "waiting", words=(ODD_NAMES[1],)),)))
    assert 3 < seen.text.count("\N{CJK UNIFIED IDEOGRAPH-5199}") < 20
    seen = _drawn(PapersFacts((Paper(Path("a"), "page", "waiting", words=(CODES_IN_IT,)),)))
    assert seen.sees("ab\N{REPLACEMENT CHARACTER}[31mX")


# Gathered


@pytest.mark.parametrize(
    "pages, size, words, behind",
    [
        (8, WIDE, "✓ Backup 8 pages", 4),
        (8, SMALLEST, "✓ 8 pages", 4),
        (3, WIDE, "✓ Backup 3 pages", 1),
        (100, WIDE, "✓ Backup 100 pages", 4),
        (1, WIDE, "✓ Backup", 0),
        (0, WIDE, "✓ Backup", 0),
    ],
    ids=["8-109x25", "8-65x14", "3-109x25", "100-109x25", "1-109x25", "0-109x25"],
)
def test_the_pages_lie_together_as_one_pile(
    pages: int, size: tuple[int, int], words: str, behind: int
) -> None:
    seen = _drawn(_gathered(_shard(1), _shard(2), pages=pages), size)
    assert seen.sees(words, "✓ Shard 1", "✓ Shard 2")
    assert not seen.sees("9 codes")
    assert max(line.count("▌") for line in seen.picture.letters) == behind
    # The pages are one paper, and each shard is another one.
    assert len(seen.papers) == 3


@pytest.mark.parametrize("size", ROOMS, ids=size_id)
def test_every_free_place_is_dashed_and_the_note_stands_below(size: tuple[int, int]) -> None:
    note = "Any 2 of shards 2, 3, 4 and 5"
    seen = _drawn(_gathered(_shard(1), places=("any shard",) * 2, note=note), size)
    assert seen.text.count("any shard") == seen.text.count("╭╌") == 2
    assert seen.ink_of(note) == seen.ink_of("any shard") == "asks"
    (first, _), (column, line) = seen.place_of("╭"), seen.place_of(note)
    last = max(row.rfind("╮") for row in seen.picture.letters)
    assert line > seen.place_of("╰")[1]
    assert abs((column + len(note) / 2) - (first + last) / 2) <= 1


@pytest.mark.parametrize(
    "size, lines",
    [(WIDE, ["shard 2 or 3"]), (SMALLEST, ["shard", "2 or 3"])],
    ids=["109x25", "65x14"],
)
def test_the_words_of_a_place_take_one_line_or_two(size: tuple[int, int], lines: list[str]) -> None:
    seen = _drawn(_gathered(_shard(1), _shard(4), places=("shard 2 or 3",)), size)
    inside = [found.strip(" ") for found in re.findall("╎([^╎]*)╎", seen.text)]
    assert [words for words in inside if words] == lines


def test_with_too_little_room_a_place_keeps_its_last_word() -> None:
    seen = _drawn(PapersFacts(_pages(120, without=7)), WIDE)
    assert re.search(r"╎ *7 *╎", seen.text)
    assert not seen.sees("page")


@pytest.mark.parametrize(
    "size, drawn", [(SMALLEST, 1), (WIDE, 1), (HUGE, 9)], ids=["65x14", "109x25", "249x70"]
)
def test_many_free_places_are_drawn_as_one(size: tuple[int, int], drawn: int) -> None:
    seen = _drawn(_gathered(_shard(1), places=("any shard",) * 9), size)
    assert seen.text.count("╭╌") == drawn
    assert seen.sees("9 more") == (drawn == 1)
    assert seen.sees("✓ Shard 1")


def test_many_good_shards_share_a_place_and_a_wrong_one_never_does() -> None:
    good = [_shard(number) for number in range(1, 9)]
    seen = _drawn(_gathered(*good, _shard(9, fault=FROM_ANOTHER), places=("any shard",) * 4), USUAL)
    assert re.search(r"✓ \d shards", seen.text)
    assert seen.sees("× Shard 9", "4 more")
    assert not seen.sees("✓ Shard 9")


@pytest.mark.parametrize(
    "size, words",
    [
        (SMALLEST, "Another backup"),
        (USUAL, "Another backup"),
        (WIDE, "From another backup"),
        (HUGE, "From another backup"),
    ],
    ids=["65x14", "69x16", "109x25", "249x70"],
)
def test_a_wrong_shard_is_red_and_says_why(size: tuple[int, int], words: str) -> None:
    wrong = _shard(2, fault=FROM_ANOTHER)
    seen = _drawn(_gathered(_shard(1), wrong, places=("shard 2 or 3",)), size)
    assert seen.sees(words) and seen.sees(FROM_ANOTHER[0]) == (words == FROM_ANOTHER[0])
    assert seen.ink_of("×") == seen.ink_of("Shard 2") == "wrong"
    assert seen.ink_of("Shard 1") == "name"
    # The words are right below its name, and the paper is no longer white.
    (column, line), (below, under) = seen.place_of("× Shard 2"), seen.place_of(words)
    assert (below, under) == (column, line + 1)
    assert len(seen.papers) == 2
    assert column not in [paper for paper, _ in seen.papers]


def test_why_a_shard_is_wrong_never_runs_into_the_next_paper() -> None:
    wrong = [_shard(number, fault=FROM_ANOTHER) for number in (1, 2)]
    for size in ROOMS:
        line = next(
            line
            for line in _drawn(_gathered(*wrong, _shard(3)), size).picture.letters
            if "backup" in line or "Not used" in line
        )
        told = re.split(r" {2,}", line.strip())
        assert len(told) == 2 and set(told) <= set(FROM_ANOTHER), size


@pytest.mark.parametrize("size", ROOMS, ids=size_id)
@pytest.mark.parametrize(
    "good, wrong, waiting", [(1, 4, 0), (3, 3, 0), (0, 0, 8), (2, 0, 6), (0, 9, 0), (2, 4, 5)]
)
def test_every_shard_is_drawn_or_counted(
    good: int, wrong: int, waiting: int, size: tuple[int, int]
) -> None:
    shards = [
        *(_shard(number) for number in range(1, good + 1)),
        *(_shard(number, fault=FROM_ANOTHER) for number in range(11, wrong + 11)),
        *(_coming(number) for number in range(1, waiting + 1)),
    ]
    seen = _drawn(_gathered(*shards, places=("any one",)), size)
    names = re.findall(r"Shard \d+|scan-\d+", seen.text)
    counts = map(int, re.findall(r"(\d+) (?:more|shards)", seen.text))
    assert len(names) + sum(counts) == len(shards)
    assert seen.sees("any") and seen.sees("×") == bool(wrong)


def test_wrong_shards_that_share_a_place_say_what_is_wrong_with_all() -> None:
    lost = [_shard(number, fault=NO_SHARD) for number in range(1, 9)]
    mixed = [_shard(1, fault=FROM_ANOTHER), *lost[1:]]
    for shards, why in ((lost, "No shard"), (mixed, "Not used")):
        seen = _drawn(_gathered(*shards, places=("any one",)), USUAL)
        column, line = seen.place_of("× 5 more")
        assert seen.ink_of("5 more") == "wrong"
        assert seen.picture.letters[line + 1][column:].startswith(why)


@pytest.mark.parametrize("size", ROOMS, ids=size_id)
def test_the_shard_that_is_read_is_in_view(size: tuple[int, int]) -> None:
    for reading in (1, 5, 8):
        shards = [
            _coming(number, "reading" if number == reading else "waiting") for number in range(1, 9)
        ]
        assert _drawn(_gathered(*shards), size).sees(f"■ scan-{reading}")


@pytest.mark.parametrize("size", ROOMS, ids=size_id)
@pytest.mark.parametrize("name", [("holiday",), ()], ids=["with a name", "without a name"])
@pytest.mark.parametrize("pages", [0, 8])
def test_a_file_with_no_shard_in_it_lies_beside_the_pile(
    pages: int, name: tuple[str, ...], size: tuple[int, int]
) -> None:
    lost = Paper(Path("holiday.png"), "shard", tone="wrong", words=name, fault=NO_SHARD)
    pile = _pages(pages)
    seen = _drawn(PapersFacts((*pile, _shard(1), lost), gathered=True, pages=pages), size)
    assert seen.sees("✓ Shard 1", f"× {''.join(name)}", "shard")
    assert any(why in seen.text for why in NO_SHARD)
    assert seen.ink_of("×") == "wrong"
    # The pile is as white as the other shard, and the file is the only paper that is not.
    assert len(seen.papers) == 2


# While nothing is open


def _in_these_rooms(
    facts: PapersFacts, sizes: Sequence[tuple[int, int]], sketches: PaperSketches
) -> list[Seen]:
    """The papers in one room after the other."""

    async def run() -> list[Seen]:
        papers = Papers()
        window = (max(width for width, _ in sizes), max(height for _, height in sizes) + 1)
        async with stand(Container(papers), size=window) as opened:
            opened.desk.app.animation_level = "none"
            papers.facts, papers.sketches = facts, sketches
            seen = []
            for size in sizes:
                await _put_up(opened, papers, size)
                seen.append(_look_at(papers))
            return seen

    return asyncio.run(run())


def _free_beside(seen: Seen, words: str, left: Region, right: Region) -> tuple[int, int]:
    """How many free cells there are between these words and what is at each side of them."""
    line = seen.picture.letters[(left.y + left.height // 2 - 1) // 2]
    between = line[left.right : right.x]
    assert between.strip() == words
    before = len(between) - len(between.lstrip())
    return before, len(between) - before - len(words)


def _has_the_whole_key(seen: Seen, place: Region) -> bool:
    """Whether the key in the picture has the shape and every half cell of a whole one."""
    if place.width != KEY_SIZE.width * place.height // KEY_SIZE.height:
        return False
    ink = Color.parse("#ffffff")
    canvas = Canvas(place.width, place.height // 2, Color.parse("#000000"))
    draw_key(canvas, Region(0, 0, *place.size), ink)
    ground = seen.picture.halves[-1][0]
    rows = seen.picture.halves[place.y : place.bottom]
    drawn = [[half != ground for half in row[place.x : place.right]] for row in rows]
    return drawn == [[half == ink for half in row] for row in canvas.halves]


@pytest.mark.parametrize("size", ROOMS, ids=size_id)
def test_the_faint_pile_has_four_edges_behind_it_and_the_shard_one(size: tuple[int, int]) -> None:
    before = _drawn(TO_OPEN, size, sketches=EXAMPLES)

    letters = "\n".join(before.picture.letters)
    assert max(line.count("▌") for line in letters.split("\n")) == 4 + 1


@pytest.mark.parametrize("size", ROOMS, ids=size_id)
def test_each_part_has_its_name_below_its_middle(size: tuple[int, int]) -> None:
    seen = _drawn(TO_OPEN, size, sketches=EXAMPLES)
    pages, shards, key = things_in(seen.picture)
    edges = {"Every page": 4, "Shards": 1, "Passphrase": 0}

    lines = set()
    for thing, (words, edge) in zip((pages, shards, key), edges.items(), strict=True):
        column, line = seen.place_of(words)
        lines.add(line)
        assert abs(2 * column + len(words) - (2 * thing.x + thing.width - edge)) <= 1
        assert seen.ink_of(words) == "name"
    assert lines == {pages.bottom // 2}


@pytest.mark.parametrize("paper", [(210, 297), (215.9, 279.4)], ids=["A4", "Letter"])
@pytest.mark.parametrize("height", [14, 15, 16, 20, 25, 40])
def test_the_signs_between_touch_nothing_and_the_key_is_whole(
    height: int, paper: tuple[float, float]
) -> None:
    width_mm, height_mm = paper
    page, shard = (
        replace(page, width_mm=width_mm, height_mm=height_mm) for page in (_PAGE, _SHARD)
    )
    sketches = PaperSketches(first_page=page, page=page, shard=shard, signing_shard=shard)
    sizes = [(width, height) for width in (65, *range(66, 131, 3), *range(140, 260, 17))]
    for size, seen in zip(sizes, _in_these_rooms(TO_OPEN, sizes, sketches), strict=True):
        pages, shards, key = things_in(seen.picture)
        gaps = _free_beside(seen, "+", pages, shards), _free_beside(seen, "or", shards, key)
        for before, after in gaps:
            assert before >= 1 and abs(before - after) <= 1, size
        assert _has_the_whole_key(seen, key), size
        assert key.right <= size[0], size
        # It is no wider than a paper when it is not the smallest. It is at the middle of the
        # papers, or half a line above it.
        assert key.size == KEY_SIZE or key.width <= shards.width - 1, size
        assert 0 <= (pages.y + pages.bottom) - (key.y + key.bottom) <= 2, size


def test_with_less_room_the_key_goes_first_and_then_the_papers() -> None:
    sizes = [(50, 12), (40, 10), (30, 6), (12, 5), (9, 3), (1, 1)]
    seen = _in_these_rooms(TO_OPEN, sizes, EXAMPLES)
    for size, now in zip(sizes, seen, strict=True):
        assert [cell_len(line) for line in now.picture.letters] == [size[0]] * size[1], size
        # A sign or a name never stands there without its picture.
        named = [words for words in ("Every page", "Shards", "Passphrase") if now.sees(words)]
        assert len(named) == len(things_in(now.picture)) in (0, 2, 3), size
        assert now.sees("or") == (len(named) == 3), size
    assert not seen[-1].text.strip()


def test_the_key_grows_with_the_papers() -> None:
    keys = [things_in(seen.picture)[2] for seen in _in_these_rooms(TO_OPEN, ROOMS, EXAMPLES)]
    papers = [things_in(seen.picture)[0] for seen in _in_these_rooms(TO_OPEN, ROOMS, EXAMPLES)]

    in_order = sorted(zip(papers, keys, strict=True), key=lambda pair: pair[0].width)
    heights = [key.height for _, key in in_order]
    assert heights == sorted(heights) and heights[0] == KEY_SIZE.height
    assert heights[-1] >= 3 * KEY_SIZE.height


def _codes_on(page: PageSketch, size: Size) -> tuple[Region, ...]:
    """Where the codes are on a paper of this size."""
    white, black = Color.parse("#ffffff"), Color.parse("#000000")
    canvas = Canvas(size.width, size.height // 2, black)
    paper = PageDrawing(canvas, Region(0, 0, *size), 0, Look(black, white, black, black))
    return paper.draw(page, "", 0)


def test_scan_positions_belong_only_to_the_page_just_drawn() -> None:
    white, black = Color.parse("#ffffff"), Color.parse("#000000")
    canvas = Canvas(32, 24, black)
    area = Region(4, 6, 22, 32)
    drawing = PageDrawing(canvas, area, 0, Look(black, white, black, black))
    page = replace(SAMPLE_PAGE, codes=(CodeSlot(x=0.25, y=0.25, width=0.5, height=0.35),))

    (local,) = _codes_on(page, area.size)
    assert drawing.draw(page, "", 0) == (local.translate(area.offset),)
    assert drawing.draw(SAMPLE_PAGE, "", 0) == ()


@pytest.mark.parametrize("size", ROOMS, ids=size_id)
def test_the_codes_on_a_faint_paper_fill_their_squares(size: tuple[int, int]) -> None:
    sketches = sketch_papers("sentinel", "A4")
    page, shard = sketches.first_page, sketches.shard
    assert page is not None and shard is not None
    seen = _drawn(TO_OPEN, size, sketches=sketches)
    pile, shards, _ = things_in(seen.picture)
    for paper, printed, behind in ((pile, page, 4), (shards, shard, 1)):
        codes = _codes_on(printed, paper.size - (behind, 0))
        assert codes
        lines = seen.picture.halves[paper.y : paper.bottom]
        most = Counter(half for line in lines for half in line[paper.x : paper.right])
        ground = Color.parse(most.most_common(1)[0][0])
        for code in codes:
            place = code.translate(paper.offset)
            rows = [
                [Color.parse(half) for half in row[place.x : place.right]]
                for row in seen.picture.halves[place.y : place.bottom]
            ]
            tile = Counter(half for row in rows for half in row).most_common(1)[0][0]
            assert contrast(tile, ground) >= 1.2, (size, code)
            # The corner that has no ring is not empty either.
            fourth = [half for row in rows[-3:] for half in row[-3:]]
            if code.width >= 5:
                assert any(contrast(half, tile) >= 1.2 for half in fourth), (size, code)


def test_nothing_is_shown_before_it_is_known_how_the_pages_look() -> None:
    for sketches in (PaperSketches(), PaperSketches(first_page=_PAGE), PaperSketches(shard=_SHARD)):
        seen = _drawn(TO_OPEN, sketches=sketches)
        assert len(seen.picture.colours()) == 1
        assert not seen.text.strip()


class LitSlab(Container):
    """What is around the papers while something beside them has the focus."""

    DEFAULT_CSS = "LitSlab { background: $slab-lit; }"


@pytest.mark.parametrize("name", [None, *palettes.READY_MADE])
@pytest.mark.parametrize("size", [SMALLEST, WIDE], ids=size_id)
def test_what_a_backup_needs_is_faint_and_can_be_seen_in_every_theme(
    size: tuple[int, int], name: str | None
) -> None:
    async def run() -> tuple[Seen, Seen]:
        papers = Papers()
        async with stand(LitSlab(papers)) as opened:
            app = opened.desk.app
            app.animation_level = "none"
            if name is not None:
                app.register_theme(
                    replace(theme_of(palettes.find(name, Path("unused"))), name=name)
                )
                app.theme = name
            papers.sketches = EXAMPLES
            seen = []
            for papers.facts in (TO_OPEN, _gathered(_shard(1), places=("any shard",))):
                await _put_up(opened, papers, size)
                seen.append(_look_at(papers))
            return seen[0], seen[1]

    faint, real = asyncio.run(run())
    theme = DESK_THEME if name is None else theme_of(palettes.find(name, Path("unused")))
    lit = Color.parse(theme.variables["slab-lit"])
    ground = Color.parse(faint.picture.halves[-1][0])
    pages, _, key = things_in(faint.picture)

    def inside(seen: Seen) -> Counter[Color]:
        rows = seen.picture.halves[pages.y : pages.bottom]
        halves = (half for row in rows for half in row[pages.x : pages.right - 4])
        return Counter(map(Color.parse, halves))

    (paper, _), (white, _) = inside(faint).most_common(1)[0], inside(real).most_common(1)[0]
    dark = max(inside(faint), key=lambda colour: contrast(colour, paper))
    usual = Color.parse(theme.variables["dim"])
    gold = Color.parse(faint.picture.halves[key.y + key.height // 2][key.x])
    assert ground == lit
    # The paper, the print on it, and the key. All of it is fainter than a paper that is there.
    assert contrast(paper, ground) >= 1.35
    assert contrast(dark, paper) >= 1.5
    assert 2.2 <= contrast(gold, ground) < contrast(usual, ground)
    # In Latte white paper lies on a ground that is as light. The faint one has to be darker.
    if name != "catppuccin-latte":
        assert contrast(paper, ground) < contrast(white, ground) / 2


@pytest.mark.parametrize(
    "facts",
    [PapersFacts(doing="Still reading it"), _reading(), PapersFacts(_pages(3)), _gathered()],
    ids=["no file yet", "a file", "all files", "a pile"],
)
@pytest.mark.parametrize("animations", ["full", "none"])
def test_nothing_of_it_is_left_when_a_backup_is_opened(
    clock: Clock, facts: PapersFacts, animations: str
) -> None:
    options = {"animations": animations, "sketches": EXAMPLES}
    alone = _moments(clock, (0, facts), (0.2, facts), **options)
    shown, *after = _moments(clock, (0, TO_OPEN), (0, facts), (0.2, facts), **options)
    # Not at once, and not a little later.
    assert after == alone
    assert shown.sees("Every page") and not after[0].sees("Every page")


def test_nothing_moves_while_nothing_is_open(clock: Clock) -> None:
    first, later = _moments(clock, (0, TO_OPEN), (0.7, TO_OPEN), sketches=EXAMPLES)
    assert first == later


# In the design that is set


def test_the_papers_look_as_the_design_prints_them() -> None:
    band = "#f2a20d"
    page, shard = (
        replace(SAMPLE_PAGE, band=band),
        replace(SAMPLE_PAGE, title="SHARD DOCUMENT", band="#3366cc"),
    )
    sketches = PaperSketches(first_page=page, page=page, shard=shard, signing_shard=shard)
    key = replace(_shard(1), kind="signing_shard", words=("Key shard 1",))
    # With room they have the titles that are printed, and else their short names.
    for size, words in (
        (LARGE, ("MAIN DOCUMENT", "SHARD DOCUMENT")),
        (USUAL, ("MAIN", "SHARD 3", "KEY SHARD 1")),
    ):
        seen = _drawn(_gathered(_shard(3), key, pages=2), size, sketches=sketches)
        assert {"#f2a20d", "#3366cc", "#ffffff"} <= seen.picture.colours(), size
        assert seen.sees(*words), size


@pytest.mark.parametrize("paper_size, ratio", [("A4", 297 / 210), ("LETTER", 11 / 8.5)])
def test_sketches_have_the_shape_of_the_paper(paper_size: str, ratio: float) -> None:
    sketches = sketch_papers("sentinel", paper_size)
    assert sketches.ratio == pytest.approx(ratio, rel=0.01)
    papers = (_page(1), _page(2), _shard(1), replace(_shard(1), kind="signing_shard"))
    assert all(sketches.of(paper, first=paper.number == 1) is not None for paper in papers)


def test_without_sketches_the_paper_is_a4() -> None:
    assert PaperSketches().ratio == pytest.approx(297 / 210)
    assert PaperSketches().of(_page(1), first=True) is None


# Every size


@pytest.mark.parametrize("size", [*ROOMS, (30, 6), (12, 5), (9, 3), (1, 1)], ids=size_id)
def test_the_paper_fills_its_room_exactly_whatever_it_shows(size: tuple[int, int]) -> None:
    wrong = _shard(2, fault=FROM_ANOTHER)
    many = [_shard(number) for number in range(3, 40)]
    note = "Any 9 of shards 2-12"
    cases = (
        PapersFacts(),
        PapersFacts(gathered=True),
        PapersFacts(_pages(300, without=4)),
        _gathered(places=("any shard",), note=note),
        _gathered(_shard(1), wrong, *many, places=("any shard",) * 50, note=note),
        _gathered(*many, wrong, wrong, *map(_coming, range(1, 9)), places=("any shard",) * 2),
        PapersFacts((_page(1, ODD_NAMES[1], tone="asks"),) * 300),
    )

    async def draw_all() -> None:
        papers = Papers()
        window = (max(size[0], 116), max(size[1] + 1, 34))
        async with stand(Container(papers), size=window) as opened:
            opened.desk.app.animation_level = "none"
            await _put_up(opened, papers, size)
            for facts in cases:
                for sketches in (PaperSketches(), PaperSketches(first_page=SAMPLE_PAGE)):
                    papers.facts, papers.sketches = facts, sketches
                    letters = [papers.render_line(y).text for y in range(papers.size.height)]
                    assert [cell_len(line) for line in letters] == [size[0]] * size[1]

    asyncio.run(draw_all())


# What moves


def _light_of(seen: Seen) -> int:
    """The first half line that has the light."""
    light = seen.colours["light"]
    return next(y for y, row in enumerate(seen.picture.halves) if row.count(light) > 5)


def test_a_light_goes_down_the_paper_that_is_read(clock: Clock) -> None:
    facts = _reading()
    seen = _moments(clock, *((time, facts) for time in (0, 0.3, 0.6, 0.9)))
    lines = [_light_of(moment) for moment in seen]
    assert lines == sorted(set(lines))


def test_the_print_shows_from_the_top_once_a_file_is_read(clock: Clock) -> None:
    def white(seen: Seen) -> int:
        return sum(row.count(seen.colours["paper"]) for row in seen.picture.halves)

    seen = _moments(clock, (0, _reading()), *((time, _reading("read")) for time in (1, 1.1, 2)))
    before, begins, half, done = map(white, seen)
    assert before == begins == 0 < half < done


def test_the_pages_come_together_before_the_words_show(clock: Clock) -> None:
    row, pile = PapersFacts(_pages(4)), _gathered(places=("any shard",), pages=4)
    before, begins, half, done = _moments(clock, (0, row), (1, pile), (1.1, pile), (3, pile))
    assert before.sees("9 codes")
    for moment in (begins, half):
        assert not moment.sees("any shard") and not moment.sees("4 pages")
    assert done.sees("✓ Backup 4 pages", "any shard")
    assert half.picture != begins.picture != done.picture


class RedBehind(Papers):
    """The papers in a theme that has red behind them."""

    DEFAULT_CSS = "RedBehind > .papers--behind { color: #ff0000; }"


def test_the_shadow_of_a_paper_on_its_way_has_the_colour_of_the_theme(clock: Clock) -> None:
    row, pile = PapersFacts(_pages(4)), _gathered(pages=4)
    _, on_its_way = _moments(clock, (0, row), (0.1, pile), kind=RedBehind)

    def is_red(colour: str) -> bool:
        red, green, blue = (int(colour[at : at + 2], 16) for at in (1, 3, 5))
        return red > 2 * max(green, blue)

    assert any(map(is_red, on_its_way.picture.colours()))


def test_papers_that_were_left_out_come_from_the_place_that_counts_them(clock: Clock) -> None:
    papers = (*_pages(300), _shard(1))
    row, pile = PapersFacts(papers), PapersFacts(papers, gathered=True, pages=300)
    before, begins, done = _moments(clock, (0, row), (1, pile), (3, pile))
    column, line = before.place_of("╭")
    was_there = before.picture.halves[2 * line + 1][column + 1]
    shard = begins.picture.halves[2 * line + 1][column + 1]
    assert before.sees("more") and not begins.sees("more")
    assert (was_there, shard) == (before.picture.halves[0][0], begins.colours["paper"])
    assert done.sees("300 pages", "✓ Shard 1") and len(done.papers) == 2


def test_one_light_crosses_all_papers_while_the_backup_is_unlocked(clock: Clock) -> None:
    facts = replace(_gathered(_shard(1), _shard(2)), unlocking=True)
    still = _drawn(replace(facts, unlocking=False)).picture.halves

    def lit(seen: Seen) -> list[int]:
        return sorted(
            {
                x
                for now, before in zip(seen.picture.halves, still, strict=True)
                for x, (colour, was) in enumerate(zip(now, before, strict=True))
                if colour != was
            }
        )

    _, *moments = _moments(clock, *((time, facts) for time in (0, 0.4, 0.8, 1.2)))
    middles = [sum(columns) / len(columns) for columns in map(lit, moments)]
    assert middles == sorted(set(middles))


@pytest.mark.parametrize(
    "facts",
    [
        _reading(),
        _reading("read"),
        replace(_gathered(_shard(1)), unlocking=True),
    ],
)
def test_without_animations_every_picture_is_the_finished_one(
    clock: Clock, facts: PapersFacts
) -> None:
    row = PapersFacts(_pages(2))
    _, first, later = _moments(clock, (0, row), (1, facts), (1.3, facts), animations="none")
    assert first == later


# Its panel


def test_the_panel_has_the_heading_of_the_papers() -> None:
    async def run(facts: PapersFacts) -> tuple[str, bool]:
        panel = PapersPanel()
        async with stand(panel) as opened:
            panel.facts = facts
            await opened.desk.until(lambda: opened.desk.sees(facts.title, facts.fact), "the words")
            return opened.desk.text, panel.has_class("-wrong")

    missing = PapersFacts(_pages(4, without=2), title="Pages", fact="27 of 36 codes", wrong=True)
    text, is_wrong = asyncio.run(run(missing))
    assert "page 2" in text and is_wrong
    text, is_wrong = asyncio.run(run(replace(missing, title="Reading", wrong=False)))
    assert "page 2" in text and not is_wrong
