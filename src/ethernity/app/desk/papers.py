"""The papers of a backup that is being opened: read one by one, gathered, and unlocked.

Before anything is open, a faint picture shows what it takes: every page, and the shards or the key.
While the files are read, each one is a small paper in a row, with a gap where a page is missing.
Once the backup is known its pages lie together as one pile, the shards lie beside it, and every
shard that is still needed has a free place. What there is no room for is counted.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import lru_cache
from math import ceil, inf
from typing import NamedTuple

from rich.cells import cell_len, set_cell_size
from rich.style import Style
from textual.app import ComposeResult
from textual.color import Color
from textual.containers import Horizontal, Vertical
from textual.geometry import Region
from textual.reactive import reactive
from textual.strip import Strip
from textual.timer import Timer
from textual.widget import Widget

from ethernity.app.desk.drawing import KEY_SIZE, draw_key
from ethernity.app.desk.parts import Words
from ethernity.app.desk.pictures import Canvas, Look, PageDrawing, PrintedPage, colours_of
from ethernity.app.desk.ways import Way, WayList
from ethernity.page_sizes import A4_HEIGHT_MM, A4_WIDTH_MM
from ethernity.render.types import ShardPosition
from ethernity.tasks.models import DocumentKind
from ethernity.tasks.page_sketch import PrintedDocument, page_sketch
from ethernity.tasks.papers import Needed, Paper, PaperKind, PapersFacts, Tone
from ethernity.tasks.shown_text import shown_text

# How long the light takes to go down a paper that is read, how long its print takes to show, and
# how long the papers take to come together, in seconds. Then how long the light takes to cross
# all papers while the backup is unlocked.
_SWEEP, _INK, _GATHER, _UNLOCK = 1.1, 0.4, 0.7, 1.6
# How strong the light is on the three lines above it.
_TRAIL = (0.4, 0.25, 0.12)
# Where the light stands in a picture that does not move.
_STILL_LIGHT = 0.65
# From this part of the way on, papers that come together lie where they belong.
_LANDED = 0.97
# A paper narrower than this is too small for a page drawing, and one this narrow has no label.
_DRAWN, _LABELLED = 8, 7
# The narrowest paper in a row. It is two lines high, so there is room for a mark on it.
_THINNEST = 3
# Lines under the large papers: two for their labels, one for the note, one free.
_BELOW = 4
# The narrowest large paper, and how many of them lie side by side at least.
_SMALLEST, _FEWEST = 9, 3
# How many pages show behind the first one at most, in columns of two.
_MOST_BEHIND = 4
# The key stands this much further right than the third paper of a row, as "or" is before it.
_AFTER_OR = 2
# How wide the light over all papers is to each side, and how strong in its middle.
_GLOW, _GLOW_STRENGTH = 8, 0.55
# How much of its colour a paper has that is wrong, or that was only partly read.
_TINT = 0.5
# How dark the shadow of a paper is that is on its way.
_SHADOW = 0.45
# From the least to the most that a paper wants to be seen.
_TONES: tuple[Tone, ...] = ("good", "quiet", "busy", "asks", "wrong")
# Which shards share a place when there are too many, in this order.
_SHARED: tuple[tuple[Tone, ...], ...] = (("good",), ("quiet", "busy"), ("asks", "wrong"))

_PARTS = (
    "paper",
    "ink",
    "behind",
    "waiting",
    "light",
    "good",
    "asks",
    "wrong",
    "label",
    "quiet",
    "name",
    "backup",
    "sheet",
    "key",
    "flag-ink",
    "veil",
    "passphrase",
)
_TITLES: dict[str, tuple[DocumentKind, str]] = {
    "page": ("backup", "MAIN"),
    "shard": ("sheet", "SHARD"),
    "signing_shard": ("signing_sheet", "KEY SHARD"),
}


@dataclass(frozen=True, slots=True)
class PaperSketches:
    """What the papers look like in the design that is set. None while nobody has looked."""

    first_page: PrintedPage | None = None
    page: PrintedPage | None = None
    shard: PrintedPage | None = None
    signing_shard: PrintedPage | None = None

    @property
    def ratio(self) -> float:
        """How much higher than wide the paper is."""

        page = self.first_page or self.page or self.shard
        if page is None:
            return A4_HEIGHT_MM / A4_WIDTH_MM
        return page.height_mm / page.width_mm

    def of(self, paper: Paper, *, first: bool) -> PrintedPage | None:
        if paper.kind == "page":
            return self.first_page if first else self.page
        return {"shard": self.shard, "signing_shard": self.signing_shard}.get(paper.kind)


class SeenDesign(NamedTuple):
    """What the papers look like, and in which design and on which paper size that is."""

    design: str
    paper_size: str
    sketches: PaperSketches


def sketch_papers(design: str, paper_size: str) -> PaperSketches:
    """Read what the papers look like in a design. That reads its files: call it from a worker."""

    place = ShardPosition(index=1, total=3, threshold=2)
    backup = PrintedDocument("backup", made_by="restore")
    return PaperSketches(
        first_page=page_sketch(design, paper_size, backup, 1, 3),
        page=page_sketch(design, paper_size, backup, 2, 3),
        shard=page_sketch(design, paper_size, PrintedDocument("sheet", "restore", sheet=place)),
        signing_shard=page_sketch(
            design, paper_size, PrintedDocument("signing_sheet", "restore", sheet=place)
        ),
    )


class _Colours(NamedTuple):
    """The colours of the papers. ``page`` has those that a page drawing needs."""

    page: Look
    waiting: Color
    light: Color
    good: Color
    asks: Color
    wrong: Color
    label: Color
    quiet: Color
    name: Color
    backup: Color
    sheet: Color
    key: Color
    flag_ink: Color
    # What lies over the papers that only show what a backup needs, and the key beside them.
    veil: Color
    passphrase: Color


class _Moment(NamedTuple):
    """How far everything that moves has come.

    - ``inked`` says for each paper how much of its print shows, from 0 to 1.
    - ``lights`` says where the light is on a paper that is being read, from 0 to 1.
    - ``gathered`` is how far the papers have come together, from 0 to 1.
    - ``unlock`` is where the light over all papers is, from 0 to 1. None while there is none.
    """

    inked: tuple[float, ...] = ()
    lights: tuple[float, ...] = ()
    gathered: float = 1.0
    unlock: float | None = None

    def ink_of(self, paper: int) -> float:
        return self.inked[paper] if paper < len(self.inked) else 1.0

    def light_of(self, paper: int) -> float:
        return self.lights[paper] if paper < len(self.lights) else _STILL_LIGHT


def _key_of(paper: Paper) -> object:
    """What stays the same about a paper from one moment to the next."""

    return paper.file or (paper.kind, paper.number)


def _is_printed(paper: Paper) -> bool:
    """Whether a paper shows what was read from it, also while it is read once more."""

    return paper.state == "read" or paper.tone not in ("busy", "quiet")


def _eased(part: float) -> float:
    part = min(1.0, max(0.0, part))
    return 1 - (1 - part) ** 3


def _lines_of(columns: int, ratio: float) -> int:
    """How many lines a paper of this width is high."""

    return max(2, round(columns * ratio / 2))


def _grid(
    count: int, width: int, height: int, ratio: float, *, label: int = 1
) -> tuple[list[Region], bool]:
    """Lay out the largest papers with which all fit, in half cells. Says whether with labels.

    ``label`` is how many lines there are below a paper. There are no places when not even the
    smallest papers all fit.
    """

    for labelled in (True, False):
        widest = min(max(30, width // 7), width)
        for columns in range(widest, _LABELLED if labelled else _THINNEST - 1, -1):
            gap = 3 if columns > _DRAWN else 1
            in_a_row = min(count, (width + gap) // (columns + gap))
            high = _lines_of(columns, ratio) + 1 + (label if labelled else 0)
            rows = ceil(count / in_a_row) if in_a_row else 0
            if not in_a_row or rows * high - 1 > height:
                continue
            gap = min(8, (width - in_a_row * columns) // (in_a_row - 1)) if in_a_row > 1 else 0
            left = (width - in_a_row * columns - gap * (in_a_row - 1)) // 2
            spare = height - (rows * high - 1)
            between = min(2, spare // rows) if rows > 1 else 0
            top = (spare - between * (rows - 1)) // 2
            return [
                Region(
                    left + (place % in_a_row) * (columns + gap),
                    2 * (top + (place // in_a_row) * (high + between)),
                    columns,
                    2 * _lines_of(columns, ratio),
                )
                for place in range(count)
            ], labelled
    return [], False


class _Spread(NamedTuple):
    """Where the papers lie side by side. ``more`` is the place that counts those left out."""

    places: Mapping[int, Region]
    labelled: bool = False
    more: Region | None = None

    def place_of(self, paper: int) -> Region:
        """Where a paper lies. One that is left out comes from the place that counts it."""

        return self.places.get(paper) or self.more or Region()


def _spread(papers: Sequence[Paper], width: int, height: int, ratio: float) -> _Spread:
    """Lay all papers side by side, or as many of the smallest as fit and a count of the rest."""

    label = 2 if any(paper.fault for paper in papers) else 1
    places, labelled = _grid(len(papers), width, height, ratio, label=label)
    if places or not papers:
        return _Spread(dict(enumerate(places)), labelled)
    lines = _lines_of(_THINNEST, ratio)
    most = (width + 1) // (_THINNEST + 1) * ((height + 1) // (lines + 1))
    places, labelled = _grid(most, width, height, ratio)
    if not places:
        return _Spread({})
    places, more = _with_a_count(places, len(papers))
    first = sorted(range(len(papers)), key=lambda index: _comes_after(papers[index]))
    return _Spread(dict(zip(sorted(first[: len(places)]), places, strict=True)), labelled, more)


def _comes_after(paper: Paper) -> int:
    """Which papers stay in view: what is missing or wrong, what is being read, then the rest."""

    if paper.kind == "gap" or paper.tone in ("asks", "wrong"):
        return 0
    return 1 if paper.state == "reading" else 2


def _with_a_count(places: Sequence[Region], count: int) -> tuple[Sequence[Region], Region]:
    """Join the last places of the last row until the number of papers left out fits in them."""

    row = [place for place in places if place.y == places[-1].y]
    joined = [row[-taken].union(row[-1]) for taken in range(1, len(row) + 1)]
    taken = next(
        (
            taken
            for taken, more in enumerate(joined, 1)
            if cell_len(_more(count - len(places) + taken)) <= _room_in(more)
        ),
        len(row),
    )
    return places[:-taken], joined[taken - 1]


def _first_words(paper: Paper) -> str:
    return shown_text(paper.words[0]) if paper.words else ""


def _more(count: int) -> str:
    return f"{count} more"


def _room_beside(width: int, edge: int) -> int:
    """How many large papers there is room for beside the pile."""

    return max(_FEWEST, (width - edge + 2) // (_SMALLEST + 2)) - 1


def _side_by_side(count: int, width: int, height: int, edge: int, ratio: float) -> list[Region]:
    """Lay a few large papers in one row. The first has ``edge`` columns of pages behind it.

    In a row of three, there is room for the smallest key in place of the third paper.
    """

    gap = 2 if count > 5 else 5 if width > 90 and count < 5 else 3
    room = width - gap * (count - 1) - edge
    columns = min(max(40, width // 4), room // count)
    last = _AFTER_OR + KEY_SIZE.width
    beside_key = (room - last) // 2
    has_room_for_key = count == 3 and beside_key >= _SMALLEST
    if has_room_for_key:
        columns = min(columns, beside_key)
    while columns > 4 and _lines_of(columns, ratio) + _BELOW > height:
        columns -= 1
    lines = _lines_of(columns, ratio)
    left = (room - count * columns) // 2
    if has_room_for_key:
        left = min(left, room - 2 * columns - last)
    top = max(0, (height - lines - _BELOW + 1) // 2)
    return [
        Region(left + place * (columns + gap) + edge * bool(place), 2 * top, columns, 2 * lines)
        for place in range(count)
    ]


def _place_of_key(room: Region, paper: Region) -> Region:
    """The largest key that is no wider than a paper and fits into the room, at its left.

    The smallest one can be wider than its paper. The place is empty when not even that fits.
    """

    if room.width < KEY_SIZE.width:
        return Region()
    large = max(KEY_SIZE.width, min(paper.width, room.width))
    height = max(
        lines
        for lines in range(KEY_SIZE.height, max(KEY_SIZE.height, paper.height) + 1, 2)
        if KEY_SIZE.width * lines <= large * KEY_SIZE.height
    )
    width = KEY_SIZE.width * height // KEY_SIZE.height
    return Region(room.x, paper.y + (paper.height - height) // 4 * 2, width, height)


def _between(one: Region, other: Region, part: float) -> Region:
    def mix(start: int, end: int) -> int:
        return round(start + (end - start) * part)

    return Region(
        mix(one.x, other.x),
        mix(one.y, other.y),
        mix(one.width, other.width),
        mix(one.height, other.height),
    )


def _that_fit(
    papers: Sequence[Paper], shards: Sequence[int], free: tuple[str, ...], room: int
) -> tuple[list[tuple[int, ...]], tuple[str, ...]]:
    """Choose which shards lie in each place, and the words of the free places.

    With too many, the free places become one first. Then the shards that are fine share a place,
    then those that wait, and the wrong ones only when it must be. No shard is ever left out.
    """

    if len(shards) + len(free) > room and len(free) > 1:
        free = (_more(len(free)),)
    left = room - len(free)
    alone, stacks = list(shards), []
    for tones in _SHARED:
        over = len(alone) + len(stacks) - left
        alike = [index for index in alone if papers[index].tone in tones]
        if over > 0 and len(alike) > 1:
            stack = _to_share(papers, alike, over + 1)
            alone = [index for index in alone if index not in stack]
            stacks.append(stack)
    if len(alone) + len(stacks) > left:
        return [tuple(shards)], free
    good = [stack for stack in stacks if papers[stack[0]].tone == "good"]
    others = [stack for stack in stacks if stack not in good]
    return [*good, *((index,) for index in alone), *others], free


def _to_share(papers: Sequence[Paper], alike: Sequence[int], count: int) -> tuple[int, ...]:
    """The shards that share a place. The one being read stays alone as long as it can."""

    if papers[alike[0]].tone in ("quiet", "busy"):
        # Those that are read last.
        alike = sorted(alike[::-1], key=lambda index: papers[index].state == "reading")
    return tuple(sorted(alike[:count]))


def _cut(words: str, room: int) -> str:
    """The words, or as much of them as fits in this many cells."""

    return words if cell_len(words) <= room else set_cell_size(words, max(0, room))


def _first_that_fits(choices: Sequence[str], room: int) -> str:
    """The first of them that fits, or else as much of the last as does."""

    fitting = (words for words in choices if cell_len(words) <= room)
    return next(fitting, _cut(choices[-1], room) if choices else "")


def _room_in(place: Region) -> int:
    """How many cells the words in a free place can take in one line."""

    inner = place.width - 2
    return inner - (inner > 6)


def _in_lines(words: str, room: int) -> tuple[str, ...]:
    """Write the words of a free place in one line or two, or only their last word."""

    if cell_len(words) <= room:
        return (words,)
    parts = words.split(" ")
    halves = [(" ".join(parts[:cut]), " ".join(parts[cut:])) for cut in range(1, len(parts))]
    even = min(halves, key=lambda lines: max(map(cell_len, lines)), default=("", ""))
    if halves and max(map(cell_len, even)) <= room:
        return even
    return (parts[-1],) if cell_len(parts[-1]) <= room else ()


class _PapersDrawing:
    """Draws the papers on a canvas, in a row or gathered."""

    def __init__(
        self,
        canvas: Canvas,
        facts: PapersFacts,
        sketches: PaperSketches,
        look: _Colours,
        moment: _Moment,
    ) -> None:
        self.canvas = canvas
        self.facts = facts
        self.papers = facts.papers
        self.sketches = sketches
        self.look = look
        self.moment = moment
        self.width, self.height = canvas.area.width, canvas.area.height // 2
        self.ratio = sketches.ratio
        pages = [index for index, paper in enumerate(self.papers) if paper.kind == "page"]
        self.first_page = pages[0] if pages else None

    def draw(self) -> None:
        if self.facts.needed is not None:
            self._draw_needed(self.facts.needed)
            return
        spread = _spread(self.papers, self.width, self.height, self.ratio)
        if self.facts.gathered:
            self._draw_gathered(spread)
            return
        for index, place in spread.places.items():
            paper = self.papers[index]
            self._paper(index, place)
            if paper.tone == "asks":
                self._flag(place, "!" if spread.labelled else f"! {_first_words(paper)}")
            if spread.labelled:
                self._label(place, paper)
        if spread.more is not None:
            self._count(spread.more, spread.places)

    def _count(self, place: Region, drawn: Mapping[int, Region]) -> None:
        """Say how many papers there was no room for, in the colour of what is among them."""

        others = [paper for index, paper in enumerate(self.papers) if index not in drawn]
        if any(paper.tone == "wrong" for paper in others):
            colour = self.look.wrong
        elif any(paper.kind == "gap" or paper.tone == "asks" for paper in others):
            colour = self.look.asks
        else:
            colour = self.look.label
        self._slot(place, _more(len(others)), colour)

    # What it takes to open a backup

    def _draw_needed(self, needed: Needed) -> None:
        """Draw every page, and the shards or the key.

        The papers lie where those of a backup lie as long as one more shard is enough, or no
        shard is there yet: a pile of pages, and the first shard beside it. The key is about
        where the second one will be. A row of more shards has smaller papers.
        """

        page, shard = self.sketches.first_page, self.sketches.shard
        pages, shards, _ = _side_by_side(3, self.width, self.height, _MOST_BEHIND, self.ratio)
        if page is None or shard is None or pages.width < _DRAWN:
            # While the design is still being read, too: the print would show after its paper.
            return
        after_pages = self._example(page, "page", pages, columns=_MOST_BEHIND)
        after_shards = self._example(shard, "shard", shards, columns=1)
        middle = pages.y + 2 * ((pages.height // 2 - 1) // 2)
        free = (shards.x - after_pages - 1) // 2
        self.canvas.write(after_pages + free, middle, "+", self.look.label)
        self._name(pages, needed.pages)
        self._name(shards, needed.shards)

        left = after_shards + free + len("or") + free
        key = _place_of_key(Region(left, pages.y, self.width - left, pages.height), pages)
        if key:
            self.canvas.write(after_shards + free, middle, "or", self.look.label)
            draw_key(self.canvas, key, self.look.page.ground + self.look.passphrase)
            self._name(Region(key.x, pages.y, key.width, pages.height), needed.passphrase)

    def _example(self, page: PrintedPage, kind: PaperKind, place: Region, *, columns: int) -> int:
        """Draw a faint paper with others behind it. Returns the column after them."""

        document, title = _TITLES[kind]
        drawing = PageDrawing(self.canvas, place, 0, self.look.page, under_veil=True)
        drawing.draw(page, title, 0, kind=document)
        self._edge(place, 2 * columns)
        all_of_it = Region(place.x, place.y, place.width + columns, place.height)
        self.canvas.shade(all_of_it, self.look.veil)
        return all_of_it.right

    def _name(self, place: Region, words: str) -> None:
        self.canvas.write(
            place.x + (place.width - cell_len(words)) // 2, place.bottom, words, self.look.name
        )

    # The papers together

    def _draw_gathered(self, spread: _Spread) -> None:
        papers = self.papers
        pages = [index for index, paper in enumerate(papers) if paper.kind in ("page", "empty")]
        shards = [index for index, paper in enumerate(papers) if index not in pages]
        behind = max(0, (self.facts.pages or len(pages)) - 1)
        edge = min(_MOST_BEHIND, ceil(behind / 2))
        beside, free = _that_fit(papers, shards, self.facts.places, _room_beside(self.width, edge))
        lit = 1 + len(beside)
        large = self._row_of(lit + len(free), edge)
        part = self.moment.gathered
        landed = part > _LANDED

        if landed:
            self._free_places(large[lit:], free, below=large[0].bottom)
        self._pile(pages, spread, large[0], part)
        if landed:
            self._edge(large[0], min(2 * edge, behind))
            self._label_pile(large[0])
        alone = {papers[stack[0]].tone for stack in beside if len(stack) == 1}
        for stack, target in zip(beside, large[1:lit], strict=True):
            # Of several shards in one place, the one to see is on top.
            top = max(stack, key=lambda index: (_TONES.index(papers[index].tone), index))
            place = target
            if len(stack) == 1:
                place = _between(spread.place_of(top), target, part)
                if not landed:
                    self._shadow(place)
            self._paper(top, place)
            if landed:
                after = min((other.x for other in large if other.x > place.x), default=self.width)
                paper = papers[top] if len(stack) == 1 else self._as_one(stack, top, alone)
                self._label(place, paper, room=after - place.x - 1)
        if landed and self.moment.unlock is not None:
            self._light_over(large[:lit], self.moment.unlock)

    def _row_of(self, count: int, edge: int) -> list[Region]:
        """The places for the pile and for what lies beside it. A pile alone is in the middle.

        A pile with one thing beside it lies where it does with two, however many pages it has.
        So it stays in its place from the start until the last shard, when two are enough.
        """

        if count not in (2, 3):
            return _side_by_side(count, self.width, self.height, edge, self.ratio)
        return _side_by_side(3, self.width, self.height, _MOST_BEHIND, self.ratio)[:count]

    def _as_one(self, stack: Sequence[int], top: int, alone: Collection[Tone]) -> Paper:
        """Several shards that share a place, with their count and what is wrong with all."""

        count, paper = len(stack), self.papers[top]
        alike = next(tones for tones in _SHARED if paper.tone in tones)
        others = paper.tone != "good" and any(tone in alike for tone in alone)
        words = _more(count) if others else f"{count} shards"
        faults = [self.papers[index].fault for index in stack]
        same = tuple(why for why in paper.fault if all(why in fault for fault in faults))
        return replace(paper, words=(words, str(count)), fault=same)

    def _pile(self, pages: Sequence[int], spread: _Spread, target: Region, part: float) -> None:
        """Draw the pages on their way to one pile. The first is drawn last, so it lies on top."""

        landed = part > _LANDED
        if not pages:
            self._printed(Paper(None, "page"), target, 0, first=True)
            return
        for depth, index in reversed(list(enumerate(pages))):
            if depth and (landed or index not in spread.places):
                continue
            place = _between(spread.place_of(index), target, part)
            if not landed:
                self._shadow(place)
            self._paper(index, place)

    def _label_pile(self, place: Region) -> None:
        pages = self.facts.pages
        counted = (f"Backup {pages} pages", f"{pages} pages") if pages else ()
        self._write_label(place, "✓", self.look.good, (*counted, "Backup"), self.look.name)

    def _free_places(self, places: Sequence[Region], free: Sequence[str], *, below: int) -> None:
        for place, words in zip(places, free, strict=True):
            self._slot(place, words, self.look.asks)
        note = _cut(self.facts.note, self.width)
        if places and note:
            middle = (places[0].x + places[-1].right) // 2
            x = max(0, min(middle - cell_len(note) // 2, self.width - cell_len(note)))
            self.canvas.write(x, below + 4, note, self.look.asks)

    def _edge(self, place: Region, stripes: int) -> None:
        """Draw the pages behind the first one, as the app draws them while it makes a backup."""

        paper, shadow = self.look.page.paper, self.look.page.shadow
        gap = paper.blend(shadow, 0.85)
        colours = [
            (gap if stripe % 2 == 0 else paper).blend(shadow, 0.1 + 0.4 * stripe / stripes)
            for stripe in range(stripes)
        ]
        colours += [self.look.page.ground] * (stripes % 2)
        for column in range(len(colours) // 2):
            x = place.right + column
            self.canvas.fill(Region(x, place.y, 1, place.height), colours[2 * column + 1])
            for y in range(place.y, place.bottom, 2):
                self.canvas.write(x, y, "▌", colours[2 * column])

    def _light_over(self, places: Sequence[Region], part: float) -> None:
        """One light over all papers together: they open the backup only together."""

        left, right = places[0].x, places[-1].right
        middle = left + int(part * (right - left + 2 * _GLOW)) - _GLOW
        for away in range(1 - _GLOW, _GLOW):
            x = middle + away
            strength = _GLOW_STRENGTH * (1 - abs(away) / _GLOW)
            for place in places:
                if place.x <= x < place.right:
                    column = Region(x, place.y, 1, place.height)
                    self.canvas.shade(column, self.look.light.with_alpha(strength))

    # One paper

    def _paper(self, index: int, place: Region) -> None:
        paper = self.papers[index]
        blank = self.look.page.paper.blend(self.look.page.shadow, 0.12)
        if paper.kind == "gap":
            self._slot(place, _first_words(paper), self.look.asks)
        elif paper.state == "waiting":
            self.canvas.fill(place, self.look.waiting)
        elif paper.state == "reading" and paper.tone == "busy":
            self.canvas.fill(place, blank)
            self._light(place, self.moment.light_of(index))
        else:
            self._printed(paper, place, index, first=index == self.first_page)
            shown = 2 * round(place.height * self.moment.ink_of(index) / 2)
            if shown < place.height:
                rest = Region(place.x, place.y + shown, place.width, place.height - shown)
                self.canvas.fill(rest, blank)
            if paper.tone == "wrong":
                self.canvas.shade(place, self.look.wrong.with_alpha(_TINT))
            elif paper.tone == "asks":
                self.canvas.shade(place, self.look.asks.with_alpha(_TINT))
            if paper.state == "reading":
                self._light(place, self.moment.light_of(index))

    def _printed(self, paper: Paper, place: Region, seed: int, *, first: bool) -> None:
        """Draw a paper that was read: as its page in the design, or plain when it is too small."""

        if paper.kind == "page" and paper.number is not None:
            first = paper.number == 1
        sketch = self.sketches.of(paper, first=first)
        titled = _TITLES.get(paper.kind)
        if sketch is None or titled is None or (paper.kind != "page" and paper.number is None):
            self.canvas.fill(place, self.look.page.paper)
            return
        kind, title = titled
        if place.width >= _DRAWN:
            name = title if paper.kind == "page" else f"{title} {paper.number}"
            PageDrawing(self.canvas, place, 0, self.look.page).draw(sketch, name, seed, kind=kind)
            return
        own = self.look.page.paper if sketch.paper is None else Color.parse(sketch.paper)
        self.canvas.fill(place, own)
        colours = {"backup": self.look.backup, "sheet": self.look.sheet}
        top = Region(*place.offset, place.width, 1)
        self.canvas.fill(top, colours.get(kind, self.look.key))

    def _flag(self, place: Region, words: str) -> None:
        """Mark a paper across its middle with these words, or with the first of them."""

        words = _first_that_fits((words, words[:1]), place.width)
        line = place.y + 2 * ((place.height // 2 - 1) // 2)
        self.canvas.fill(Region(place.x, line, place.width, 2), self.look.asks)
        start = place.x + (place.width - cell_len(words)) // 2
        self.canvas.write(start, line, words, self.look.flag_ink, bold=True)

    def _light(self, place: Region, part: float) -> None:
        lines = place.height // 2
        line = place.y + 2 * min(lines - 1, int(part * lines))
        for above, strength in enumerate(_TRAIL, 1):
            trail = Region(place.x, line - 2 * above, place.width, 2).intersection(place)
            self.canvas.shade(trail, self.look.light.with_alpha(strength))
        self.canvas.fill(Region(place.x, line, place.width, 2), self.look.light)

    def _shadow(self, place: Region) -> None:
        self.canvas.shade(place.translate((1, 1)), self.look.page.shadow.with_alpha(_SHADOW))

    def _slot(self, place: Region, words: str, colour: Color) -> None:
        """Draw a free place: a dashed frame with what belongs there."""

        inner = place.width - 2
        if inner < 1:
            self.canvas.fill(place, colour)
            return
        x, top, bottom = place.x, place.y, place.bottom - 2
        self.canvas.write(x, top, f"╭{'╌' * inner}╮", colour)
        for y in range(top + 2, bottom, 2):
            self.canvas.write(x, y, "╎", colour)
            self.canvas.write(place.right - 1, y, "╎", colour)
        self.canvas.write(x, bottom, f"╰{'╌' * inner}╯", colour)
        lines = _in_lines(words, _room_in(place))
        middle = top + 2 * ((place.height // 2 - len(lines)) // 2)
        for line, part in enumerate(lines):
            start = x + 1 + (inner - cell_len(part)) // 2
            self.canvas.write(start, middle + 2 * line, part, colour, bold=True)

    # What stands below a paper

    def _label(self, place: Region, paper: Paper, *, room: int | None = None) -> None:
        """Write what a paper is, and below it why it is not used. ``room`` is for that line."""

        look = self.look
        if paper.kind == "gap" or not (paper.words or paper.fault):
            return
        if paper.kind == "empty" and paper.tone != "wrong":
            mark, ink, colour = "·", look.quiet, look.quiet
        else:
            is_shard = paper.kind != "page"
            mark, ink, colour = {
                "quiet": (" ", look.quiet, look.quiet),
                "busy": ("■", look.light, look.name),
                "good": ("✓", look.good, look.name if is_shard else look.label),
                "asks": ("!", look.asks, look.asks),
                "wrong": ("×", look.wrong, look.wrong),
            }[paper.tone]
        # A file name can have codes in it that the terminal would follow.
        self._write_label(place, mark, ink, tuple(map(shown_text, paper.words)), colour)
        if paper.fault:
            room = place.width + 1 if room is None else room
            words = _first_that_fits(paper.fault, room)
            self.canvas.write(place.x, place.bottom + 2, words, look.label)

    def _write_label(
        self, place: Region, mark: str, ink: Color, words: Sequence[str], colour: Color
    ) -> None:
        room = place.width - 1
        self.canvas.write(place.x, place.bottom, mark, ink)
        self.canvas.write(place.x + 2, place.bottom, _first_that_fits(words, room), colour)


@lru_cache(maxsize=8)
def _draw_papers(
    facts: PapersFacts,
    sketches: PaperSketches,
    width: int,
    height: int,
    look: _Colours,
    moment: _Moment,
) -> tuple[Strip, ...]:
    canvas = Canvas(width, height, look.page.ground)
    if width >= 10 and height >= 4 and (facts.papers or facts.gathered or facts.needed):
        _PapersDrawing(canvas, facts, sketches, look, moment).draw()
    return canvas.strips()


class Papers(Widget):
    """The papers of the backup, as large as there is room for.

    What moves follows what was read: a light goes down a paper while its file is read, its print
    shows when it was, and one light crosses all papers while the backup is unlocked. With
    animations off, every picture is the finished one.
    """

    COMPONENT_CLASSES = {f"papers--{part}" for part in _PARTS}
    DEFAULT_CSS = """
    Papers {
        width: 1fr;
        height: 1fr;

        & > .papers--paper {
            color: $paper;
        }
        & > .papers--ink {
            color: $paper-ink;
        }
        & > .papers--flag-ink {
            color: $ink;
        }
        & > .papers--behind, & > .papers--quiet {
            color: $dim;
        }
        & > .papers--waiting {
            color: $raised;
        }
        & > .papers--light {
            color: $accent;
        }
        & > .papers--good {
            color: $success;
        }
        & > .papers--asks {
            color: $warning;
        }
        & > .papers--wrong {
            color: $error;
        }
        & > .papers--label {
            color: $muted;
        }
        & > .papers--name {
            color: $foreground;
        }
        & > .papers--backup {
            color: $doc-backup;
        }
        & > .papers--sheet {
            color: $doc-sheet;
        }
        & > .papers--key {
            color: $doc-key;
        }
        & > .papers--veil {
            color: $unchecked 70%;
        }
        & > .papers--passphrase {
            color: $dim 60%;
        }
    }
    """
    ALLOW_SELECT = False

    facts: reactive[PapersFacts] = reactive(PapersFacts())
    sketches: reactive[PaperSketches] = reactive(PaperSketches())

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        super().__init__()
        self._clock = clock
        # When each paper came to the state it is in, when its print began to show, and when
        # the papers were gathered.
        self._since: dict[object, tuple[str, float]] = {}
        self._printed_at: dict[object, float] = {}
        self._gathered_at = self._unlocking_at = -inf
        self._moment = _Moment()
        self._ticks: Timer | None = None

    def on_mount(self) -> None:
        self._ticks = self.set_interval(1 / 24, self.step_on, pause=True)
        self.step_on()

    def watch_facts(self, before: PapersFacts, facts: PapersFacts) -> None:
        now = self._clock()
        since, printed_at = {}, {}
        for paper in facts.papers:
            key = _key_of(paper)
            state, began = self._since.get(key, ("", now))
            since[key] = (paper.state, began if state == paper.state else now)
            if _is_printed(paper):
                # A paper that is first seen with its print has had it all along.
                printed_at[key] = self._printed_at.get(key, now if key in self._since else -inf)
        self._since, self._printed_at = since, printed_at
        if not facts.gathered or not before.papers:
            self._gathered_at = -inf
        elif not before.gathered:
            self._gathered_at = now
        if facts.unlocking and not before.unlocking:
            self._unlocking_at = now
        self.step_on()

    def step_on(self) -> None:
        """Show the papers as they are now, and go on as long as something moves."""

        now = self._clock()
        still = self.app.animation_level == "none"
        self._moment, moves = (_Moment(), False) if still else self._moment_at(now)
        if self._ticks is not None:
            if moves:
                self._ticks.resume()
            else:
                self._ticks.pause()
        self.refresh()

    def _moment_at(self, now: float) -> tuple[_Moment, bool]:
        facts = self.facts
        keys = [_key_of(paper) for paper in facts.papers]
        printed = [now - self._printed_at.get(key, -inf) for key in keys]
        read = [now - self._since[key][1] if key in self._since else inf for key in keys]
        moment = _Moment(
            inked=tuple(_eased(age / _INK) for age in printed),
            lights=tuple((age / _SWEEP) % 1 if age < inf else _STILL_LIGHT for age in read),
            gathered=_eased((now - self._gathered_at) / _GATHER),
            unlock=((now - self._unlocking_at) / _UNLOCK) % 1 if facts.unlocking else None,
        )
        reading = any(paper.state == "reading" for paper in facts.papers)
        showing = any(age < _INK for age in printed)
        moves = facts.unlocking or reading or showing or now - self._gathered_at < _GATHER
        return moment, moves

    def render_line(self, y: int) -> Strip:
        width, height = self.size
        ground = self.background_colors[1]
        if not 0 <= y < height:
            return Strip.blank(width, Style(bgcolor=ground.rich_color))
        paper, ink, behind, *others = colours_of(self, [f"papers--{part}" for part in _PARTS])
        look = _Colours(Look(ground, paper, ink, behind), *others)
        return _draw_papers(self.facts, self.sketches, width, height, look, self._moment)[y]


class PapersPanel(Vertical):
    """In place of a task while a backup is read and unlocked: its papers, and what helps."""

    ways: reactive[tuple[Way, ...]] = reactive(())
    facts: reactive[PapersFacts] = reactive(PapersFacts())
    sketches: reactive[PaperSketches] = reactive(PaperSketches())

    title: reactive[str] = reactive("Reading")
    fact: reactive[str] = reactive("")

    def compose(self) -> ComposeResult:
        with Vertical(classes="slab"):
            with Horizontal(classes="slab-head"):
                yield Words(classes="slab-title").data_bind(words=PapersPanel.title)
                with Horizontal(classes="fact"):
                    yield Words().data_bind(words=PapersPanel.fact)
            yield Papers().data_bind(PapersPanel.facts, PapersPanel.sketches)
            yield WayList().data_bind(PapersPanel.ways)

    def watch_facts(self, facts: PapersFacts) -> None:
        self.title, self.fact = facts.title, facts.fact
        self.set_class(facts.wrong, "-wrong")
        self.set_class(facts.gathered, "-gathered")
        self.set_class(facts.needed is not None, "-needed")


__all__ = ["PaperSketches", "Papers", "PapersPanel", "SeenDesign", "sketch_papers"]
