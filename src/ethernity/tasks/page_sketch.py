"""What a printed page looks like, as far as its design tells before anything is printed.

A design does not name its paper, band or title. They are known by their place on the page and by
the text they hold. What can't be found is left out, and without a title the page is plain.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from functools import lru_cache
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
from ethernity.render.template import DocumentArtwork, LayoutElement, PageArtwork, Template
from ethernity.render.types import DocumentOrigin, ShardPosition
from ethernity.tasks.models import DocumentKind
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


@dataclass(frozen=True, slots=True, kw_only=True)
class Band:
    """The coloured band at the top of a page. ``phrases`` are the parts of its text."""

    fill: str
    phrases: tuple[str, ...]
    ink: str


@dataclass(frozen=True, slots=True, kw_only=True)
class CodeSlot:
    """Where a code stands, as parts of the width and height of the page."""

    x: float
    y: float
    width: float
    height: float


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
    """The look of one page. Colours are None on a plain page, of which only the name is known."""

    kind: DocumentKind
    width_mm: float
    height_mm: float
    title: str
    body: PageBody
    page_number: int
    page_count: int | None
    paper: str | None = None
    ink: str | None = None
    subtitle: str | None = None
    subtitle_ink: str | None = None
    band: Band | None = None
    rule: str | None = None
    codes: tuple[CodeSlot, ...] = ()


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
        kind=document.kind,
        width_mm=paper.width_mm,
        height_mm=paper.height_mm,
        title=words["copy_title_upper"],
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
    words: Mapping[str, str],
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
    ink = page.ink(title)
    subtitle = page.bound_to("copy_subtitle")
    subtitle_words = page.read(subtitle) if subtitle is not None else None
    is_instructions = any(page.artwork is trailing for trailing in layout.trailing)
    return replace(
        plain,
        title=title_words,
        body="instructions" if is_instructions else plain.body,
        paper=page.paper(),
        ink=ink,
        subtitle=subtitle_words,
        subtitle_ink=page.ink(subtitle) if subtitle is not None and subtitle_words else None,
        band=page.band(ink),
        rule=page.rule_below(title),
        codes=page.codes(paper)[: _codes_left(layout, document.codes, page_number)],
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


def _words(
    document: PrintedDocument, page_number: int, page_count: int | None
) -> Mapping[str, str]:
    """Collect the printed words by their names in the design files. Unknown ones are missing."""

    origin = document.origin
    copy = build_copy_bundle(
        doc_type=document.doc_type, context={"origin": asdict(origin)}, shard=document.sheet
    )
    is_update = origin.kind == "extension"
    if is_update and (document.update_number is None or document.backup_id is None):
        # Without these the second line gets words that are never printed.
        del copy["subtitle"]
    words = {f"copy_{name}": text for name, text in copy.items() if isinstance(text, str)}
    words |= {f"{name}_upper": text.upper() for name, text in words.items()}
    words["extension" if is_update else "not_extension"] = "yes"
    words["page_number"] = str(page_number)
    if page_count is not None:
        words["page_count"] = str(page_count)
    return words


class _Page:
    """The parts of one page. Their places are in the measures of the template."""

    def __init__(self, template: Template, artwork: PageArtwork, words: Mapping[str, str]) -> None:
        self.artwork = artwork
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

    def ink(self, text: LayoutElement) -> str:
        return self._styles[text.style or ""].color

    def paper(self) -> str:
        fills = [
            panel.fill
            for panel in self._full_width_panels()
            if panel.fill and panel.box[3] >= self._height - _AT_THE_EDGE
        ]
        return fills[-1] if fills else _BARE_PAPER

    def band(self, usual_ink: str) -> Band | None:
        band = _highest(
            panel
            for panel in self._full_width_panels()
            if panel.box[1] <= _AT_THE_EDGE and panel.box[3] < self._height * _BAND_HEIGHT
        )
        if band is None or band.fill is None:
            return None
        bottom = band.box[1] + band.box[3]
        texts = [text for text in self._texts() if text.box[1] + text.box[3] / 2 < bottom]
        lines = [line for text in texts if (line := self.read(text)) is not None]
        phrases = (phrase.strip() for line in lines for phrase in line.split("//"))
        return Band(
            fill=band.fill,
            phrases=tuple(phrase for phrase in phrases if phrase),
            ink=self.ink(texts[0]) if texts else usual_ink,
        )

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


__all__ = ["Band", "CodeSlot", "PageBody", "PageSketch", "PrintedDocument", "page_sketch"]
