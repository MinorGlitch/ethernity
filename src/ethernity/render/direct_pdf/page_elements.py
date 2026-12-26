"""Where a design puts the elements of a page, known before a document exists."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from string import Formatter
from typing import Literal, TypeAlias

from ethernity.render.direct_pdf.artwork import Artwork, PlacedPart
from ethernity.render.direct_pdf.artwork_codes import qr_pages
from ethernity.render.direct_pdf.types import PdfRect
from ethernity.render.doc_types import DOC_TYPE_KIT, DOC_TYPE_MAIN, SHARD_DOC_TYPES
from ethernity.render.template import DocumentArtwork, LayoutElement, PageArtwork, Template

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
class PageElement:
    """One element of a page, where the design puts it on the paper.

    ``rect`` is in millimetres from the top left corner of the paper. A text has the names of
    the words it prints in ``fields``, its colour in ``ink`` and, in ``text``, what it says:
    nothing when one of its words was not given. A code has the place it takes among the codes
    of its page in ``code``, counted from zero, and its square in ``rect``. Colours are written
    as the design writes them.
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


@dataclass(frozen=True)
class PageElements:
    """The elements of one page in the order they are painted, and which page it is."""

    role: PageRole
    elements: tuple[PageElement, ...]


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
    given = {**numbers, **values}
    filled = {**_stand_ins(painter.definition), **given}
    shown = 0
    if role != "trailing":
        shown = _codes_shown(painter, doc_type, filled, page_number, codes, where)
    try:
        parts = painter.placed_parts(page, filled, prefix=f"p{page_number}", codes=shown)
    except ValueError as exc:
        raise ValueError(f"{where}: page {page_number}: {exc}") from exc
    elements = tuple(
        _element(painter.definition, part, _KINDS[part.element.kind], given)
        for part in parts
        if part.element.kind in _KINDS
    )
    return PageElements(role, elements)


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


def _stand_ins(template: Template) -> dict[str, str | int]:
    """Return something to print for every word that a text of the template asks for."""
    words: dict[str, str | int] = {}
    for text in _strings(template.model_dump()):
        for name, is_number in _fields(text):
            if is_number or name not in words:
                words[name] = 0 if is_number else _NotGiven("-")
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


__all__ = ["PageElement", "PageElements", "PageRole", "page_elements"]
