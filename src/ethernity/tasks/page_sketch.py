"""What a printed page looks like, as far as its design tells before anything is printed.

A design does not name its paper, band or title. They are known by their place on the page and by
the text they hold. What can't be found is left out, and without a title the page is plain.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from functools import lru_cache
from math import ceil
from typing import Literal, TypeAlias

from ethernity.page_sizes import PaperSize, resolve_paper_size
from ethernity.render.backend_dispatch import (
    LineColumn,
    PageElement,
    PageElements,
    plan_page_elements,
)
from ethernity.render.copy_catalog import build_copy_bundle
from ethernity.render.designs import load_design_definition
from ethernity.render.doc_types import (
    DOC_TYPE_KIT,
    DOC_TYPE_KIT_INDEX,
    DOC_TYPE_MAIN,
    DOC_TYPE_RECOVERY,
    DOC_TYPE_SHARD,
    DOC_TYPE_SIGNING_KEY_SHARD,
    SHARD_DOC_TYPES,
)
from ethernity.render.recovery_meta import build_recovery_meta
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
# How wide a letter is in heights of its font, on average over the fonts of the designs.
_LETTER_WIDTH = 0.55
# How much of its box a text takes when its words are known only while a page is printed.
_UNKNOWN_WORDS = 0.45
# How many lines the text of a sheet has below its title, and how many rows an inventory has, in
# a usual backup. The text of any other document fills its page.
_USUAL_ROWS: dict[DocumentKind, int] = {"sheet": 8, "signing_sheet": 8, "inventory": 6}
# What a guide says of a usual backup, with a key of zeros. Without sheets it has the passphrase in
# place of their number, which takes a little more room. The guide of an update has neither.
_SIGNING_KEY = bytes(32)
_USUAL_DETAILS = build_recovery_meta(
    passphrase=None, quorum_threshold=2, quorum_shares=3, signing_pub=_SIGNING_KEY
)
_DETAILS_OF_AN_UPDATE = build_recovery_meta(
    passphrase=None, quorum_threshold=None, quorum_shares=None, signing_pub=_SIGNING_KEY
)
# A painted box that has less than this part of the page in both directions, such as a dot of
# hatching, is seen in no drawing. A page can have hundreds of them.
_NEVER_SEEN = 0.003
# Sums of the same lengths in another order differ by less than this.
_LAST_BITS = 1e-6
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
    words = _words(document)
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
    if not definition.supports_page_size(document.doc_type, paper):
        return None

    details = _DETAILS_OF_AN_UPDATE if document.made_by == "add_files" else _USUAL_DETAILS

    def placed(page_number: int, page_count: int | None) -> _Page:
        elements = plan_page_elements(
            definition.directory,
            paper,
            document.doc_type,
            words,
            page_number=page_number,
            page_count=page_count,
            codes=document.codes,
            rows=_USUAL_ROWS.get(document.kind),
            recovery_meta=details,
        )
        return _Page(elements, paper)

    page = placed(plain.page_number, plain.page_count)
    own_title = page.bound_to("copy_title")
    title = own_title
    if title is None:
        # A page of instructions can be without the name of its document. The first page has it,
        # and a document of unknown length has no instructions yet.
        title = placed(1, None).bound_to("copy_title")
    if title is None or title.text is None or title.ink is None:
        return None
    # Such a page has a heading of its own, and the name stands in its place.
    named = own_title or page.heading() or title
    subtitle = page.bound_to("copy_subtitle")
    return replace(
        plain,
        title=title.text,
        body="instructions" if page.is_instructions else plain.body,
        paper=page.paper(),
        ink=title.ink,
        subtitle_ink=subtitle.ink if subtitle is not None and subtitle.text else None,
        band=page.band(),
        rule=page.rule_below(title),
        codes=page.codes(),
        marks=page.marks(named),
        title_at=page.place_of(named),
    )


def _words(document: PrintedDocument) -> _Words:
    """Collect the printed words by their names in the design files. Unknown ones are missing.

    Numbers stay numbers, as they are when a page is printed: a design may print them in a form
    that only a number has. The engine adds the number of the page and the count of pages.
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
    return words


