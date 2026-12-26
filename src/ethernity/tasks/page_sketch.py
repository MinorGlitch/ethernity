"""What a printed page looks like, as far as its design tells before anything is printed.

A design does not name its paper, band or title. They are known by their place on the page and by
the text they hold. What can't be found is left out, and without a title the page is plain.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from functools import lru_cache
from math import ceil
from string import Formatter
from typing import Literal, TypeAlias

from ethernity.page_sizes import PaperSize, resolve_paper_size
from ethernity.render.copy_catalog import build_copy_bundle
from ethernity.render.design_style import load_page_template
from ethernity.render.designs import load_design_definition
from ethernity.render.direct_pdf.artwork import expanded_elements
from ethernity.render.doc_types import (
    DOC_TYPE_KIT,
    DOC_TYPE_KIT_INDEX,
    DOC_TYPE_MAIN,
    DOC_TYPE_RECOVERY,
    DOC_TYPE_SHARD,
    DOC_TYPE_SIGNING_KEY_SHARD,
    SHARD_DOC_TYPES,
)
from ethernity.render.template import (
    DocumentArtwork,
    InventoryArtwork,
    LayoutElement,
    PageArtwork,
    SheetFallback,
    Template,
)
from ethernity.render.types import DocumentOrigin, ShardPosition
from ethernity.tasks.models import DocumentKind, MarkKind
from ethernity.tasks.task_types import TaskKey

PageBody: TypeAlias = Literal["codes", "sheet", "text", "table", "instructions"]

_DOC_TYPES: dict[DocumentKind, str] = {
    "backup": DOC_TYPE_MAIN,
    "guide": DOC_TYPE_RECOVERY,
    "inventory": DOC_TYPE_KIT_INDEX,
    "sheet": DOC_TYPE_SHARD,
    "signing_sheet": DOC_TYPE_SIGNING_KEY_SHARD,
    "kit": DOC_TYPE_KIT,
}
_BODIES: dict[DocumentKind, PageBody] = {
    "backup": "codes",
    "guide": "text",
    "inventory": "table",
    "sheet": "sheet",
    "signing_sheet": "sheet",
    "kit": "codes",
}

# The colour of paper that a design paints nothing on.
_BARE_PAPER = "#ffffff"
# How much of the height of a page a band has at most, and where the rule below the title is.
_BAND_HEIGHT, _HEAD_HEIGHT = 1 / 5, 0.3
# How much of the width of a page a rule has at least.
_RULE_WIDTH = 0.6
# Boxes that end this close to the edge of the page, in millimetres, end at the edge.
_AT_THE_EDGE = 0.1
_MM_PER_POINT = 25.4 / 72
# How wide a letter is in heights of its font, on average over the fonts of the designs.
_LETTER_WIDTH = 0.55
# How much of its box a text takes when its words are known only while a page is printed.
_UNKNOWN_WORDS = 0.45
# The text to type stands this far inside its box, in millimetres.
_TEXT_INSET = 2
# How many lines the text of a sheet has, and how many rows an inventory, in a usual backup.
# Both are counted only while a page is printed.
_SHEET_LINES, _INVENTORY_ROWS = 9, 6
# A painted box that has less than this part of the page in both directions, such as a dot of
# hatching, is seen in no drawing. A page can have hundreds of them.
_NEVER_SEEN = 0.003
# Where a plain page has its title, as parts of its width and height.
_PLAIN_TITLE_AT = (0.07, 0.05)

_Box: TypeAlias = tuple[float, float, float, float]
_Words: TypeAlias = Mapping[str, str | int]


@dataclass(frozen=True, slots=True, kw_only=True)
class Band:
    """The coloured band at the top of a page."""

    fill: str


@dataclass(frozen=True, slots=True, kw_only=True)
class CodeSlot:
    """Where a code stands, as parts of the width and height of the page."""

    x: float
    y: float
    width: float
    height: float


@dataclass(frozen=True, slots=True, kw_only=True)
class Mark:
    """Something that is printed on the page, as parts of its width and height.

    A "fill" is a painted box, a "frame" the line around one, "words" a place with text: ``line``
    is how high one line of it is.
    """

    kind: MarkKind
    x: float
    y: float
    width: float
    height: float
    colour: str
    line: float = 0


@dataclass(frozen=True, slots=True)
class PrintedDocument:
    """A document that a task prints.

    ``codes`` is how many there are in the whole document, as DocumentPages has it for a planned
    backup. While it is None, every page counts as full. An update has its second line only when
    both ``update_number`` and ``backup_id``, the printed ID of the original, are known.
    """

    kind: DocumentKind
    made_by: TaskKey = "backup"
    sheet: ShardPosition | None = None
    update_number: int | None = None
    backup_id: str | None = None
    codes: int | None = None

    def __post_init__(self) -> None:
        if (self.sheet is not None) != (self.doc_type in SHARD_DOC_TYPES):
            raise ValueError("a sheet, and only a sheet, needs its place among the sheets")

    @property
    def doc_type(self) -> str:
        return _DOC_TYPES[self.kind]

    @property
    def origin(self) -> DocumentOrigin:
        """Where the document says that it comes from. New sheets always replace older ones."""

        if self.kind == "kit":
            return DocumentOrigin(kind="recovery_kit")
        match self.made_by:
            case "replace_recovery_docs":
                return DocumentOrigin(kind="replacement_recovery")
            case "add_files" if self.sheet is not None:
                return DocumentOrigin(kind="replacement_recovery")
            case "add_files":
                return DocumentOrigin(
                    kind="extension",
                    extension_index=self.update_number,
                    root_doc_id=self.backup_id,
                )
            case "rebuild":
                return DocumentOrigin(kind="rebuilt_backup")
        return DocumentOrigin(kind="root_backup")


@dataclass(frozen=True, slots=True, kw_only=True)
class PageSketch:
    """The look of one page. Colours are None on a plain page, of which only the name is known.

    ``marks`` are what the design prints besides the title and the codes, in the order in which it
    prints them. The ruled field that a design can lay behind all codes of a page is not among
    them. ``title_at`` is where the title starts, as parts of the width and height. Only a page
    with marks is drawn by it.
    """

    width_mm: float
    height_mm: float
    title: str
    body: PageBody
    page_number: int
    page_count: int | None
    paper: str | None = None
    ink: str | None = None
    subtitle_ink: str | None = None
    band: Band | None = None
    rule: str | None = None
    codes: tuple[CodeSlot, ...] = ()
    marks: tuple[Mark, ...] = ()
    title_at: tuple[float, float] = _PLAIN_TITLE_AT


# Home asks for the same few pages again and again while the user looks at the tasks.
@lru_cache(maxsize=256)
def page_sketch(
    design: str,
    paper_size: str,
    document: PrintedDocument,
    page_number: int = 1,
    page_count: int | None = None,
) -> PageSketch:
    """Tell what a page looks like.

    It is a plain page when the design is unknown, does not print this document on this paper, or
    can't be read: every OSError and ValueError that the design gives. Other errors are not caught.
    The saved settings only take the designs that come with Ethernity, and those are not broken.
    An unknown paper size and a page that can't exist are refused with a ValueError.
    """

    if page_number < 1 or (page_count is not None and page_number > page_count):
        raise ValueError(f"there is no page {page_number} of {page_count}")
    paper = resolve_paper_size(paper_size)
    words = _words(document, page_number, page_count)
    plain = PageSketch(
        width_mm=paper.width_mm,
        height_mm=paper.height_mm,
        title=str(words["copy_title_upper"]),
        body=_BODIES[document.kind],
        page_number=page_number,
        page_count=page_count,
    )
    try:
        # Some faults of a design show only when its words and places are read.
        return _designed_page(design, paper, document, words, plain) or plain
    except (OSError, ValueError):
        return plain


def _designed_page(
    design: str,
    paper: PaperSize,
    document: PrintedDocument,
    words: _Words,
    plain: PageSketch,
) -> PageSketch | None:
    """Add to a plain page what its design tells. None when that is not enough for a page."""

    definition = load_design_definition(design)
    # Also refuses a document that the design does not print, which a shared layout can have.
    if not definition.supports_page_size(document.doc_type, paper):
        return None
    template = load_page_template(definition.directory, paper)
    page_number, page_count = plain.page_number, plain.page_count
    layout = template.document(document.doc_type)
    first = _Page(template, layout.first, words)
    page = _Page(template, _artwork(layout, page_number, page_count), words)
    # A page of instructions can be without the name of its document. The first page has it.
    title = page.bound_to("copy_title") or first.bound_to("copy_title")
    if title is None or (title_words := page.read(title)) is None:
        return None
    # Such a page has a heading of its own, and the name stands in its place.
    named = title if page.bound_to("copy_title") is not None else page.heading() or title
    subtitle = page.bound_to("copy_subtitle")
    is_instructions = any(page.artwork is trailing for trailing in layout.trailing)
    codes_left = _codes_left(layout, document.codes, page_number)
    marks = page.marks(named, codes_left)
    if not is_instructions:
        marks += page.text_marks(layout, page_number)
    return replace(
        plain,
        title=title_words,
        body="instructions" if is_instructions else plain.body,
        paper=page.paper(),
        ink=page.ink(title),
        subtitle_ink=page.ink(subtitle) if subtitle is not None and page.read(subtitle) else None,
        band=page.band(),
        rule=page.rule_below(title),
        codes=page.codes(paper)[:codes_left],
        marks=marks,
        title_at=page.place_of(named),
    )


def _artwork(layout: DocumentArtwork, page_number: int, page_count: int | None) -> PageArtwork:
    if page_count is not None and page_number > page_count - len(layout.trailing):
        return layout.trailing[page_number - page_count - 1]
    if page_number == 1 or layout.continuation is None:
        return layout.first
    return layout.continuation


def _codes_left(layout: DocumentArtwork, codes: int | None, page_number: int) -> int | None:
    """Count the codes that the pages before leave for this one. None when nobody knows."""

    if codes is None or page_number == 1:
        return codes
    later = layout.continuation or layout.first
    before = layout.first.qr_capacity + (page_number - 2) * later.qr_capacity
    return max(0, codes - before)


def _words(document: PrintedDocument, page_number: int, page_count: int | None) -> _Words:
    """Collect the printed words by their names in the design files. Unknown ones are missing.

    Numbers stay numbers, as they are when a page is printed: a design may print them in a form
    that only a number has.
    """

    origin = document.origin
    copy = build_copy_bundle(
        doc_type=document.doc_type, context={"origin": asdict(origin)}, shard=document.sheet
    )
    is_update = origin.kind == "extension"
    if is_update and (document.update_number is None or document.backup_id is None):
        # Without these the second line gets words that are never printed.
        del copy["subtitle"]
    texts: dict[str, str] = {}
    for name, text in copy.items():
        if isinstance(text, str):
            texts[f"copy_{name}"] = text
        elif isinstance(text, (tuple, list)):
            texts |= {f"copy_{name}_{index}": str(item) for index, item in enumerate(text)}
    words: dict[str, str | int] = dict(texts)
    words |= {f"{name}_upper": text.upper() for name, text in texts.items()}
    if document.sheet is not None:
        words["shard_index"] = document.sheet.index
        words["shard_total"] = document.sheet.total
        words["shard_threshold"] = document.sheet.threshold
    words["extension" if is_update else "not_extension"] = "yes"
    words["page_number"] = page_number
    if page_count is not None:
        words["page_count"] = page_count
    return words


class _Page:
    """The parts of one page. Their places are in the measures of the template."""

    def __init__(self, template: Template, artwork: PageArtwork, words: _Words) -> None:
        self.artwork = artwork
        self._template = template
        self._styles = template.styles
        self._width, self._height = template.reference_size
        self._words = words
        self._elements = [
            element
            for element in expanded_elements(template, artwork.elements)
            if element.visible is None or element.visible in words
        ]

    def bound_to(self, name: str) -> LayoutElement | None:
        """Find the highest text that shows the words of this name."""

        return _highest(
            element
            for element in self._texts()
            if any(
                field is not None and field.removesuffix("_upper") == name
                for _, field, _, _ in Formatter().parse(element.text)
            )
        )

    def read(self, text: LayoutElement) -> str | None:
        """Fill in the words. None when one of them is not known."""

        try:
            return text.text.format_map(self._words)
        except KeyError:
            return None

    def heading(self) -> LayoutElement | None:
        """Find the text below the band with the largest letters, and of those the highest."""

        below_band = self._below_band()
        texts = [text for text in self._texts() if _middle(text) >= below_band]
        largest = max((self._size_of(text) for text in texts), default=0)
        return _highest(text for text in texts if self._size_of(text) == largest)

    def ink(self, text: LayoutElement) -> str:
        return self._styles[text.style or ""].color

    def paper(self) -> str:
        fills = [
            panel.fill
            for panel in self._full_width_panels()
            if panel.fill and panel.box[3] >= self._height - _AT_THE_EDGE
        ]
        return fills[-1] if fills else _BARE_PAPER

    def band(self) -> Band | None:
        band = self._band_panel()
        return Band(fill=band.fill) if band is not None and band.fill is not None else None

    def place_of(self, element: LayoutElement) -> tuple[float, float]:
        """Tell where it starts, as parts of the width and height of the page."""
        return element.box[0] / self._width, element.box[1] / self._height

    def rule_below(self, title: LayoutElement) -> str | None:
        """Tell the colour of the first line that goes across the page below the title."""

        rule = _highest(
            element
            for element in self._elements
            if element.kind == "rule"
            and element.box[2] >= self._width * _RULE_WIDTH
            and title.box[1] < element.box[1] < self._height * _HEAD_HEIGHT
        )
        return rule.fill if rule is not None else None

    def codes(self, paper: PaperSize) -> tuple[CodeSlot, ...]:
        """Place the codes. They stay square when the paper has another shape than the template.

        Two things are decided only when a page is printed, so they are not in here: some designs
        move the code of a sheet down when there is little text below it, and some spread the
        codes of a row that is not full.
        """

        across, down = paper.width_mm / self._width, paper.height_mm / self._height
        slots = []
        for _, (x, y, width, height) in sorted(
            (element.qr_slot, element.box)
            for element in self._elements
            if element.kind == "image" and element.qr_slot is not None
        ):
            side = min(width * across, height * down)
            slots.append(
                CodeSlot(
                    x=(x * across + (width * across - side) / 2) / paper.width_mm,
                    y=(y * down + (height * down - side) / 2) / paper.height_mm,
                    width=side / paper.width_mm,
                    height=side / paper.height_mm,
                )
            )
        return tuple(slots)

    def marks(self, title: LayoutElement, codes_left: int | None) -> tuple[Mark, ...]:
        """Tell what is painted and written on the page, but for its title and its codes.

        The words on the band are left out too: nobody could tell them from the band. So is what
        belongs to a code that this page does not have, when ``codes_left`` tells how many it has.
        A part that the design puts after another one moves down to where that one ends.
        """

        below_band = self._below_band()
        ends: dict[str, float] = {}
        marks: list[Mark] = []
        for element in self._elements:
            x, y, width, height = element.box
            if element.after in ends:
                y = max(y, ends[element.after] + element.gap_after)
            found = self._marks_of(element, (x, y, width, height))
            ends[element.key] = (
                max((mark.y + mark.height for mark in found), default=(y + height) / self._height)
                * self._height
            )
            on_band = element.kind == "text" and _middle(element) < below_band
            has_no_code = (
                codes_left is not None
                and element.qr_slot is not None
                and element.qr_slot >= codes_left
            )
            if element is not title and not on_band and not has_no_code:
                marks.extend(found)
        return tuple(marks)

    def text_marks(self, layout: DocumentArtwork, page_number: int) -> tuple[Mark, ...]:
        """Tell where the text stands that is laid out only when a page is printed.

        The width of a column of recovery text is worked out as in
        render/direct_pdf/fallback_layout.py, and the place of the text of a sheet as in
        render/direct_pdf/artwork_sheet.py.
        """

        marks: list[Mark] = []
        if self.artwork.inventory is not None:
            marks.extend(self._inventory_marks(self.artwork.inventory))
        if layout.recovery is not None:
            profile = layout.recovery.first if page_number == 1 else layout.recovery.continuation
            x, y, width, height = profile.box
            each = (width - (profile.columns - 1) * profile.column_gap) / profile.columns
            ink = self._styles[profile.body_style].color
            for column in range(profile.columns):
                box = (
                    x + column * (each + profile.column_gap) + profile.left,
                    y + _TEXT_INSET,
                    each - profile.left - profile.right,
                    height - 2 * _TEXT_INSET,
                )
                marks.append(self._mark("words", box, ink, profile.row_height))
        if layout.sheet is not None and layout.sheet.profiles:
            marks.extend(self._sheet_marks(layout.sheet))
        return tuple(marks)

    def _inventory_marks(self, inventory: InventoryArtwork) -> list[Mark]:
        """The rows of an inventory. How many there are is known only when it is printed."""

        marks: list[Mark] = []
        for row in range(min(inventory.capacity, _INVENTORY_ROWS)):
            top = inventory.top + row * inventory.row_height
            for part in expanded_elements(self._template, inventory.row):
                left, down, width, height = part.box
                marks.extend(self._marks_of(part, (left, top + down, width, height)))
        return marks

    def _sheet_marks(self, sheet: SheetFallback) -> list[Mark]:
        """The text of a sheet, with what the design draws around it.

        How many lines the text has is known only when the sheet is printed. A design that keeps
        the text at the bottom of its box draws around as many lines as there are, another one
        around the whole box.
        """

        x, y, width, height = sheet.box
        line = sheet.profiles[0].row_height
        text_height = min(_SHEET_LINES * line, height - sheet.top - sheet.bottom)
        block = sheet.top + text_height + sheet.bottom if sheet.bottom_anchor else height
        top = y + height - block
        marks: list[Mark] = []
        for part in expanded_elements(self._template, sheet.decoration):
            left, down, part_width, part_height = part.box
            box = (
                x + left,
                top + down,
                width if part.stretch_x else part_width,
                block if part.stretch_y else part_height,
            )
            marks.extend(self._marks_of(part, box))
        box = (x + sheet.padding, top + sheet.top, width - 2 * sheet.padding, text_height)
        ink = self._styles[sheet.body_style].color
        marks.append(self._mark("words", box, ink, line))
        return marks

    def _marks_of(self, element: LayoutElement, box: _Box) -> list[Mark]:
        """The marks of one element that stands in ``box``. The paper itself is none."""

        _, _, width, height = box
        is_paper = width >= self._width - _AT_THE_EDGE and height >= self._height - _AT_THE_EDGE
        marks: list[Mark] = []
        if element.kind in ("panel", "rule", "ellipse") and not is_paper:
            if element.fill:
                marks.append(self._mark("fill", box, element.fill))
            if element.stroke:
                marks.append(self._mark("frame", box, element.stroke))
        elif element.kind == "text":
            marks.append(self._words_mark(element, box))
        return [mark for mark in marks if mark.width > 0 and mark.height > 0 and _is_seen(mark)]

    def _words_mark(self, text: LayoutElement, box: _Box) -> Mark:
        """Guess how much of its box a text takes: the count of its letters times their width."""

        x, y, width, height = box
        size = self._size_of(text) * _MM_PER_POINT
        words = self.read(text)
        if words is None:
            long = width * _UNKNOWN_WORDS
        elif len(words) == 1 and not words.isprintable():
            # One sign from a font of signs. It is as wide as it is high.
            long = size
        else:
            long = len(words) * size * _LETTER_WIDTH
        pitch = size * text.line_height
        lines = 1
        if text.fit == "wrap" and long > width > 0:
            lines = max(1, min(ceil(long / width), int(height // pitch)))
        long = min(long, width)
        left = {"left": x, "right": x + width - long, "center": x + (width - long) / 2}[text.align]
        return self._mark("words", (left, y, long, lines * pitch), self.ink(text), pitch)

    def _size_of(self, text: LayoutElement) -> float:
        """The height of its letters in points."""

        return text.font_size or self._styles[text.style or ""].size_pt

    def _mark(self, kind: MarkKind, box: _Box, colour: str, line: float = 0) -> Mark:
        x, y, width, height = box
        return Mark(
            kind=kind,
            x=x / self._width,
            y=y / self._height,
            width=width / self._width,
            height=height / self._height,
            colour=colour,
            line=line / self._height,
        )

    def _below_band(self) -> float:
        band = self._band_panel()
        return band.box[1] + band.box[3] if band is not None else 0

    def _band_panel(self) -> LayoutElement | None:
        return _highest(
            panel
            for panel in self._full_width_panels()
            if panel.box[1] <= _AT_THE_EDGE and panel.box[3] < self._height * _BAND_HEIGHT
        )

    def _texts(self) -> Sequence[LayoutElement]:
        return [element for element in self._elements if element.kind == "text"]

    def _full_width_panels(self) -> Sequence[LayoutElement]:
        return [
            element
            for element in self._elements
            if element.kind == "panel"
            and element.fill
            and element.box[2] >= self._width - _AT_THE_EDGE
        ]


def _highest(elements: Iterable[LayoutElement]) -> LayoutElement | None:
    return min(elements, key=lambda element: element.box[1], default=None)


def _is_seen(mark: Mark) -> bool:
    return mark.kind != "fill" or max(mark.width, mark.height) >= _NEVER_SEEN


def _middle(element: LayoutElement) -> float:
    return element.box[1] + element.box[3] / 2


__all__ = [
    "Band",
    "CodeSlot",
    "Mark",
    "PageBody",
    "PageSketch",
    "PrintedDocument",
    "page_sketch",
]
