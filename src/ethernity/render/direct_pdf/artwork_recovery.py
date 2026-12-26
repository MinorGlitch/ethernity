"""Recovery documents: fallback lines as rows of the page's stack, and a long passphrase."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field, is_dataclass, replace
from functools import cached_property
from itertools import groupby

from ethernity.render.direct_pdf import fallback_layout, flow
from ethernity.render.direct_pdf.artwork import (
    Artwork,
    document_values,
    expanded_elements,
    text_style,
)
from ethernity.render.direct_pdf.document_inputs import DocumentRenderContext
from ethernity.render.direct_pdf.fallback_rows import (
    GROUP_SIZE,
    LineRows,
    NoRoomForLine,
    StandInLines,
)
from ethernity.render.direct_pdf.metadata import RecoveryFields, recovery_fields
from ethernity.render.direct_pdf.page import PaintPlan
from ethernity.render.direct_pdf.recovery_metadata import (
    PassphraseRoom,
    RecoveryPassphraseContinuationPage,
    RecoveryPassphrasePagination,
    paginate_recovery_passphrase,
)
from ethernity.render.direct_pdf.types import PdfRect
from ethernity.render.recovery_meta import PASSPHRASE_PRINT_MODE_LITERAL, RecoveryMeta
from ethernity.render.template import PageArtwork, PassphraseLayout
from ethernity.render.types import FallbackSummary, RenderInputs


@dataclass(frozen=True)
class _PageRows:
    """The rows of a page, and the height they have on it."""

    rows: LineRows

    @cached_property
    def line_length(self) -> int:
        return self.rows.line_length()

    @property
    def row_height_mm(self) -> float:
        """Return the height of a row; rows that fill share out the room of their stack."""
        rows = self.rows
        count = flow.spare_rows((), rows.room, rows.row_height_mm)
        if not rows.layout.fill_rows or not count:
            return rows.row_height_mm
        return rows.room.height_mm / count

    @property
    def title_height_mm(self) -> float:
        return max(self.row_height_mm, self.rows.title_height_mm)

    def numbered_to(self, widest_number: int) -> _PageRows:
        return _PageRows(self.rows.with_numbers_to(widest_number))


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

    A page prints lines as long as its rows are wide. A title stays with the first lines of
    its section, and the gap between two sections is dropped where a page starts.

    The lines of a section on a page are a block, numbered down each of its columns. Two
    lines that follow each other never stand in one row, where a reader of the page would
    take them for one line. So the first row of a block brings one line and the second row
    the rest of two full rows: a block of one row holds one line, and a block of more rows
    holds as many lines as it has places.

    ``classes`` are the rows of the first page and of the pages after it. ``longest`` is the
    longest number that a page keeps a column for, by the page counted from zero.
    ``block_row`` counts the rows of the block that the next line belongs to.
    """

    classes: tuple[_PageRows, _PageRows]
    first_page_single_section: bool
    text: fallback_layout.FallbackCursor
    longest: Mapping[int, int] = field(default_factory=dict)
    gap_left: int = 0
    block_row: int = 0
    following: tuple[fallback_layout.FallbackCursor, int, int] | None = None
    _made: dict[tuple[int, int], _PageRows] = field(default_factory=dict, init=False, repr=False)

    @property
    def done(self) -> bool:
        return self.text.done

    def page_rows(self, page: int) -> _PageRows:
        """Return the rows of a page, with a column for the longest number it prints."""
        longest = self.longest.get(page, 0)
        made = (min(page, 1), len(str(longest)))
        if made not in self._made:
            self._made[made] = self.classes[made[0]].numbered_to(longest)
        return self._made[made]

    def mark(self) -> object:
        return self.text, self.gap_left, self.block_row

    def rewind(self, mark: object) -> None:
        assert isinstance(mark, tuple)
        self.text, self.gap_left, self.block_row = mark

    def advance(self) -> None:
        assert self.following is not None
        self.text, self.gap_left, self.block_row = self.following

    def peek(self, page: int, position: int) -> _Row | None:
        text = self.text
        if text.done or (page == 0 and self.first_page_single_section and text.section_index):
            return None
        page_rows = self.page_rows(page)
        rows = page_rows.rows
        prefix = f"p{page + 1}-fallback"
        if self.gap_left and position:
            self.following = text, self.gap_left - 1, 0
            return _Row(_kept(_blank_row(page_rows, prefix, position)))
        title = text.title
        if title is not None:
            self.following = text.after_title(), 0, 0
            placed = fallback_layout.FallbackPageEntry(title, position, None)
            return _Row(_title_row(page_rows, prefix, placed), title.section_index, (placed,))
        section = text.section_index
        block_row = self.block_row if position else 0
        lines: list[fallback_layout.FallbackPageEntry] = []
        while len(lines) < _lines_of_row(block_row, rows.columns) and text.section_index == section:
            line, text = text.line(page_rows.line_length)
            lines.append(fallback_layout.FallbackPageEntry(line, position, line.line_number))
        if text.section_index != section:
            self.following = text, rows.layout.section_gap_rows, 0
        else:
            self.following = text, 0, block_row + 1
        # A row of the height of any row of lines, named like the first line of this one:
        # where the lines stand is dealt when the page is cut.
        node = rows.blank(f"{prefix}-{section}-{position}-0", height_mm=page_rows.row_height_mm)
        return _Row(node, section, tuple(lines))