class _Page:
    """The parts of one page, where the engine prints them on the paper, in millimetres."""

    def __init__(self, page: PageElements, paper: PaperSize) -> None:
        self.is_instructions = page.role == "trailing"
        self._elements = page.elements
        self._rows = page.rows
        self._columns = page.columns
        self._width, self._height = paper.width_mm, paper.height_mm

    def bound_to(self, name: str) -> PageElement | None:
        """Find the highest text that shows the words of this name."""

        return _highest(
            text
            for text in self._texts()
            if any(field.removesuffix("_upper") == name for field in text.fields)
        )

    def heading(self) -> PageElement | None:
        """Find the text below the band with the largest letters, and of those the highest."""

        below_band = self._below_band()
        texts = [text for text in self._texts() if _middle(text) >= below_band]
        largest = max((_letters_of(text) for text in texts), default=0)
        return _highest(text for text in texts if _letters_of(text) == largest)

    def paper(self) -> str:
        fills = [
            panel.fill
            for panel in self._full_width_panels()
            if panel.fill and panel.rect.height_mm >= self._height - _AT_THE_EDGE
        ]
        return fills[-1] if fills else _BARE_PAPER

    def band(self) -> Band | None:
        band = self._band_panel()
        return Band(fill=band.fill) if band is not None and band.fill is not None else None

    def place_of(self, element: PageElement) -> tuple[float, float]:
        """Tell where it starts, as parts of the width and height of the page."""
        return element.rect.x_mm / self._width, element.rect.y_mm / self._height

    def rule_below(self, title: PageElement) -> str | None:
        """Tell the colour of the first line that goes across the page below the title."""

        rule = _highest(
            element
            for element in self._elements
            if element.kind == "rule"
            and element.rect.width_mm >= self._width * _RULE_WIDTH
            and title.rect.y_mm < element.rect.y_mm < self._height * _HEAD_HEIGHT
        )
        return rule.fill if rule is not None else None

    def codes(self) -> tuple[CodeSlot, ...]:
        """Place the codes, in the order in which the document fills them."""

        codes = {element.code: element for element in self._elements if element.code is not None}
        slots = []
        for _, code in sorted(codes.items()):
            x, y, width, height = self._parts_of(_box(code))
            slots.append(CodeSlot(x=x, y=y, width=width, height=height))
        return tuple(slots)

    def marks(self, title: PageElement) -> tuple[Mark, ...]:
        """Tell what is painted and written on the page, but for its title and its codes.

        The words on the band are left out too: nobody could tell them from the band. What the
        document adds to the page comes last: the rows of an inventory, and the text to type.
        """

        below_band = self._below_band()
        marks: list[Mark] = []
        for element in self._elements:
            on_band = element.kind == "text" and _middle(element) < below_band
            if element is not title and not on_band:
                marks.extend(self._marks_of(element))
        for element in self._rows:
            marks.extend(self._marks_of(element))
        marks.extend(self._column_mark(column) for column in self._columns)
        return tuple(marks)

    def _marks_of(self, element: PageElement) -> list[Mark]:
        """The marks of one element. The paper itself is none."""

        box = _box(element)
        _, _, width, height = box
        is_paper = width >= self._width - _AT_THE_EDGE and height >= self._height - _AT_THE_EDGE
        marks: list[Mark] = []
        if element.kind in ("panel", "rule", "ellipse") and not is_paper:
            if element.fill:
                marks.append(self._mark("fill", box, element.fill))
            if element.stroke:
                marks.append(self._mark("frame", box, element.stroke))
        elif element.kind == "text":
            marks.extend(self._words_marks(element))
        return [mark for mark in marks if mark.width > 0 and mark.height > 0 and _is_seen(mark)]

    def _words_marks(self, text: PageElement) -> list[Mark]:
        """Guess how much of its box a text takes: the count of its letters times their width."""

        setting = text.setting
        if setting is None or text.ink is None:
            return []
        x, y, width, height = _box(text)
        size, pitch = setting.letters_mm, setting.line_mm
        if text.text is None:
            long = width * _UNKNOWN_WORDS
        elif len(text.text) == 1 and not text.text.isprintable():
            # One sign from a font of signs. It is as wide as it is high.
            long = size
        else:
            long = len(text.text) * size * _LETTER_WIDTH
        lines = 1
        if setting.wraps and long > width > 0:
            # A box as high as its lines can be a last bit too low for them.
            lines = max(1, min(ceil(long / width), int(height / pitch + _LAST_BITS)))
        long = min(long, width)
        spare = {"left": 0, "center": (width - long) / 2, "right": width - long}[setting.align]
        return [self._mark("words", (x + spare, y, long, lines * pitch), text.ink, pitch)]

    def _column_mark(self, column: LineColumn) -> Mark:
        return self._mark("words", _box(column), column.ink, column.line_mm)

    def _mark(self, kind: MarkKind, box: _Box, colour: str, line: float = 0) -> Mark:
        x, y, width, height = self._parts_of(box)
        return Mark(
            kind=kind,
            x=x,
            y=y,
            width=width,
            height=height,
            colour=colour,
            line=line / self._height,
        )

    def _parts_of(self, box: _Box) -> _Box:
        """Tell a place in millimetres as parts of the width and height of the page."""
        x, y, width, height = box
        return x / self._width, y / self._height, width / self._width, height / self._height

    def _below_band(self) -> float:
        band = self._band_panel()
        return band.rect.bottom_mm if band is not None else 0

    def _band_panel(self) -> PageElement | None:
        return _highest(
            panel
            for panel in self._full_width_panels()
            if panel.rect.y_mm <= _AT_THE_EDGE
            and panel.rect.height_mm < self._height * _BAND_HEIGHT
        )

    def _texts(self) -> Sequence[PageElement]:
        return [element for element in self._elements if element.kind == "text"]

    def _full_width_panels(self) -> Sequence[PageElement]:
        return [
            element
            for element in self._elements
            if element.kind == "panel"
            and element.fill
            and element.rect.width_mm >= self._width - _AT_THE_EDGE
        ]


def _highest(elements: Iterable[PageElement]) -> PageElement | None:
    return min(elements, key=lambda element: element.rect.y_mm, default=None)


def _is_seen(mark: Mark) -> bool:
    return mark.kind != "fill" or max(mark.width, mark.height) >= _NEVER_SEEN


def _middle(element: PageElement) -> float:
    return element.rect.y_mm + element.rect.height_mm / 2


def _letters_of(text: PageElement) -> float:
    return text.setting.letters_mm if text.setting is not None else 0


def _box(placed: PageElement | LineColumn) -> _Box:
    rect = placed.rect
    return rect.x_mm, rect.y_mm, rect.width_mm, rect.height_mm


__all__ = [
    "Band",
    "CodeSlot",
    "Mark",
    "PageBody",
    "PageSketch",
    "PrintedDocument",
    "page_sketch",
]
