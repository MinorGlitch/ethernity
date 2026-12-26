"""The rows that print fallback text: the number of a line, a gap, and its words.

Every document that prints fallback text makes its rows here, so a line looks and is
measured the same on a recovery page and on a sheet. The number has a column of its own,
as wide as the longest number of its page; the words take the rest of the row and hold as
many groups as fit them. Both stand on one baseline in the middle of the row's height.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import cached_property

from ethernity.encoding.zbase32 import ZBASE32_ALPHABET
from ethernity.render.direct_pdf import flow
from ethernity.render.direct_pdf.artwork import Artwork, RowsPlace, bound_text, text_style
from ethernity.render.direct_pdf.page import PaintPlan
from ethernity.render.direct_pdf.surface import TextStyle
from ethernity.render.direct_pdf.text_measure import measured_grouped_line_length
from ethernity.render.direct_pdf.types import PdfRect
from ethernity.render.template import FallbackLines, LayoutElement, LineSize

GROUP_SIZE = 4
_DIGITS = "0123456789"
# A number has at least this many digits, so the first lines are numbered 01, 02, ...
_LEAST_DIGITS = 2
# A number that is scaled down with the words stays readable.
_SMALLEST_NUMBER_PT = 6.5
# Wide enough for every letter of the alphabet, to measure how high a line is.
_SAMPLE_WIDTH_MM = 1000.0


class NoRoomForLine(ValueError):
    """A row is too narrow for one group of a fallback line."""


def number_label(number: int) -> str:
    """Return the number of a line as it is printed: the label recovery ignores."""
    return f"{number:0{_LEAST_DIGITS}d}."


@dataclass(frozen=True)
class LineRows:
    """The rows of one stack at one size, with numbers up to ``widest_number``."""

    painter: Artwork
    place: RowsPlace
    size: LineSize
    widest_number: int = 0
    # The words of the document, for the head that names the columns.
    values: Mapping[str, str | int] = field(default_factory=dict)

    @property
    def layout(self) -> FallbackLines:
        stack = self.place.element.stack
        assert stack is not None and stack.lines is not None
        return stack.lines

    @property
    def columns(self) -> int:
        return self.size.columns

    @property
    def numbered(self) -> bool:
        return self.layout.number_style is not None

    @cached_property
    def room(self) -> flow.Size:
        """Return the room the rows of a page have under the head of its columns."""
        head = self.head_height_mm
        return flow.Size(self.place.room.width_mm, self.place.room.height_mm - head)

    @cached_property
    def cell_width_mm(self) -> float:
        gaps = (self.columns - 1) * self.place.column_gap_mm
        return (self.place.room.width_mm - gaps) / self.columns

    @cached_property
    def row_height_mm(self) -> float:
        """Return the height of a row: its text and its padding.

        The text is as high as the highest and the deepest letter of a line need.
        """
        cells = self._line_cells("measure", ZBASE32_ALPHABET, self.widest_number)
        return self._cells("measure", cells).measure(_SAMPLE_WIDTH_MM).height_mm

    @cached_property
    def title_height_mm(self) -> float:
        """Return the height of a title row: that of a line unless its text is higher."""
        cells = self._title_cells("measure", ZBASE32_ALPHABET)
        title = self._cells("measure", cells, padded_down=False)
        return max(self.row_height_mm, title.measure(_SAMPLE_WIDTH_MM).height_mm)

    @cached_property
    def head_height_mm(self) -> float:
        head = self.head("measure")
        return 0.0 if head is None else flow.row_height(head, self.place.room.width_mm)

    @cached_property
    def number_width_mm(self) -> float:
        """Return the width of the column of numbers: the longest number, measured."""
        if not self.numbered:
            return 0.0
        digits = max(_LEAST_DIGITS, len(str(self.widest_number)))
        style = self._number_style
        width = max(
            self.painter.surface.measure_text_width(digit * digits + ".", style)
            for digit in _DIGITS
        )
        head = self.layout.head
        if head is not None and head.number:
            named = text_style(self.painter.definition, head.style)
            text = bound_text("number-name", head.number, self.values)
            width = max(width, self.painter.surface.measure_text_width(text, named))
        return width

    def with_numbers_to(self, widest_number: int) -> LineRows:
        """Return the same rows with room for numbers up to this one."""
        if widest_number == self.widest_number:
            return self
        return replace(self, widest_number=widest_number)

    def line_length(self) -> int:
        """Return how many characters a line of these rows has, with its spaces.

        A line holds as many groups as fit the width its words are printed in. A row that
        holds no group is refused.
        """
        style = self._words_style
        # A mistake of the design in a row is its own error, so the row is made before the
        # room is asked for. Everything raised after that says the row is too narrow: no room
        # for a cell, or words with less room than one letter.
        row = self.line("measure", ZBASE32_ALPHABET[0], self.widest_number)
        assert isinstance(row, flow.Stack)
        rect = PdfRect(0.0, 0.0, self.cell_width_mm, self.row_height_mm)
        try:
            width = next(
                place.width_mm for node, place in row.leaves(rect) if node.key == "measure-words"
            )
            return measured_grouped_line_length(
                self.painter.surface,
                style=style,
                alphabet=ZBASE32_ALPHABET,
                group_size=GROUP_SIZE,
                max_width_mm=width,
                safety_mm=self.layout.safety,
            )
        except ValueError as exc:
            raise NoRoomForLine(
                f"a row {self.cell_width_mm:.1f} mm wide has no room for one group of a"
                f" fallback line at {style.size_pt:g} pt"
            ) from exc

    def line(
        self,
        key: str,
        text: str,
        number: int,
        *,
        height_mm: float | None = None,
        space_after_mm: float = 0,
    ) -> flow.Node:
        """Return the row of one line."""
        cells = self._line_cells(key, text, number)
        return self._row(key, cells, height_mm or self.row_height_mm, space_after_mm)

    def title(self, key: str, title: str, *, height_mm: float | None = None) -> flow.Node:
        """Return the row of the title of a section."""
        layout = self.layout
        behind: list[flow.Node] = []
        if layout.title_fill or layout.title_stroke:
            panel = _element(
                "title-box",
                "panel",
                fill=layout.title_fill,
                stroke=layout.title_stroke,
                line_width=layout.line_width,
            )
            behind.append(self.painter.element_node(panel, {}, key))
        cells = self._cells(key, self._title_cells(key, title), padded_down=False)
        sizing = flow.Sizing(height=height_mm or self.title_height_mm)
        return flow.Stack(key, sizing, (*behind, cells), "layers")

    def text_span_mm(self) -> tuple[float, float]:
        """Return where the text of a line starts and ends in its column, its number included."""
        row = self.line("measure", ZBASE32_ALPHABET[0], self.widest_number)
        assert isinstance(row, flow.Stack)
        rect = PdfRect(0.0, 0.0, self.cell_width_mm, self.row_height_mm)
        texts = [
            place
            for node, place in row.leaves(rect)
            if node.key in ("measure-number", "measure-words")
        ]
        return min(text.x_mm for text in texts), max(text.right_mm for text in texts)

    def blank(self, key: str, *, height_mm: float | None = None) -> flow.Node:
        """Return a row without text, with the rule of a row if rows have one."""
        return self._row(key, (), height_mm or self.row_height_mm, 0)

    def head(self, key: str) -> flow.Node | None:
        """Return the row that names the columns, or nothing if the design has none."""
        head = self.layout.head
        if head is None:
            return None
        cells: list[flow.Node] = []
        if self.numbered:
            cells.append(self._named(key, "number", head.number, self.number_width_mm))
        left = self._edges(self.layout.words_padding)[3]
        cells.append(self._named(key, "words", head.words, "fill", (0, 0, 0, left)))
        after = self._after(key)
        if after is not None:
            _, right, _, left = after.sizing.margin
            width = after.sizing.width
            assert isinstance(width, (int, float))
            cells.append(self._named(key, "after", head.after, width, (0, right, 0, left)))
        top, _, bottom, _ = self._edges(head.padding)
        _, right, _, left = self.padding
        edges = (top, right, bottom, left)
        return flow.Stack(key, flow.Sizing(), tuple(cells), "across", self.gap_mm, edges, "center")

    def _named(
        self,
        key: str,
        name: str,
        text: str,
        width: flow.Extent,
        margin: flow.Edges = (0, 0, 0, 0),
    ) -> flow.Node:
        """Return the name of one column over it, or its empty place."""
        head = self.layout.head
        assert head is not None
        if not text:
            return flow.Stack(f"{key}-{name}", flow.Sizing(width=width, margin=margin), ())
        align = "center" if name == "after" else "left"
        element = _text(f"{name}-name", text, head.style, align=align, fit="shrink")
        return self._leaf(key, element, self.values, width=width, margin=margin)

    def section(self, key: str, rows: Sequence[flow.Node]) -> flow.Node:
        """Return the rows of one section on the card the design draws behind them."""
        card = self.layout.section
        assert card is not None
        behind = self.painter.element_node(card, {}, key, factors=self.place.factors)
        lines = flow.Stack(f"{key}-rows", flow.Sizing(), tuple(rows))
        return flow.Stack(key, flow.Sizing(), (behind, lines), "layers")

    def in_columns(self, key: str, columns: Sequence[Sequence[flow.Node]]) -> flow.Node:
        """Return rows that are already cut into columns as one node for their stack."""
        stacks = tuple(
            flow.Stack(
                f"{key}-column-{index}",
                flow.Sizing(width="fill"),
                tuple(columns[index]) if index < len(columns) else (),
            )
            for index in range(self.columns)
        )
        return flow.Stack(
            f"{key}-columns", flow.Sizing(), stacks, "across", self.place.column_gap_mm
        )

    @cached_property
    def padding(self) -> flow.Edges:
        """Return the padding of a row in printed millimetres."""
        edges = self._edges(self.size.padding or self.layout.padding)
        if self._words_on_panel:
            return edges
        cells = self._line_cells("measure", ZBASE32_ALPHABET, self.widest_number)
        row = flow.Stack("measure", flow.Sizing(), cells, "across", self.gap_mm, align="center")
        return self._around(edges, row.measure(_SAMPLE_WIDTH_MM).height_mm)

    @property
    def gap_mm(self) -> float:
        return self.layout.gap * self.place.factors[0]

    @property
    def _lower(self) -> float:
        """Return how much lower a row is than on the drawing: never higher."""
        return min(1.0, self.place.factors[1]) if self.layout.scale_height else 1.0

    @property
    def _words_on_panel(self) -> bool:
        top, _, bottom, _ = self.layout.words_padding
        return bool(top or bottom)

    def _edges(self, edges: flow.Edges) -> flow.Edges:
        """Return edges in printed millimetres: across they follow the scale of the stack."""
        across, down = self.place.factors[0], self._lower
        top, right, bottom, left = edges
        return top * down, right * across, bottom * down, left * across

    def _around(self, edges: flow.Edges, text_mm: float) -> flow.Edges:
        """Return the edges around text on paper that is lower than the drawing.

        The row is lower by as much as the paper, and its text keeps its size: the edges
        over and under the text give up what the text does not.
        """
        less = text_mm * (1 - self._lower) / 2
        top, right, bottom, left = edges
        return max(0.0, top - less), right, max(0.0, bottom - less), left

    @cached_property
    def _words_style(self) -> TextStyle:
        style = text_style(self.painter.definition, self.layout.style)
        return replace(style, size_pt=self.size.font_size) if self.size.font_size else style

    @cached_property
    def _number_style(self) -> TextStyle:
        """Return the style of a number; a size set for the words scales it with them."""
        style = text_style(self.painter.definition, self.layout.number_style or "")
        if not self.size.font_size:
            return style
        words = text_style(self.painter.definition, self.layout.style)
        scaled = style.size_pt * self.size.font_size / words.size_pt
        return replace(style, size_pt=max(scaled, min(style.size_pt, _SMALLEST_NUMBER_PT)))

    @cached_property
    def _line_base(self) -> float:
        """Return how far under the middle of a row the baseline of its line stands."""
        ink = self.painter.surface.text_ink_metrics(ZBASE32_ALPHABET, self._words_style)
        return (ink.ascent_mm - ink.descent_mm) / 2

    def _on_baseline(self, leaf: flow.Leaf, text: str, style: TextStyle) -> flow.Leaf:
        """Return text that stands on the baseline of its row, whatever letters it has.

        Text is printed with its ink in the middle of its box, so a line without a letter
        that reaches below the baseline would stand lower than a line with one.
        """
        ink = self.painter.surface.text_ink_metrics(text, style)
        down = self._line_base - (ink.ascent_mm - ink.descent_mm) / 2
        plan = leaf.plan
        return replace(leaf, plan=lambda rect: plan(replace(rect, y_mm=rect.y_mm + down)))

    def _line_cells(self, key: str, text: str, number: int) -> tuple[flow.Node, ...]:
        cells: list[flow.Node] = []
        if self.numbered:
            label = number_label(number)
            style = self._number_style
            element = _text("number", "{label}", self.layout.number_style, align="right")
            leaf = self._leaf(
                key, element, {"label": label}, width=self.number_width_mm, size=style.size_pt
            )
            cells.append(self._on_baseline(leaf, label, style))
        cells.append(self._words(key, text))
        after = self._after(key)
        if after is not None:
            cells.append(after)
        return tuple(cells)

    def _words(self, key: str, text: str) -> flow.Node:
        """Return the words of a line, on their panel if the design draws one."""
        layout = self.layout
        style = self._words_style
        element = _text("words", "{line}", layout.style)
        leaf = self._leaf(key, element, {"line": text}, size=style.size_pt)
        leaf = replace(leaf, sizing=replace(leaf.sizing, margin=self._words_margin))
        leaf = self._on_baseline(leaf, text, style)
        behind: list[flow.Node] = []
        if layout.words_fill or layout.words_stroke:
            panel = _element(
                "words-box",
                "panel",
                fill=layout.words_fill,
                stroke=layout.words_stroke,
                line_width=layout.line_width,
            )
            behind.append(self.painter.element_node(panel, {}, key))
        return flow.Stack(
            f"{key}-cell",
            flow.Sizing(width="fill"),
            (*behind, leaf),
            "layers",
            justify="center",
        )

    @cached_property
    def _words_margin(self) -> flow.Edges:
        """Return the room between the words and the edges of their panel."""
        edges = self._edges(self.layout.words_padding)
        if not self._words_on_panel:
            return edges
        sample = self._leaf(
            "measure",
            _text("words", "{line}", self.layout.style),
            {"line": ZBASE32_ALPHABET},
            size=self._words_style.size_pt,
        )
        return self._around(edges, sample.measure(_SAMPLE_WIDTH_MM).height_mm)

    def _title_cells(self, key: str, title: str) -> tuple[flow.Node, ...]:
        layout = self.layout
        align = "center" if layout.title_align == "center" else "left"
        element = _text("title", "{title}", layout.title_style, align=align, fit="shrink")
        leaf = self._leaf(key, element, {"title": title}, size=self.size.title_size)
        if layout.title_align != "words" or not self.numbered:
            return (leaf,)
        left = self._edges(layout.words_padding)[3]
        column = flow.Stack(f"{key}-indent", flow.Sizing(width=self.number_width_mm + left), ())
        return (column, leaf)

    def _after(self, key: str) -> flow.Leaf | flow.Stack | None:
        after = self.layout.after
        if after is None:
            return None
        node = self.painter.element_node(after, self.values, key, factors=self.place.factors)
        assert isinstance(node, (flow.Leaf, flow.Stack))
        return node

    def _leaf(
        self,
        key: str,
        element: LayoutElement,
        values: Mapping[str, str | int],
        *,
        width: flow.Extent = "fill",
        size: float | None = None,
        margin: flow.Edges = (0, 0, 0, 0),
    ) -> flow.Leaf:
        """Return one line of text as high as its letters, in printed millimetres."""
        if size is not None:
            element = element.model_copy(update={"font_size": size})
        leaf = self.painter.element_node(element, values, key)
        assert isinstance(leaf, flow.Leaf)
        return replace(leaf, sizing=flow.Sizing(width=width, height="content", margin=margin))

    def _cells(
        self, key: str, cells: Sequence[flow.Node], *, padded_down: bool = True
    ) -> flow.Stack:
        """Return the cells of a row side by side inside its padding, on one middle line."""
        top, right, bottom, left = self.padding
        padding = (top, right, bottom, left) if padded_down else (0.0, right, 0.0, left)
        return flow.Stack(
            f"{key}-cells",
            flow.Sizing(),
            tuple(cells),
            "across",
            self.gap_mm,
            padding,
            "center",
        )

    def _row(
        self, key: str, cells: Sequence[flow.Node], height_mm: float, space_after_mm: float
    ) -> flow.Stack:
        layers: list[flow.Node] = []
        if self.layout.rule:
            rule = _element("rule", "rule", fill=self.layout.rule)
            line = self.painter.element_node(rule, {}, key)
            assert isinstance(line, flow.Leaf)
            layers.append(replace(line, sizing=flow.Sizing(height=self.layout.rule_width)))
        if cells:
            layers.append(self._cells(key, cells))
        sizing = flow.Sizing(height=height_mm, margin=(0, 0, space_after_mm, 0))
        return flow.Stack(key, sizing, tuple(layers), "layers", justify="end")


@dataclass(frozen=True)
class LineColumn:
    """A column of fallback text: the room its rows take, how high a row is, and its ink.

    ``rect`` is as wide as the text of a line, its number included.
    """

    rect: PdfRect
    line_mm: float
    ink: str


@dataclass(frozen=True)
class StandInLines:
    """Rows without text that take the room of the rows of a document that does not exist yet.

    ``nodes`` are what the stack of the page is given. When it has placed them, ``columns``
    tells where the text of its rows will be.
    """

    rows: LineRows
    row_height_mm: float
    nodes: tuple[flow.Node, ...]
    _placed: tuple[tuple[_StandInRow, ...], ...]

    @classmethod
    def of(
        cls, rows: LineRows, key: str, columns: Sequence[Sequence[float]], row_height_mm: float
    ) -> StandInLines:
        """Return the rows of a page: the heights of those of each column, under its head."""
        placed = tuple(
            tuple(
                _StandInRow(f"{key}-{column}-{index}", flow.Sizing(height=height))
                for index, height in enumerate(heights)
            )
            for column, heights in enumerate(columns)
        )
        head = rows.head(f"{key}-head")
        heads = () if head is None else (head,)
        return cls(rows, row_height_mm, (*heads, rows.in_columns(key, placed)), placed)

    def columns(self) -> tuple[LineColumn, ...]:
        start, end = self.rows.text_span_mm()
        ink = self.rows.painter.definition.styles[self.rows.layout.style].color
        found = []
        for column in self._placed:
            rects = [rect for row in column for rect in row.rects]
            if rects:
                left, top = rects[0].x_mm, rects[0].y_mm
                room = PdfRect(left + start, top, end - start, rects[-1].bottom_mm - top)
                found.append(LineColumn(room, self.row_height_mm, ink))
        return tuple(found)


@dataclass(frozen=True)
class _StandInRow:
    """A row that prints nothing and keeps the rectangle it is given."""

    key: str
    sizing: flow.Sizing
    rects: list[PdfRect] = field(default_factory=list)

    def measure(self, width_mm: float | None) -> flow.Size:
        _ = width_mm
        return flow.Size(0, 0)

    def place(self, rect: PdfRect) -> list[PaintPlan]:
        self.rects.append(rect)
        return []


def _text(key: str, text: str, style: str | None, **settings: object) -> LayoutElement:
    """Return one line of text that the rows place themselves."""
    return _element(key, "text", text=text, style=style, max_lines=1, line_height=1, **settings)


def _element(key: str, kind: str, **settings: object) -> LayoutElement:
    return LayoutElement.model_validate({"key": key, "kind": kind, **settings})


__all__ = [
    "GROUP_SIZE",
    "LineColumn",
    "LineRows",
    "NoRoomForLine",
    "StandInLines",
    "number_label",
]