def _lines_of_row(block_row: int, columns: int) -> int:
    """Return how many lines a row brings to its block, by its place in the block.

    A block of one row holds one line. The second row brings what two full rows hold, and
    every row after it one more row of lines.
    """
    if block_row == 0:
        return 1
    return 2 * columns - 1 if block_row == 1 else columns


def recovery_document(
    painter: Artwork, inputs: RenderInputs, context: DocumentRenderContext, *, where: str
) -> tuple[list[list[PaintPlan]], FallbackSummary]:
    """Return the pages of a recovery document; ``where`` names it when a page is refused."""
    document = painter.definition.document(inputs.doc_type)
    spec = document.recovery
    meta = inputs.recovery_meta
    if spec is None or meta is None:
        raise ValueError("Recovery artwork requires recovery metadata and layout")
    pagination = _paginate_passphrase(painter, spec.passphrase, meta)
    first_details, later_details = _details(spec.passphrase, pagination)
    values = {**document_values(context), **first_details, "page_number": 1, "page_count": 1}
    later = {**values, **later_details}

    classes = (
        _page_rows(painter, document.first, values, "p1", where),
        _page_rows(painter, document.page(2), later, "p2", where),
    )
    text = fallback_layout.fallback_text(inputs.fallback_sections or (), group_size=GROUP_SIZE)
    single = context.capabilities.recovery_first_page_single_section
    cut, rows_of = _fallback_pages(_FallbackRows(classes, single, text))

    count = len(cut) + len(pagination.continuation_pages)
    pages = []
    for number, taken in enumerate(cut, start=1):
        shown = {
            **(values if number == 1 else later),
            "page_number": number,
            "page_count": count,
        }
        rows = _page_nodes(rows_of.page_rows(number - 1), number, taken)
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


def recovery_details(
    painter: Artwork, spec: PassphraseLayout, meta: RecoveryMeta, *, page_number: int
) -> dict[str, str | int]:
    """Return the words that this page of the text prints for the recovery details."""
    first, later = _details(spec, _paginate_passphrase(painter, spec, meta))
    return first if page_number == 1 else later


def _details(
    spec: PassphraseLayout, pagination: RecoveryPassphrasePagination
) -> tuple[dict[str, str | int], dict[str, str | int]]:
    """Return the words of the recovery details on the first page and on the later ones."""
    meta = pagination.inline_meta
    fields = recovery_fields(meta, single_line_passphrase=spec.single_line)
    later = _later_fields(fields, bool(pagination.continuation_pages))
    mode: dict[str, str | int] = {"print_mode": meta.passphrase_print_mode}
    return fields.values() | mode, later.values() | mode


