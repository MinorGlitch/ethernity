"""Where a design puts the elements of a page, known before a document exists."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from string import Formatter
from typing import Literal, TypeAlias

from ethernity.render.direct_pdf import artwork_inventory, artwork_recovery, artwork_sheet, flow
from ethernity.render.direct_pdf.artwork import Artwork, PlacedPart, stand_in_codes
from ethernity.render.direct_pdf.artwork_codes import qr_pages
from ethernity.render.direct_pdf.fallback_rows import LineColumn, StandInLines
from ethernity.render.direct_pdf.types import PdfRect
from ethernity.render.doc_types import DOC_TYPE_KIT, DOC_TYPE_MAIN, SHARD_DOC_TYPES
from ethernity.render.recovery_meta import RecoveryMeta
from ethernity.render.template import DocumentArtwork, LayoutElement, PageArtwork, Template
from ethernity.render.types import POINT_TO_MM

PageRole: TypeAlias = Literal["first", "later", "trailing"]
ElementKind: TypeAlias = Literal["text", "panel", "rule", "ellipse", "image", "path"]

# What an element of a template is on the page; a stack is the panel behind its children.
_KINDS: Mapping[str, ElementKind] = {
    "text": "text",
    "panel": "panel",
    "stack": "panel",
    "rule": "rule",
    "ellipse": "ellipse",
    "image": "image",
    "path": "path",
}

# The types of a format that print a number and refuse a word.
_NUMBER_FORMATS = frozenset("bcdoxXneEfFgG%")
_NAME_END = re.compile(r"[.\[]")


@dataclass(frozen=True)
class TextSetting:
    """How the design sets a text: how high its letters and its lines are, and where they go.

    ``letters_mm`` is the size the design asks for. A text that shrinks to its box is printed
    smaller when its words are too long. Only a text that ``wraps`` takes more lines for them.
    """

    letters_mm: float
    line_mm: float
    align: Literal["left", "center", "right"]
    wraps: bool


@dataclass(frozen=True)
class PageElement:
    """One element of a page, where the design puts it on the paper.

    ``rect`` is in millimetres from the top left corner of the paper. A text has the names of
    the words it prints in ``fields``, its colour in ``ink`` and, in ``text``, what it says:
    nothing when one of its words was not given; ``setting`` is how it is set. A code has the
    place it takes among the codes of its page in ``code``, counted from zero, and its square in
    ``rect``. Colours are written as the design writes them.
    """

    key: str
    kind: ElementKind
    rect: PdfRect
    fields: tuple[str, ...] = ()
    text: str | None = None
    ink: str | None = None
    fill: str | None = None
    stroke: str | None = None
    code: int | None = None
    setting: TextSetting | None = None


@dataclass(frozen=True)
class PageElements:
    """The elements of one page in the order they are painted, and which page it is.

    What the document adds to the page is apart from them. ``rows`` are the elements of the
    rows of an inventory, and the names over the columns of a fallback text. ``columns`` are
    the columns of the lines of that text.
    """

    role: PageRole
    elements: tuple[PageElement, ...]
    rows: tuple[PageElement, ...] = ()
    columns: tuple[LineColumn, ...] = ()


@dataclass(frozen=True)
class _PageRows:
    """Rows that take the room of those of the document, and what they record when placed."""

    nodes: Sequence[flow.Node]
    record: Sequence[PlacedPart]
    lines: StandInLines | None = None


# The stand-ins of the templates laid out last. Each is kept with its template, so that no other
# template can come to stand at the same place in memory.
_STAND_INS: dict[int, tuple[Template, Mapping[str, str | int]]] = {}
_TEMPLATES_KEPT = 16


class _NotGiven(str):
    """A word nobody gave: it prints as a dash, and shows nothing that waits for it."""

    __slots__ = ()

    def __bool__(self) -> bool:
        return False


def page_elements(
    painter: Artwork,
    doc_type: str,
    values: Mapping[str, str | int],
    *,
    page_number: int,
    page_count: int | None,
    codes: int | None,
    rows: int | None,
    recovery_meta: RecoveryMeta | None,
    where: str,
) -> PageElements:
    """Lay out one page as it is printed, and return each element with its place.

    See ``plan_page_elements`` for what is given and what comes back.
    """
    if page_number < 1 or (page_count is not None and page_number > page_count):
        raise ValueError(f"there is no page {page_number} of {page_count}")
    document = painter.definition.document(doc_type)
    role, page = _page(document, page_number, page_count)
    numbers: dict[str, str | int] = {"page_number": page_number}
    if page_count is not None:
        numbers["page_count"] = page_count
    details: Mapping[str, str | int] = {}
    if recovery_meta is not None and document.recovery is not None:
        details = artwork_recovery.recovery_details(
            painter, document.recovery.passphrase, recovery_meta, page_number=page_number
        )
    given = {**numbers, **details, **values}
    filled = {**_stand_ins(painter.definition), **given}
    shown = 0
    if role != "trailing":
        shown = _codes_shown(painter, doc_type, filled, page_number, codes, where)
    prefix = f"p{page_number}"
    try:
        made = None
        if role != "trailing" and painter.takes_rows(page, filled):
            made = _page_rows(painter, doc_type, page, filled, prefix, shown, rows, where)
        parts = painter.placed_parts(
            page, filled, prefix=prefix, codes=shown, rows=made.nodes if made else None
        )
    except ValueError as exc:
        raise ValueError(f"{where}: page {page_number}: {exc}") from exc
    elements = _elements(painter.definition, parts, given)
    if made is None:
        return PageElements(role, elements)
    columns = made.lines.columns() if made.lines is not None else ()
    return PageElements(role, elements, _elements(painter.definition, made.record, given), columns)


def _page_rows(
    painter: Artwork,
    doc_type: str,
    page: PageArtwork,
    values: Mapping[str, str | int],
    prefix: str,
    codes: int,
    count: int | None,
    where: str,
) -> _PageRows:
    """Return the rows of a page, made as those of its document are.

    Without a count they fill the stack that takes them, as high as it can be.
    """
    record: list[PlacedPart] = []
    recorder = replace(painter, record=record)
    place = recorder.rows_place(page, values, prefix=prefix, items=stand_in_codes(codes))
    assert place.element.stack is not None
    lines = None
    if place.element.stack.lines is None:
        nodes = tuple(artwork_inventory.stand_in_rows(recorder, place, prefix, count))
    elif doc_type in SHARD_DOC_TYPES:
        lines = artwork_sheet.stand_in_rows(recorder, place, values, prefix, count, where=where)
        nodes = lines.nodes
    else:
        lines = artwork_recovery.stand_in_rows(recorder, page, values, prefix, count, where=where)
        nodes = lines.nodes
    if count is None:
        full = flow.Sizing(height=place.room.height_mm)
        nodes = (flow.Stack(f"{place.key}-room", full, nodes),)
    return _PageRows(nodes, record, lines)


def _elements(
    template: Template, parts: Sequence[PlacedPart], given: Mapping[str, str | int]
) -> tuple[PageElement, ...]:
    return tuple(
        _element(template, part, _KINDS[part.element.kind], given)
        for part in parts
        if part.element.kind in _KINDS
    )


def _page(
    document: DocumentArtwork, page_number: int, page_count: int | None
) -> tuple[PageRole, PageArtwork]:
    """Return the artwork of a page: the pages after the content are the last of a document."""
    trailing = len(document.trailing)
    if page_count is not None and page_number > page_count - trailing:
        return "trailing", document.trailing[page_number - page_count - 1]
    return ("first" if page_number == 1 else "later"), document.page(page_number)


def _codes_shown(
    painter: Artwork,
    doc_type: str,
    values: Mapping[str, str | int],
    page_number: int,
    codes: int | None,
    where: str,
) -> int:
    """Return how many codes a page shows: all it holds while the document has no count."""
    if doc_type in SHARD_DOC_TYPES:
        return 1
    if doc_type not in (DOC_TYPE_MAIN, DOC_TYPE_KIT):
        return 0
    pages = qr_pages(painter, painter.definition.document(doc_type), values, where=where)
    if codes is None:
        return (pages.first if page_number == 1 else pages.later).capacity
    counts = pages.split(codes)
    return counts[page_number - 1] if page_number <= len(counts) else 0


def _stand_ins(template: Template) -> Mapping[str, str | int]:
    """Return something to print for every word that a text of the template asks for.

    Reading a whole template takes as long as laying out a page, so the answers for the
    templates that were laid out last are kept.
    """
    kept = _STAND_INS.get(id(template))
    if kept is not None and kept[0] is template:
        return kept[1]
    words: dict[str, str | int] = {}
    for text in _strings(template.model_dump()):
        for name, is_number in _fields(text):
            if is_number or name not in words:
                words[name] = 0 if is_number else _NotGiven("-")
    if len(_STAND_INS) >= _TEMPLATES_KEPT:
        _STAND_INS.clear()
    _STAND_INS[id(template)] = (template, words)
    return words


def _strings(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _strings(item)


def _fields(text: str) -> Iterator[tuple[str, bool]]:
    """Yield the name of each word a text prints, and whether it prints it as a number."""
    try:
        parsed = list(Formatter().parse(text))
    except ValueError:
        # Not a text with words; one that is and is malformed is refused when it is printed.
        return
    for _, field, spec, _ in parsed:
        if field:
            yield _NAME_END.split(field, maxsplit=1)[0], bool(spec) and spec[-1] in _NUMBER_FORMATS


def _element(
    template: Template, part: PlacedPart, kind: ElementKind, given: Mapping[str, str | int]
) -> PageElement:
    element = part.element
    if kind == "image":
        return PageElement(part.key, kind, part.rect, code=part.code)
    if kind != "text":
        return PageElement(part.key, kind, part.rect, fill=element.fill, stroke=element.stroke)
    texts = [run.text for run in element.runs] or [element.text]
    return PageElement(
        part.key,
        kind,
        part.rect,
        fields=tuple(name for text in texts for name, _ in _fields(text)),
        text=_said(texts, given),
        ink=_ink(template, element),
        setting=_setting(template, element),
    )


def _said(texts: list[str], given: Mapping[str, str | int]) -> str | None:
    """Fill in the words that were given. None when one is missing or cannot be printed."""
    try:
        return "".join(text.format_map(given) for text in texts)
    except (KeyError, ValueError, AttributeError, IndexError, TypeError):
        return None


def _ink(template: Template, element: LayoutElement) -> str | None:
    style = template.styles.get(element.style or "")
    return style.color if style is not None else None


def _setting(template: Template, element: LayoutElement) -> TextSetting | None:
    style = template.styles.get(element.style or "")
    if style is None:
        return None
    letters = (element.font_size or style.size_pt) * POINT_TO_MM
    return TextSetting(
        letters, letters * element.line_height, element.align, wraps=element.fit == "wrap"
    )


__all__ = [
    "LineColumn",
    "PageElement",
    "PageElements",
    "PageRole",
    "TextSetting",
    "page_elements",
]
