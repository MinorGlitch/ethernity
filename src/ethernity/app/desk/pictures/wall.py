"""The documents of one run, each shown as a labelled pile of pages."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from math import ceil
from typing import Literal, NamedTuple, TypeAlias, get_args

from rich.style import Style
from textual.color import Color
from textual.geometry import Region, Size
from textual.reactive import reactive
from textual.strip import Strip
from textual.widget import Widget

from ethernity.app.desk.pictures.canvas import Canvas, colours_of
from ethernity.app.desk.pictures.layout import page_rows
from ethernity.app.desk.pictures.page import (
    Document,
    Look,
    PageDrawing,
    PassphraseLook,
    number_words,
)
from ethernity.jobs.shared.documents import DocumentKind

# How the pile of one PDF looks. Before a run and during it:
# - "empty": it is not made yet.
# - "preparing": it is being made now.
# - "checking": it is made, and is being read back now.
# - "inked": what it will look like, or what was made.
# - "checked": it is made and was read back without a fault.
# - "given up": it was checked, but the run is stopping and will not keep it.
# After a run that saved nothing:
# - "failed": the one that the run failed at.
# - "unsaved": it was made, but is not kept.
# - "unmade": the run ended before it was made.
PaperState: TypeAlias = Literal[
    "empty",
    "preparing",
    "checking",
    "inked",
    "checked",
    "given up",
    "failed",
    "unsaved",
    "unmade",
]


@dataclass(frozen=True, slots=True, kw_only=True)
class Pile:
    """A document on the wall, with the words below it. The short ones are for a narrow pile."""

    document: Document
    label: str
    short_label: str
    state: PaperState = "inked"


# The narrowest paper on a wall. When not all of them fit at this size, the wall gets higher.
_NARROWEST = 10
# How much wider than its paper the thickest pile can be, when there is much room and when there
# is little. Much is only taken when the papers get hardly smaller by it.
_THICK, _THIN, _HARDLY = 1.2, 0.45, 0.85
# How many columns are between two piles, and how many empty lines between two rows of them.
_NEAREST, _FARTHEST = 3, 8
_LINES_BETWEEN = 2
# The bar across the pile that is being checked: where it is, as a part of the height of the paper,
# and how much of its colour is on the lines above it, from the bar on.
LIGHT_PLACE, LIGHT_TRAIL = 0.65, (0.4, 0.25, 0.12)
# How far a pile that is not kept has faded.
_FADED: Mapping[PaperState, float] = {"given up": 0.62, "unsaved": 0.8}
_WALL_PARTS = (
    *("paper", "ink", "behind", "empty", "empty-behind", "unchecked", "unchecked-card"),
    *("unread", "given-up", "label", "empty-label", "making-label", "making", "checked"),
    *("failed", "warning", "warning-ink"),
)
_KINDS: tuple[DocumentKind, ...] = get_args(DocumentKind)


class WallLook(NamedTuple):
    """The colours of a wall. ``kinds`` has one for each kind of document, in their order."""

    page: Look
    empty: Color
    empty_behind: Color
    # What lies over a page, and over a small card for one, that nobody has checked yet.
    unchecked: Color
    unchecked_card: Color
    # What paper that waits, and paper that is not kept, fades towards on a light desk. Both are
    # transparent on a dark one, where paper goes towards what is behind it.
    unread: Color
    given_up: Color
    label: Color
    empty_label: Color
    making_label: Color
    making: Color
    checked: Color
    failed: Color
    warning: Color
    warning_ink: Color
    kinds: tuple[Color, ...]

    @property
    def passphrase(self) -> PassphraseLook:
        return PassphraseLook(self.warning, self.warning_ink)

    def of_kind(self, kind: DocumentKind) -> Color:
        return self.kinds[_KINDS.index(kind)]


class _WallSize(NamedTuple):
    """The size of a paper in cells, and how many pages one stripe at the edge of a pile is."""

    columns: int
    lines: int
    pages: int

    def stripes(self, pile: Pile) -> int:
        return ceil(((pile.document.pages or 1) - 1) / self.pages)

    def pile_width(self, pile: Pile) -> int:
        """The paper and its edge, where a cell has two stripes."""
        return self.columns + ceil(self.stripes(pile) / 2)

    def width(self, pile: Pile) -> int:
        return max(self.pile_width(pile), len(_label_words(pile, pile.short_label)))

    def height(self, rows: Sequence[Sequence[Pile]]) -> int:
        """The lines that these rows need at least, each with a line of labels."""
        return max(0, len(rows) * (self.lines + 2) - 1)


def _label_words(pile: Pile, label: str) -> str:
    """The words below a pile, with the least room between them."""
    return " ".join(("■", label, *_page_words(pile)))


def _page_words(pile: Pile) -> tuple[str, ...]:
    pages = pile.document.pages
    return (f"{pages} pages",) if pages is not None and pages > 1 else ()


def _in_rows(piles: Sequence[Pile], size: _WallSize, width: int) -> list[list[Pile]]:
    rows: list[list[Pile]] = []
    free = 0
    for pile in piles:
        needed = size.width(pile) + _NEAREST
        if not rows or needed > free:
            rows.append([])
            free = width + _NEAREST
        rows[-1].append(pile)
        free -= needed
    return rows


def _wall_size(piles: Sequence[Pile], width: int, height: int) -> _WallSize:
    """Find the largest papers with which all piles fit, or the smallest when none do."""

    ratio = max(pile.document.page.height_mm / pile.document.page.width_mm for pile in piles)
    behind = max((pile.document.pages or 1) - 1 for pile in piles)

    def size(columns: int, thickness: float) -> _WallSize:
        stripes = 2 * thickness * columns
        return _WallSize(columns, page_rows(columns, ratio) // 2, max(1, ceil(behind / stripes)))

    def largest(thickness: float) -> _WallSize:
        for columns in range(width, _NARROWEST, -1):
            tried = size(columns, thickness)
            if (
                all(tried.width(pile) <= width for pile in piles)
                and tried.height(_in_rows(piles, tried, width)) <= height
            ):
                return tried
        return size(_NARROWEST, thickness)

    thick, thin = largest(_THICK), largest(_THIN)
    return thick if thick.columns >= _HARDLY * thin.columns else thin


@lru_cache(maxsize=16)
def _draw_wall(
    piles: tuple[Pile, ...], planned: bool, width: int, height: int, look: WallLook
) -> tuple[Strip, ...]:
    canvas = Canvas(width, height, look.page.ground)
    # A column on each side is for the mark around a pile.
    room = width - 2
    size = _wall_size(piles, room, height)
    rows = _in_rows(piles, size, room)
    spare = height - size.height(rows)
    between = min(_LINES_BETWEEN, 1 + spare // len(rows))
    gaps = [_gap(row, size, room) for row in rows]
    widest = max(
        sum(map(size.width, row)) + gap * (len(row) - 1)
        for row, gap in zip(rows, gaps, strict=True)
    )
    left = 1 + max(0, room - widest) // 2
    y = max(0, spare - (between - 1) * (len(rows) - 1) + 1) // 2
    seeds = iter(range(len(piles)))
    for row, gap in zip(rows, gaps, strict=True):
        x = left
        for pile in row:
            _PileDrawing(canvas, x, y, size, look).draw(pile, next(seeds), planned=planned)
            x += size.width(pile) + gap
        y += size.lines + 1 + between
    return canvas.strips()


def _gap(row: Sequence[Pile], size: _WallSize, room: int) -> int:
    """How far apart the piles of a row are."""
    if len(row) == 1:
        return _NEAREST
    return min(_FARTHEST, (room - sum(map(size.width, row))) // (len(row) - 1))


class _PileDrawing:
    """Draws one pile and its label into its place on the wall."""

    def __init__(self, canvas: Canvas, x: int, y: int, size: _WallSize, look: WallLook) -> None:
        self.canvas = canvas
        self.x = x
        self.lines = range(2 * y, 2 * (y + size.lines), 2)
        self.area = Region(x, 2 * y, size.columns, 2 * size.lines)
        self.size = size
        self.look = look

    def draw(self, pile: Pile, seed: int, *, planned: bool) -> None:
        look = self.look
        if pile.state in ("empty", "preparing"):
            self.canvas.fill(self.area, look.empty)
            self._draw_edge(pile, look.empty, look.empty_behind, darker=0)
        elif pile.state == "unmade":
            self._draw_outline(pile)
        else:
            self._draw_page(pile, seed, planned)
        if pile.state == "checking":
            self._draw_bar(pile)
        elif pile.state == "failed":
            for x, bar in ((self.x - 1, "▐"), (self.x + self.size.pile_width(pile), "▌")):
                for y in self.lines:
                    self.canvas.write(x, y, bar, look.failed)
        elif pile.state in _FADED:
            towards = look.page.ground + look.given_up
            self.canvas.shade(self._whole(pile), towards.with_alpha(_FADED[pile.state]))
        self._draw_label(pile)

    def _whole(self, pile: Pile) -> Region:
        """The place of the paper together with its edge."""
        return Region(*self.area.offset, self.size.pile_width(pile), self.area.height)

    def _draw_page(self, pile: Pile, seed: int, planned: bool) -> None:
        document, look = pile.document, self.look.page
        drawing = PageDrawing(self.canvas, self.area, 0, look)
        number: tuple[str, ...] = ()
        if drawing.wide:
            # Nobody has to guess whether one page is one.
            unsure = planned and document.pages != 1
            number = number_words(1, document.pages, planned=unsure)
        drawing.draw(
            document.page,
            document.name,
            seed,
            kind=document.kind,
            number=number,
            passphrase=self.look.passphrase if document.holds_passphrase else None,
        )
        own = document.page.paper
        paper = look.paper if own is None else Color.parse(own)
        self._draw_edge(pile, paper, paper.blend(look.shadow, 0.85))

    def _draw_bar(self, pile: Pile) -> None:
        """Draw a bar with a line in it across the pile, and its light on the lines above."""

        whole, look = self._whole(pile), self.look
        bar = self.lines[int(LIGHT_PLACE * len(self.lines))]
        for above, strength in enumerate(LIGHT_TRAIL, 1):
            line = Region(whole.x, bar - 2 * above, whole.width, 2)
            self.canvas.shade(line.intersection(whole), look.making.with_alpha(strength))
        self.canvas.fill(Region(whole.x, bar, whole.width, 2), look.making)
        self.canvas.write(whole.x, bar, "━" * whole.width, look.making_label)

    def _draw_outline(self, pile: Pile) -> None:
        """Draw where the paper would be, and every other line of the pages behind it."""

        colour, inner = self.look.empty_behind, self.area.width - 2
        self.canvas.write(self.x, self.lines[0], f"╭{'╌' * inner}╮", colour)
        for y in self.lines[1:-1]:
            self.canvas.write(self.x, y, f"╎{' ' * inner}╎", colour)
        self.canvas.write(self.x, self.lines[-1], f"╰{'╌' * inner}╯", colour)
        behind = "▌" * (self.size.pile_width(pile) - self.area.width)
        for y in self.lines[1:-1:2]:
            self.canvas.write(self.area.right, y, behind, colour)

    def _draw_edge(self, pile: Pile, paper: Color, gap: Color, *, darker: float = 0.4) -> None:
        """Draw the pages behind as stripes, by turns light and dark, and darker further back.

        The shadow is lighter than a pile that waits, so that one stays the same to its end.
        """

        stripes = self.size.stripes(pile)
        colours = [
            (gap if stripe % 2 else paper).blend(
                self.look.page.shadow, 0.1 + darker * stripe / stripes
            )
            for stripe in range(stripes)
        ]
        # The last cell can have only one.
        colours += [self.look.page.ground] * (stripes % 2)
        for column in range(len(colours) // 2):
            light, dark = colours[2 * column : 2 * column + 2]
            x = self.area.right + column
            self.canvas.fill(Region(x, self.area.y, 1, self.area.height), dark)
            for y in self.lines:
                self.canvas.write(x, y, "▌", light)

    def _draw_label(self, pile: Pile) -> None:
        look, room = self.look, self.size.width(pile)
        kind = look.of_kind(pile.document.kind)
        # The mark, its colour, that of the name, and that of the count.
        mark, mark_ink, name_ink, usual = {
            "empty": ("■", look.empty_label, look.empty_label, look.empty_label),
            "preparing": ("■", kind, look.making_label, look.label),
            "checking": ("■", kind, look.making_label, look.label),
            "inked": ("■", kind, look.label, look.label),
            "checked": ("✓", look.checked, look.label, look.label),
            "given up": ("✓", look.empty_label, look.empty_label, look.empty_label),
            "failed": ("×", look.failed, look.failed, look.label),
            "unsaved": ("■", look.empty_label, look.empty_label, look.empty_label),
            "unmade": ("■", look.empty_label, look.empty_label, look.empty_label),
        }[pile.state]
        if pile.document.holds_passphrase and pile.state in ("inked", "checked"):
            mark, mark_ink = "!", look.warning
        fits = len(_label_words(pile, pile.label)) <= room
        label = pile.label if fits else pile.short_label
        y = self.area.bottom
        self.canvas.write(self.x, y, mark, mark_ink)
        bold = pile.state in ("preparing", "checking", "failed")
        self.canvas.write(self.x + 2, y, label, name_ink, bold=bold)
        for words in _page_words(pile):
            self.canvas.write(self.x + room - len(words), y, words, usual)


class PaperDisplay(Widget):
    """The palette and spacing shared by paper piles and animated progress pictures."""

    COMPONENT_CLASSES = {
        *(f"page-wall--{part}" for part in _WALL_PARTS),
        *(f"page-wall--{kind}" for kind in _KINDS),
    }
    DEFAULT_CSS = """
    PaperDisplay {
        width: 1fr;
        height: auto;
        padding: 1 0;

        & > .page-wall--paper {
            color: $paper;
        }
        & > .page-wall--ink {
            color: $paper-ink;
        }
        & > .page-wall--behind {
            color: $dim;
        }
        & > .page-wall--empty {
            color: $raised-quiet;
        }
        & > .page-wall--empty-behind {
            color: $line;
        }
        & > .page-wall--unchecked {
            color: $unchecked;
        }
        & > .page-wall--unchecked-card {
            color: $unchecked-card;
        }
        & > .page-wall--unread {
            color: $unread;
        }
        & > .page-wall--given-up {
            color: $given-up;
        }
        & > .page-wall--label {
            color: $muted;
        }
        & > .page-wall--empty-label {
            color: $dim;
        }
        & > .page-wall--making-label {
            color: $foreground;
        }
        & > .page-wall--making {
            color: $accent;
        }
        & > .page-wall--checked {
            color: $success;
        }
        & > .page-wall--failed {
            color: $error;
        }
        & > .page-wall--warning {
            color: $warning;
        }
        & > .page-wall--warning-ink {
            color: $ink;
        }
        & > .page-wall--backup {
            color: $doc-backup;
        }
        & > .page-wall--guide {
            color: $doc-guide;
        }
        & > .page-wall--inventory {
            color: $doc-inventory;
        }
        & > .page-wall--sheet {
            color: $doc-sheet;
        }
        & > .page-wall--signing_sheet, & > .page-wall--kit {
            color: $doc-key;
        }
    }
    """
    ALLOW_SELECT = False

    def wall_look(self) -> WallLook:
        """The colours of the wall, as the stylesheet gives them now."""

        ground = self.background_colors[1]
        paper, ink, behind, *others = colours_of(
            self, [f"page-wall--{part}" for part in _WALL_PARTS]
        )
        kinds = colours_of(self, [f"page-wall--{kind}" for kind in _KINDS])
        return WallLook(Look(ground, paper, ink, behind), *others, kinds=tuple(kinds))


class PageWall(PaperDisplay):
    """All documents as piles of paper, in the order in which they are given.

    The papers are as large as there is room for. When there are too many, the wall is higher than
    the place it is in, and that one scrolls. Papers that are wide enough say their page number:
    ``planned`` is True while the counts can still change.
    """

    piles: reactive[tuple[Pile, ...]] = reactive((), layout=True)
    planned: reactive[bool] = reactive(False)

    def get_content_height(self, container: Size, viewport: Size, width: int) -> int:
        if not self.piles:
            return container.height
        size = _wall_size(self.piles, width - 2, container.height)
        return max(container.height, size.height(_in_rows(self.piles, size, width - 2)))

    def render_line(self, y: int) -> Strip:
        width, height = self.size
        ground = self.background_colors[1]
        if not self.piles or not 0 <= y < height:
            return Strip.blank(width, Style(bgcolor=ground.rich_color))
        return _draw_wall(self.piles, self.planned, width, height, self.wall_look())[y]