def stand_in_rows(
    painter: Artwork,
    art: PageArtwork,
    values: Mapping[str, str | int],
    prefix: str,
    lines: int | None,
    *,
    where: str,
) -> StandInLines:
    """Return rows that take the room of this many lines, at most as many as the page holds.

    Without a count the page is full. Its lines have no titles between them.
    """
    page_rows = _page_rows(painter, art, values, prefix, where)
    rows, height = page_rows.rows, page_rows.row_height_mm
    count = flow.spare_rows((), rows.room, height)
    if lines is not None:
        count = min(count, -(-lines // rows.columns))
    columns = [[height] * count] * rows.columns
    return StandInLines.of(rows, f"{prefix}-stand-in", columns, height)


def _page_rows(
    painter: Artwork,
    art: PageArtwork,
    values: Mapping[str, str | int],
    prefix: str,
    where: str,
) -> _PageRows:
    """Return the rows of a page at the first size at which a line holds a group."""
    place = painter.rows_place(art, values, prefix=prefix)
    stack = place.element.stack
    if stack is None or stack.lines is None:
        raise ValueError(f"{place.key}: a recovery page prints its text in a stack with lines")
    refusal: NoRoomForLine | None = None
    for size in stack.lines.sizes:
        rows = LineRows(painter, place, size, values=values)
        try:
            rows.line_length()
        except NoRoomForLine as exc:
            refusal = exc
            continue
        return _PageRows(rows)
    raise ValueError(f"{where}: {place.key}: {refusal}") from refusal


def _fallback_pages(source: _FallbackRows) -> tuple[list[list[_Row]], _FallbackRows]:
    """Cut the fallback text into pages, with lines as long as each page prints them.

    A page with longer numbers has shorter lines, so the text is cut until the column of
    numbers of every page holds.
    """

    def cut(longest: Mapping[int, int]) -> tuple[list[list[_Row]], _FallbackRows]:
        sized = replace(source, longest=dict(longest))
        pages = flow.break_rows(sized, lambda page: sized.page_rows(page).rows.room, "fallback")
        return pages, sized

    return fallback_layout.cut_until_numbers_fit(cut, lambda made: _printed_pages(made[0]))


def _printed_pages(pages: Sequence[Sequence[_Row]]) -> tuple[fallback_layout.FallbackPage, ...]:
    """Return what each page prints of the fallback text, for the check that none is lost."""
    return tuple(
        fallback_layout.FallbackPage(
            number, tuple(entry for part in _parts(rows) for entry in _placed(part))
        )
        for number, rows in enumerate(pages, start=1)
    )


def _parts(rows: Sequence[_Row]) -> Iterator[list[_Row]]:
    """Return the rows of a page in parts: each block of lines, and every other row alone."""
    for (_, lines), group in groupby(rows, key=lambda row: (row.section, _has_lines(row))):
        part = list(group)
        if lines:
            yield part
        else:
            yield from ([row] for row in part)


def _has_lines(row: _Row) -> bool:
    return bool(row.entries) and isinstance(row.entries[0].entry, fallback_layout.FallbackLineEntry)


def _placed(part: Sequence[_Row]) -> tuple[fallback_layout.FallbackPageEntry, ...]:
    """Return what a part prints and where: the lines of a block go down each column in turn."""
    entries = [entry for row in part for entry in row.entries]
    if not _has_lines(part[0]):
        return tuple(entries)
    first, count = entries[0].row_index, len(part)
    return tuple(
        replace(entry, row_index=first + index % count, column_index=index // count)
        for index, entry in enumerate(entries)
    )


def _page_nodes(page_rows: _PageRows, number: int, taken: Sequence[_Row]) -> list[flow.Node]:
    """Return the rows of a page: its head, each section on its card, then empty rows."""
    rows = page_rows.rows
    prefix = f"p{number}-fallback"
    result: list[flow.Node] = []
    head = rows.head(f"{prefix}-head")
    if head is not None:
        result.append(head)
    for section, group in groupby(taken, key=lambda row: row.section):
        built = [
            node for part in _parts(list(group)) for node in _part_nodes(page_rows, prefix, part)
        ]
        if section is None or rows.layout.section is None:
            result.extend(built)
        else:
            result.append(rows.section(f"{prefix}-section-{section}", built))
    if rows.layout.empty_rows:
        spare = flow.spare_rows(taken, rows.room, page_rows.row_height_mm)
        result.extend(_blank_row(page_rows, prefix, len(taken) + index) for index in range(spare))
    return result


def _blank_row(page_rows: _PageRows, prefix: str, position: int) -> flow.Node:
    """Return a row without text."""
    return page_rows.rows.blank(f"{prefix}-empty-{position}", height_mm=page_rows.row_height_mm)


def _title_row(
    page_rows: _PageRows, prefix: str, placed: fallback_layout.FallbackPageEntry
) -> flow.Node:
    """Return the row of a title, which stays on the page of the lines under it."""
    entry = placed.entry
    assert isinstance(entry, fallback_layout.FallbackTitleEntry)
    key = f"{prefix}-{entry.section_index}-{placed.row_index}-{placed.column_index}"
    return _kept(page_rows.rows.title(key, entry.title, height_mm=page_rows.title_height_mm))


def _part_nodes(page_rows: _PageRows, prefix: str, part: Sequence[_Row]) -> list[flow.Node]:
    """Return a part of a page as rows of its stack: a title, a row without text, or a block.

    A block with columns is one row of its stack. Its columns are painted one after the
    other, which is the order its lines are read in.
    """
    rows = page_rows.rows
    if not part[0].entries:
        return [part[0].node]
    if not _has_lines(part[0]):
        return [_title_row(page_rows, prefix, part[0].entries[0])]
    columns: list[list[flow.Node]] = [[] for _ in range(rows.columns)]
    for placed in _placed(part):
        entry = placed.entry
        assert isinstance(entry, fallback_layout.FallbackLineEntry)
        key = f"{prefix}-{entry.section_index}-{placed.row_index}-{placed.column_index}"
        columns[placed.column_index].append(
            rows.line(key, entry.text, entry.line_number, height_mm=page_rows.row_height_mm)
        )
    if rows.columns == 1:
        return columns[0]
    first = part[0].entries[0]
    return [rows.in_columns(f"{prefix}-{first.entry.section_index}-{first.row_index}", columns)]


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
    room = PassphraseRoom(
        first=flow.Size(spec.width * painter.scale[0], spec.height),
        later=_continuation_room(painter, spec.page),
        style=text_style(painter.definition, spec.style),
        guidance_style=text_style(painter.definition, spec.guidance_style),
        line_height=spec.line_height,
    )
    return paginate_recovery_passphrase(painter.surface, meta, room)


def _continuation_room(painter: Artwork, page: PageArtwork) -> flow.Size:
    """Return the room of the text that prints a passphrase on a page of its own.

    The room is the box the design gives that text, so the text stands outside a stack.
    """
    scale_x, scale_y = painter.scale
    for element in expanded_elements(painter.definition, page.elements):
        if "{continuation_text}" in element.text:
            _, _, width, height = element.box
            return flow.Size(width * scale_x, height * scale_y)
    raise ValueError(
        "the passphrase page has no text outside a stack that prints {continuation_text}"
    )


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
