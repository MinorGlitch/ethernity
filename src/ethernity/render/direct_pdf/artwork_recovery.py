"""Recovery documents: fallback lines as rows of the page's stack, and a long passphrase."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, is_dataclass, replace
from itertools import groupby

from ethernity.encoding.zbase32 import ZBASE32_ALPHABET
from ethernity.render.direct_pdf import fallback_layout, flow
from ethernity.render.direct_pdf.artwork import (
    Artwork,
    RowsPlace,
    document_values,
    expanded_elements,
    text_style,
)
from ethernity.render.direct_pdf.document_inputs import DocumentRenderContext
from ethernity.render.direct_pdf.metadata import RecoveryFields, recovery_fields
from ethernity.render.direct_pdf.page import PaintPlan
from ethernity.render.direct_pdf.recovery_metadata import (
    RecoveryPassphraseContinuationPage,
    RecoveryPassphrasePagination,
    paginate_recovery_passphrase,
)
from ethernity.render.direct_pdf.text_measure import measured_grouped_line_length
from ethernity.render.direct_pdf.types import PdfRect
from ethernity.render.recovery_meta import PASSPHRASE_PRINT_MODE_LITERAL, RecoveryMeta
from ethernity.render.template import (
    FallbackProfile,
    LayoutElement,
    PageArtwork,
    PassphraseLayout,
)
from ethernity.render.types import FallbackSummary, RenderInputs

_GROUP_SIZE = 4


@dataclass(frozen=True)
class _PageRows:
    """The stack of a page class that takes the fallback lines, and the height of its rows."""

    place: RowsPlace
    data: FallbackProfile
    pitch_mm: float

    @property
    def row_height_mm(self) -> float:
        """Return the height of a row; rows that fill share out the room of their stack."""
        count = flow.spare_rows((), self.place.room, self.pitch_mm)
        if not self.data.fill_rows or not count:
            return self.pitch_mm
        return self.place.room.height_mm / count

    @property
    def templates(self) -> Mapping[str, LayoutElement]:
        return self.place.element.stack.rows if self.place.element.stack else {}


@dataclass(frozen=True)
class _Row:
    """One row of a fallback page and what it prints: a title, lines, or nothing in a gap."""

    node: flow.Node
    section: int | None = None
    entries: tuple[fallback_layout.FallbackPageEntry, ...] = ()

    @property
    def key(self) -> str:
        return self.node.key

    @property
    def sizing(self) -> flow.Sizing:
        return self.node.sizing

    def measure(self, width_mm: float | None) -> flow.Size:
        return self.node.measure(width_mm)

    def place(self, rect: PdfRect) -> list[PaintPlan]:
        return self.node.place(rect)


@dataclass
class _FallbackRows:
    """The fallback text as rows, each made for the page that takes it.

    A page prints lines as long as its rows are wide and as many side by side as it has
    columns. A title stays with the first lines of its section, and the gap between two
    sections is dropped where a page starts.
    """

    painter: Artwork
    classes: tuple[_PageRows, _PageRows]
    lengths: tuple[int, int]
    gap_rows: int
    first_page_single_section: bool
    text: fallback_layout.FallbackCursor
    gap_left: int = 0
    following: tuple[fallback_layout.FallbackCursor, int] | None = None

    @property
    def done(self) -> bool:
        return self.text.done

    def mark(self) -> object:
        return self.text, self.gap_left

    def rewind(self, mark: object) -> None:
        assert isinstance(mark, tuple)
        self.text, self.gap_left = mark

    def advance(self) -> None:
        assert self.following is not None
        self.text, self.gap_left = self.following

    def peek(self, page: int, position: int) -> _Row | None:
        text = self.text
        if text.done or (page == 0 and self.first_page_single_section and text.section_index):
            return None
        rows = self.classes[min(page, 1)]
        prefix = f"p{page + 1}-fallback"
        if self.gap_left and position:
            self.following = text, self.gap_left - 1
            return _Row(_kept(_blank_row(self.painter, rows, prefix, position)))
        title = text.title
        if title is not None:
            self.following = text.after_title(), 0
            node = self.painter.row_node(
                rows.place,
                "title",
                {"title": title.title},
                f"{prefix}-{title.section_index}-{position}-0",
                height_mm=rows.row_height_mm,
            )
            placed = fallback_layout.FallbackPageEntry(title, position, None)
            return _Row(_kept(node), title.section_index, (placed,))
        section = text.section_index
        lines: list[fallback_layout.FallbackPageEntry] = []
        while len(lines) < rows.data.columns and text.section_index == section:
            line, text = text.line(self.lengths[min(page, 1)])
            lines.append(
                fallback_layout.FallbackPageEntry(line, position, line.line_number, len(lines))
            )
        self.following = text, self.gap_rows if text.section_index != section else 0
        return _Row(_lines_row(self.painter, rows, prefix, position, lines), section, tuple(lines))


def recovery_document(
    painter: Artwork, inputs: RenderInputs, context: DocumentRenderContext
) -> tuple[list[list[PaintPlan]], FallbackSummary]:
    document = painter.definition.document(inputs.doc_type)
    spec = document.recovery
    meta = inputs.recovery_meta
    if spec is None or meta is None:
        raise ValueError("Recovery artwork requires recovery metadata and layout")
    pagination = _paginate_passphrase(painter, spec.passphrase, meta)
    fields = recovery_fields(
        pagination.inline_meta, single_line_passphrase=spec.passphrase.single_line
    )
    values = document_values(context)
    values.update(fields.values())
    values.update(
        print_mode=pagination.inline_meta.passphrase_print_mode,
        page="Page 1 / 1",
        page_number=1,
        page_count=1,
    )
    later = {**values, **_later_fields(fields, bool(pagination.continuation_pages)).values()}

    classes = (
        _page_rows(painter, spec.first, document.first, values, "p1"),
        _page_rows(painter, spec.continuation, document.page(2), later, "p2"),
    )
    text = fallback_layout.fallback_text(inputs.fallback_sections or (), group_size=_GROUP_SIZE)
    source = _FallbackRows(
        painter,
        classes,
        (0, 0),
        spec.section_gap_rows,
        context.capabilities.recovery_first_page_single_section,
        text,
    )
    cut = _fallback_pages(source)

    count = len(cut) + len(pagination.continuation_pages)
    pages = []
    for number, taken in enumerate(cut, start=1):
        shown = {
            **(values if number == 1 else later),
            "page": f"Page {number} / {count}",
            "page_number": number,
            "page_count": count,
        }
        rows = _page_nodes(painter, classes[min(number, 2) - 1], number, taken)
        pages.append(
            painter.paint_plans(document.page(number), shown, prefix=f"p{number}", rows=rows)
        )
    values["page_count"] = count
    for part in pagination.continuation_pages:
        number = len(pages) + 1
        pages.append(_passphrase_page(painter, spec.passphrase.page, part, number, values))
    printed = _printed_pages(cut)
    sections = fallback_layout.printed_sections(text, printed)
    return pages, fallback_layout.build_fallback_summary(inputs, sections, printed)


def _page_rows(
    painter: Artwork,
    data: FallbackProfile,
    art: PageArtwork,
    values: Mapping[str, str | int],
    prefix: str,
) -> _PageRows:
    """Return the stack with rows of a page and the room the rest of the page leaves it."""
    place = painter.rows_place(art, values, prefix=prefix)
    return _PageRows(place, data, data.row_height * min(1, place.factors[1]))


def _fallback_pages(source: _FallbackRows) -> list[list[_Row]]:
    """Cut the fallback text into pages, with lines as long as each page prints them.

    A number printed in the text of its line takes room from the line. Longer numbers make
    shorter lines and so more of them: the text is cut again until the lengths hold.
    """
    widest = (0, 0)
    lengths = _line_lengths(source, widest)
    while True:
        pages = flow.break_rows(
            replace(source, lengths=lengths),
            lambda page: source.classes[min(page, 1)].place.room,
            "fallback",
        )
        printed = _printed_pages(pages)
        widest = (
            max(widest[0], fallback_layout.largest_line_number(printed[:1])),
            max(widest[1], fallback_layout.largest_line_number(printed[1:])),
        )
        measured = _line_lengths(source, widest)
        if measured == lengths:
            return pages
        if measured[0] > lengths[0] or measured[1] > lengths[1]:
            raise RuntimeError("fallback lines must not grow longer when their numbers do")
        lengths = measured


def _line_lengths(source: _FallbackRows, widest: tuple[int, int]) -> tuple[int, int]:
    first, continuation = source.classes
    return (
        _line_length(source.painter, first, widest[0]),
        _line_length(source.painter, continuation, widest[1]),
    )


def _line_length(painter: Artwork, rows: _PageRows, widest_number: int) -> int:
    """Return how many characters a line of this page has, with its spaces.

    A line is as long as the text of the row that prints it is wide. A number printed in
    the same text comes off that width; a number in a text of its own does not.
    """
    place, data = rows.place, rows.data
    gaps = (data.columns - 1) * place.column_gap_mm
    cell = flow.Size((place.room.width_mm - gaps) / data.columns, rows.row_height_mm)
    values = {"payload": ZBASE32_ALPHABET[0], "number": widest_number}
    room = painter.text_room(place, "row", "payload", values, cell)
    return measured_grouped_line_length(
        painter.surface,
        style=text_style(painter.definition, data.body_style),
        alphabet=ZBASE32_ALPHABET,
        group_size=_GROUP_SIZE,
        max_width_mm=room.width_mm - room.lead_mm,
        safety_mm=data.safety,
    )


def _printed_pages(pages: Sequence[Sequence[_Row]]) -> tuple[fallback_layout.FallbackPage, ...]:
    """Return what each page prints of the fallback text, for the check that none is lost."""
    return tuple(
        fallback_layout.FallbackPage(number, tuple(entry for row in rows for entry in row.entries))
        for number, rows in enumerate(pages, start=1)
    )


def _page_nodes(
    painter: Artwork, rows: _PageRows, number: int, taken: Sequence[_Row]
) -> list[flow.Node]:
    """Return the rows of a page, each section on its card, then empty rows if it draws them."""
    prefix = f"p{number}-fallback"
    result: list[flow.Node] = []
    for section, group in groupby(taken, key=lambda row: row.section):
        built = [row.node for row in group]
        if section is None or "section" not in rows.templates:
            result.extend(built)
            continue
        key = f"{prefix}-section-{section}"
        card = painter.row_node(rows.place, "section", {}, key)
        lines = flow.Stack(f"{key}-rows", flow.Sizing(), tuple(built))
        result.append(flow.Stack(key, flow.Sizing(), (card, lines), "layers"))
    if "empty" in rows.templates:
        spare = flow.spare_rows(taken, rows.place.room, rows.row_height_mm)
        result.extend(
            _blank_row(painter, rows, prefix, len(taken) + index) for index in range(spare)
        )
    return result


def _blank_row(painter: Artwork, rows: _PageRows, prefix: str, position: int) -> flow.Node:
    """Return a row without text: the empty row of the page if it draws one."""
    height = rows.row_height_mm
    if "empty" in rows.templates:
        key = f"{prefix}-empty-{position}"
        return painter.row_node(rows.place, "empty", {}, key, height_mm=height)
    return flow.Stack(f"{prefix}-gap-{position}", flow.Sizing(height=height), ())


def _lines_row(
    painter: Artwork,
    rows: _PageRows,
    prefix: str,
    position: int,
    lines: Sequence[fallback_layout.FallbackPageEntry],
) -> flow.Node:
    """Return the lines of one row, side by side when the page has columns."""
    place, height = rows.place, rows.row_height_mm
    cells: list[flow.Node | None] = [None] * rows.data.columns
    for placed in lines:
        entry = placed.entry
        assert isinstance(entry, fallback_layout.FallbackLineEntry)
        key = f"{prefix}-{entry.section_index}-{position}-{placed.column_index}"
        values = {"payload": entry.text, "number": entry.line_number}
        cells[placed.column_index] = painter.row_node(place, "row", values, key, height_mm=height)
    if len(cells) == 1 and cells[0] is not None:
        return cells[0]
    return painter.cells_node(place, f"{prefix}-row-{position}", cells, height)


def _kept(node: flow.Node) -> flow.Node:
    """Return a row that stays on the page of the row after it."""
    assert is_dataclass(node) and not isinstance(node, type)
    return replace(node, sizing=replace(node.sizing, keep_with_next=True))


def _paginate_passphrase(
    painter: Artwork, spec: PassphraseLayout, meta: RecoveryMeta
) -> RecoveryPassphrasePagination:
    if (
        spec.single_line
        and meta.passphrase_lines
        and meta.passphrase_print_mode == PASSPHRASE_PRINT_MODE_LITERAL
    ):
        meta = replace(meta, passphrase_lines=(" ".join(meta.passphrase_lines),))
    room = _continuation_room(painter, spec.page)
    return paginate_recovery_passphrase(
        painter.surface,
        meta,
        style=text_style(painter.definition, spec.style),
        guidance_style=text_style(painter.definition, spec.guidance_style),
        max_width_mm=spec.width * painter.scale[0],
        inline_height_mm=spec.height,
        continuation_width_mm=room.width_mm,
        continuation_height_mm=room.height_mm,
        line_height_multiplier=spec.line_height,
    )


def _continuation_room(painter: Artwork, page: PageArtwork) -> flow.Size:
    """Return the room of the text that prints a passphrase on a page of its own."""
    scale_x, scale_y = painter.scale
    for element in expanded_elements(painter.definition, page.elements):
        if "{continuation_text}" in element.text:
            _, _, width, height = element.box
            return flow.Size(width * scale_x, height * scale_y)
    raise ValueError("the passphrase page has no text that prints {continuation_text}")


def _passphrase_page(
    painter: Artwork,
    art: PageArtwork,
    part: RecoveryPassphraseContinuationPage,
    number: int,
    values: Mapping[str, str | int],
) -> list[PaintPlan]:
    return painter.paint_plans(
        art,
        {
            **values,
            "page_number": number,
            "continuation_index": part.page_index,
            "continuation_count": part.total_pages,
            "continuation_text": part.text,
            "continuation_instructions": part.instructions,
            "print_mode": part.print_mode,
        },
        prefix=f"p{number}",
    )


def _later_fields(fields: RecoveryFields, has_continuation: bool) -> RecoveryFields:
    """Return what later pages show: a passphrase that has pages of its own is not repeated."""
    if has_continuation:
        return replace(fields, passphrase=replace(fields.passphrase, value_lines=(), guidance=""))
    return fields
