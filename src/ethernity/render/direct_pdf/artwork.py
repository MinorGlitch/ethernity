"""Paint declared template components with current document values."""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import partial
from typing import overload

from ethernity.render.direct_pdf import components, document_inputs, flow
from ethernity.render.direct_pdf.page import PaintPlan
from ethernity.render.direct_pdf.placed_text import ArcText, turned_text
from ethernity.render.direct_pdf.responsive_layout import ResolvedGrid
from ethernity.render.direct_pdf.surface import PdfSurface
from ethernity.render.direct_pdf.text_fit import TextFitError, TextFitPolicy, fit_text_to_width
from ethernity.render.direct_pdf.text_runs import RunsBox, StyledRun
from ethernity.render.direct_pdf.types import PdfColor, PdfRect, TextStyle
from ethernity.render.doc_types import DOC_TYPE_KIT
from ethernity.render.geometry import BoxFit
from ethernity.render.template import GridArtwork, LayoutElement, PageArtwork, Template
from ethernity.render.types import RenderTextMetadata


@overload
def color(value: str) -> PdfColor: ...


@overload
def color(value: None) -> None: ...


def color(value: str | None) -> PdfColor | None:
    if value is None:
        return None
    return PdfColor(*(int(value[index : index + 2], 16) for index in (1, 3, 5)))


def document_values(context: document_inputs.DocumentRenderContext) -> dict[str, str | int]:
    values: dict[str, str | int] = {
        "doc_id": context.doc_id,
        "is_kit": int(context.doc_type == DOC_TYPE_KIT),
        "extension": int(context.origin.kind == "extension"),
        "not_extension": int(context.origin.kind != "extension"),
        "document_id_label": context.document_id_label(),
        "short_id_label": context.document_id_label("DOC ID").upper(),
        "created_timestamp": context.created_timestamp_utc,
        "created_date": context.created_timestamp_utc[:10],
        "generator": context.footer_left,
    }
    shard = context.shard
    values["shard_index"] = shard.index if shard is not None else 0
    values["shard_total"] = shard.total if shard is not None else 0
    values["shard_threshold"] = shard.threshold if shard is not None else 0
    for name, value in context.copy.items():
        if isinstance(value, str):
            values["copy_" + name] = value
        elif isinstance(value, (tuple, list)):
            for index, item in enumerate(value):
                values[f"copy_{name}_{index}"] = str(item)
    values["instructions_label"] = context.instructions_label
    values["instructions_text"] = str(
        context.copy.get("scan_instructions") or "\n".join(context.instruction_lines)
    )
    values.setdefault("copy_document_id_label", values["document_id_label"])
    for index, value in enumerate(context.instruction_lines):
        values[f"instruction_{index}"] = value
    for name, value in tuple(values.items()):
        if isinstance(value, str):
            values[name + "_upper"] = value.upper()
    return values


def qr_values(item: document_inputs.QrPayloadItem, *, is_kit: bool) -> dict[str, str | int]:
    values: dict[str, str | int] = {"segment_number": item.label_index}
    if is_kit and item.payload_index < 2:
        values["copy_segment_prefix_upper"] = "START"
    return values


# Wider than any page: text measured against it keeps the lines it was given.
_UNBOUNDED_MM = 1e6


# A fallback line number is not printed smaller than this, however dense its lines are.
_MINIMUM_NUMBER_SIZE_PT = 6.5


@dataclass(frozen=True)
class _PlacedElement:
    """One element on the page, with the values and QR image it may show."""

    key: str
    element: LayoutElement
    rect: PdfRect
    values: Mapping[str, str | int]
    item: document_inputs.QrPayloadItem | None


@dataclass(frozen=True)
class _Filling:
    """What the elements of a stack show, and how its lengths become printed millimetres."""

    values: Mapping[str, str | int]
    prefix: str
    items: Sequence[document_inputs.QrPayloadItem] = ()
    item: document_inputs.QrPayloadItem | None = None
    factors: tuple[float, float] = (1.0, 1.0)
    rows: Sequence[flow.Node] = ()
    text_size: float | None = None
    placed: list[_PlacedElement] | None = None


@dataclass(frozen=True)
class RowsPlace:
    """The stack of a page that its document fills with rows, and the room it has for them."""

    key: str
    element: LayoutElement
    factors: tuple[float, float]
    room: flow.Size

    @property
    def column_gap_mm(self) -> float:
        assert self.element.stack is not None
        return self.element.stack.column_gap * self.factors[0]


@dataclass(frozen=True)
class TextRoom:
    """The width a row gives the text that prints a binding, and what it prints before it."""

    element: LayoutElement
    width_mm: float
    lead_mm: float
    style: TextStyle


@dataclass(frozen=True)
class _Hatch:
    """Slanted lines over the rectangle the stack gives them."""

    key: str
    sizing: flow.Sizing
    lines: Callable[[PdfRect], list[PaintPlan]]

    def measure(self, width_mm: float | None) -> flow.Size:
        _ = width_mm
        return flow.Size(0, 0)

    def place(self, rect: PdfRect) -> list[PaintPlan]:
        return self.lines(rect)


@dataclass(frozen=True)
class Artwork:
    surface: PdfSurface
    definition: Template
    page: PdfRect

    @property
    def scale(self) -> tuple[float, float]:
        width, height = self.definition.reference_size
        return self.page.width_mm / width, self.page.height_mm / height

    def paint_plans(
        self,
        artwork: PageArtwork,
        values: Mapping[str, str | int],
        *,
        prefix: str,
        items: Sequence[document_inputs.QrPayloadItem] = (),
        rows: Sequence[flow.Node] = (),
    ) -> list[PaintPlan]:
        plans, _ = self.place(artwork, values, prefix=prefix, items=items, rows=rows)
        return plans

    def place(
        self,
        artwork: PageArtwork,
        values: Mapping[str, str | int],
        *,
        prefix: str,
        items: Sequence[document_inputs.QrPayloadItem] = (),
        rows: Sequence[flow.Node] = (),
    ) -> tuple[list[PaintPlan], dict[str, PdfRect]]:
        """Return the plans of a page and, by element key, the place each element took.

        ``rows`` are the rows of the document for the stack of the page that takes rows.
        """
        plans: list[PaintPlan] = []
        grid_plans: list[PaintPlan] = []
        slot_offsets: tuple[tuple[float, float], ...] = ()
        if artwork.grid is not None:
            drawn, used = _grid_slots(artwork.grid, artwork.qr_capacity, len(items))
            slot_offsets = tuple(
                (new.x_mm - old.x_mm, new.y_mm - old.y_mm)
                for old, new in zip(drawn, used, strict=False)
            )
            grid_plans = self._grid_background(artwork.grid, used, prefix)
        preceding: dict[str, PdfRect] = {}
        for element in expanded_elements(self.definition, artwork.elements):
            if not self._shows(element, values):
                continue
            item = None
            content = values
            offset = (0.0, 0.0)
            if element.qr_slot is not None:
                if element.qr_slot >= len(items):
                    continue
                item = items[element.qr_slot]
                content = {**values, **qr_values(item, is_kit=bool(values.get("is_kit")))}
                if slot_offsets:
                    offset = slot_offsets[element.qr_slot]
                # The grid lies under the first QR card and above the page background.
                plans.extend(grid_plans)
                grid_plans = []
            rect = self._placed_rect(element, offset, preceding)
            placed = _PlacedElement(f"{prefix}-{element.key}", element, rect, content, item)
            if element.stack is not None:
                filling = _Filling(content, prefix, items, item, rows=rows)
                preceding[element.key], stack_plans = self._plan_stack(placed, filling)
                plans.extend(stack_plans)
                continue
            plan = self._plan_element(placed)
            preceding[element.key] = getattr(plan.layout, "used_rect", rect)
            plans.append(plan)
        return plans, preceding

    def _placed_rect(
        self,
        element: LayoutElement,
        offset: tuple[float, float],
        preceding: Mapping[str, PdfRect],
    ) -> PdfRect:
        """Convert template coordinates to the page and keep clear of the element above."""
        scale_x, scale_y = self.scale
        x, y, width, height = element.box
        if element.angle:
            return PdfRect(*_turned_box(element, x + offset[0], y + offset[1], self.scale))
        top_mm = (y + offset[1]) * scale_y
        if element.after in preceding:
            # An element that is not shown holds nothing back.
            top_mm = max(top_mm, preceding[element.after].bottom_mm + element.gap_after)
        return PdfRect((x + offset[0]) * scale_x, top_mm, width * scale_x, height * scale_y)

    def _grid_background(
        self, grid: GridArtwork, slots: Sequence[PdfRect], prefix: str
    ) -> list[PaintPlan]:
        if grid.background is None or not slots:
            return []
        scale_x, scale_y = self.scale
        result: list[PaintPlan] = []

        left = min(slot.x_mm for slot in slots) - grid.padding
        top = min(slot.y_mm for slot in slots) - grid.padding
        right = max(slot.right_mm for slot in slots) + grid.padding
        bottom = max(slot.bottom_mm for slot in slots) + grid.padding
        rect = PdfRect(
            left * scale_x,
            top * scale_y,
            (right - left) * scale_x,
            (bottom - top) * scale_y,
        )
        result.append(
            components.Panel(
                prefix + "-grid-background",
                color(grid.border),
                color(grid.background),
                grid.border_width,
            ).plan(self.surface, rect)
        )
        for axis, length in (("x", right - left), ("y", bottom - top)):
            position = grid.grid_step
            while position < length:
                rule_rect = (
                    PdfRect(
                        (left + position) * scale_x,
                        top * scale_y,
                        0.18 * scale_x,
                        (bottom - top) * scale_y,
                    )
                    if axis == "x"
                    else PdfRect(
                        left * scale_x,
                        (top + position) * scale_y,
                        (right - left) * scale_x,
                        0.18 * scale_y,
                    )
                )
                result.append(
                    components.Rule(
                        f"{prefix}-grid-{axis}-{position}",
                        color(grid.rule) or PdfColor(0, 0, 0),
                    ).plan(self.surface, rule_rect)
                )
                position += grid.grid_step
        return result

    def _plan_stack(
        self, placed: _PlacedElement, filling: _Filling
    ) -> tuple[PdfRect, list[PaintPlan]]:
        """Measure a stack, then place its children in the box that its content needs.

        A stack anchored at its bottom is as high as its content and ends where its box ends;
        a box with a height is then the most room it may take.
        """
        element, rect = placed.element, placed.rect
        assert element.stack is not None
        node = self._stack_node(element, filling)
        height = rect.height_mm
        if not node.children:
            # A stack with nothing to show is not there: it has no panel and takes no room.
            return replace(rect, height_mm=0), []
        if not element.box[3] or element.stack.anchor == "bottom":
            height = max(node.sizing.min_height_mm, node.measure(rect.width_mm).height_mm)
            if element.box[3] and height > rect.height_mm + 1e-9:
                raise ValueError(
                    f"{node.key}: its content is {height:.2f} mm high"
                    f" and its box {rect.height_mm:.2f} mm"
                )
        top = rect.bottom_mm - height if element.stack.anchor == "bottom" else rect.y_mm
        rect = PdfRect(rect.x_mm, top, rect.width_mm, height)
        return rect, node.place(rect)

    def rows_place(
        self,
        artwork: PageArtwork,
        values: Mapping[str, str | int],
        *,
        prefix: str,
        items: Sequence[document_inputs.QrPayloadItem] = (),
    ) -> RowsPlace:
        """Return the stack that takes the rows of a page, and the room it has when empty."""
        for element in expanded_elements(self.definition, artwork.elements):
            layout = element.stack
            if layout is None or not layout.holds_rows or not self._shows(element, values):
                continue
            rect = self._placed_rect(element, (0, 0), {})
            if not rect.height_mm:
                raise ValueError(f"{prefix}-{element.key}: a stack with rows needs a height")
            holder, factors = self._rows_holder(element, (1.0, 1.0))
            node = self._stack_node(element, _Filling(values, prefix, items))
            size = flow.Size(rect.width_mm, rect.height_mm)
            key = f"{prefix}-{holder.key}"
            room = size if holder is element else node.room(key, size)
            if room is None:
                raise ValueError(f"{key}: its rows are not shown on this page")
            assert holder.stack is not None
            top, right, bottom, left = _edges(holder.stack.padding, factors)
            room = flow.Size(room.width_mm - (left + right), room.height_mm - (top + bottom))
            return RowsPlace(key, holder, factors, room)
        raise ValueError(f"{prefix}: this page has no stack that takes rows")

    def _rows_holder(
        self, element: LayoutElement, factors: tuple[float, float]
    ) -> tuple[LayoutElement, tuple[float, float]]:
        """Return the stack that has the row templates, and the scale of its lengths."""
        layout = element.stack
        assert layout is not None
        factors = self._factors(layout.scale, factors)
        if layout.rows:
            return element, factors
        inner = next(child for child in layout.children if child.stack and child.stack.holds_rows)
        return self._rows_holder(inner, factors)

    def _factors(self, scale: str | None, inherited: tuple[float, float]) -> tuple[float, float]:
        if scale is None:
            return inherited
        return self.scale if scale == "page" else (1.0, 1.0)

    def row_node(
        self,
        place: RowsPlace,
        role: str,
        values: Mapping[str, str | int],
        prefix: str,
        *,
        text_size: float | None = None,
        height_mm: float | None = None,
        space_after_mm: float = 0,
    ) -> flow.Node:
        """Return one row of a document, made from the template of its role.

        The document may give the row its height and the space after it, in printed
        millimetres, and the size of its text.
        """
        node = self._row_node(place, role, _Filling(values, prefix, text_size=text_size))
        top, right, bottom, left = node.sizing.margin
        sizing = replace(node.sizing, margin=(top, right, bottom + space_after_mm, left))
        if height_mm is not None:
            sizing = replace(sizing, height=height_mm)
        return replace(node, sizing=sizing)

    def _row_node(
        self, place: RowsPlace, role: str, filling: _Filling
    ) -> flow.Leaf | flow.Stack | _Hatch:
        assert place.element.stack is not None
        template = place.element.stack.rows.get(role)
        if template is None:
            raise ValueError(f"{filling.prefix}: the stack {place.element.key} has no {role} row")
        return self.flow_node(template, replace(filling, factors=place.factors))

    def text_room(
        self,
        place: RowsPlace,
        role: str,
        binding: str,
        values: Mapping[str, str | int],
        size: flow.Size,
        text_size: float | None = None,
    ) -> TextRoom:
        """Return how wide the text that prints a binding is in a row of this size."""
        placed: list[_PlacedElement] = []
        key = f"{place.element.key}-{role}"
        node = self._row_node(
            place, role, _Filling(values, key, text_size=text_size, placed=placed)
        )
        row = flow.Stack(key, flow.Sizing(), (node,), "layers")
        row.place(PdfRect(0, 0, size.width_mm, size.height_mm))
        marker = re.compile(r"\{" + binding + r"\b")
        for text in placed:
            found = marker.search(text.element.text)
            if found:
                style = self._element_style(text.element)
                before = bound_text(text.key, text.element.text[: found.start()], values)
                lead = self.surface.measure_text_width(before, style)
                return TextRoom(text.element, text.rect.width_mm, lead, style)
        raise ValueError(f"{key}: no text of the row prints {{{binding}}}")

    def cells_node(
        self, place: RowsPlace, key: str, cells: Sequence[flow.Node | None], height_mm: float
    ) -> flow.Node:
        """Return one row of cells side by side, each as wide as the others; a cell may be empty."""
        even = tuple(
            flow.Stack(f"{key}-{index}", flow.Sizing(width="fill"), () if cell is None else (cell,))
            for index, cell in enumerate(cells)
        )
        return flow.Stack(key, flow.Sizing(height=height_mm), even, "across", place.column_gap_mm)

    def columns_node(
        self, place: RowsPlace, prefix: str, columns: Sequence[Sequence[flow.Node]], count: int
    ) -> flow.Node:
        """Return rows that are already cut into columns as one node for their stack."""
        stacks = tuple(
            flow.Stack(
                f"{prefix}-column-{index}",
                flow.Sizing(width="fill"),
                tuple(columns[index]) if index < len(columns) else (),
            )
            for index in range(count)
        )
        return flow.Stack(f"{prefix}-columns", flow.Sizing(), stacks, "across", place.column_gap_mm)

    def stack_pages(
        self,
        element: LayoutElement,
        values: Mapping[str, str | int],
        prefix: Callable[[int], str],
    ) -> list[list[PaintPlan]]:
        """Cut the rows of a stack that breaks into pages, and plan each page.

        Pages are counted from zero. The first has the box of the stack, later ones its
        continuation box, and each starts with the header rows.
        """
        layout = element.stack
        if layout is None or layout.breaks is None:
            raise ValueError(f"{element.key}: only a stack with breaks continues on later pages")
        breaks = layout.breaks
        frames = (
            self._placed_rect(element, (0, 0), {}),
            self._placed_rect(element.with_box(breaks.continuation_box), (0, 0), {}),
        )
        top, right, bottom, left = layout.padding
        shown = [child for child in layout.children if self._shows(child, values)]
        head = [child for child in layout.children[: breaks.header] if self._shows(child, values)]

        def room(page: int) -> flow.Size:
            frame = frames[min(page, 1)]
            return flow.Size(frame.width_mm - (left + right), frame.height_mm - (top + bottom))

        def header(page: int) -> list[flow.Node]:
            return [self.flow_node(child, _Filling(values, prefix(page))) for child in head]

        def row(child: LayoutElement, page: int) -> flow.Node:
            return self.flow_node(child, _Filling(values, prefix(page)))

        pages = flow.break_rows(
            flow.ListRows([partial(row, child) for child in shown[len(head) :]]),
            room,
            flow.BreakRules(f"{prefix(0)}-{element.key}", layout.gap, breaks.min_rows),
            header,
        )
        return [
            self._stack_node(element, _Filling(values, prefix(page)), (*header(page), *rows)).place(
                frames[min(page, 1)]
            )
            for page, rows in enumerate(pages)
        ]

    @staticmethod
    def _shows(element: LayoutElement, values: Mapping[str, str | int]) -> bool:
        return not element.visible or bool(values.get(element.visible))

    def flow_node(
        self, element: LayoutElement, filling: _Filling
    ) -> flow.Leaf | flow.Stack | _Hatch:
        """Return an element as the stack sees it: something to measure, then to place."""
        if element.kind == "group":
            return self._group_node(element, filling)
        if element.stack is not None:
            return self._stack_node(element, filling)
        key = f"{filling.prefix}-{element.key}"
        sizing = _sizing(element, filling.factors)
        if element.kind == "hatch":
            return _Hatch(key, sizing, partial(self._hatch_plans, key, element))
        if element.kind == "line":
            # A line fills its layer: its endpoints count from the corner of the stack.
            return flow.Leaf(
                key,
                flow.Sizing(),
                lambda _width: flow.Size(0, 0),
                partial(self._line_plan, key, element, filling.factors),
            )
        element = _with_text_size(element, filling.text_size, self.definition)
        item = filling.item
        if element.qr_slot is not None:
            item = filling.items[element.qr_slot]

        def plan(rect: PdfRect) -> PaintPlan:
            if element.kind == "image" and not (element.box[2] and element.box[3]):
                rect = _image_rect(rect, filling.factors, element.align)
            placed = _PlacedElement(key, element, rect, filling.values, item)
            if filling.placed is not None:
                filling.placed.append(placed)
            return self._plan_element(placed)

        return flow.Leaf(
            key, sizing, partial(self._content_size, key, element, filling.values), plan
        )

    def _shown(self, elements: Sequence[LayoutElement], filling: _Filling) -> list[LayoutElement]:
        """Return the elements that have something to show with these values and QR codes."""
        return [
            element
            for element in elements
            if self._shows(element, filling.values)
            and (element.qr_slot is None or element.qr_slot < len(filling.items))
        ]

    def _group_node(self, element: LayoutElement, filling: _Filling) -> flow.Stack:
        """Return the elements of a component as layers, each where its box puts it."""
        key = f"{filling.prefix}-{element.key}"
        inner = replace(filling, prefix=f"{key}-0")
        if element.qr_slot is not None:
            item = filling.items[element.qr_slot]
            is_kit = bool(filling.values.get("is_kit"))
            inner = replace(
                inner, item=item, values={**filling.values, **qr_values(item, is_kit=is_kit)}
            )
        component = self.definition.components[element.ref or ""]
        if any(child.after or (child.repeat > 1 and child.kind == "group") for child in component):
            raise ValueError(f"{key}: a component in a stack takes no after or repeated group")
        shown = self._shown(_repeated(self.definition, component), inner)
        children = tuple(self.flow_node(child, inner) for child in shown)
        return flow.Stack(key, _sizing(element, filling.factors), children, "layers")

    def _stack_node(
        self,
        element: LayoutElement,
        filling: _Filling,
        children: Sequence[flow.Node] | None = None,
    ) -> flow.Stack:
        """Return a stack of the children that are shown, or of the rows it is given."""
        layout = element.stack
        assert layout is not None
        key = f"{filling.prefix}-{element.key}"
        factors = self._factors(layout.scale, filling.factors)
        inner = replace(filling, factors=factors)
        if children is None:
            shown = _repeated(self.definition, layout.children)
            children = (
                filling.rows
                if layout.rows
                else [self.flow_node(child, inner) for child in self._shown(shown, inner)]
            )

        def panel(rect: PdfRect) -> PaintPlan:
            return self._plan_panel(_PlacedElement(key, element, rect, filling.values, None))

        # The least height of a stack is one of its own lengths, like its gap and padding.
        sizing = replace(
            _sizing(element, filling.factors), min_height_mm=element.min_height * factors[1]
        )
        return flow.Stack(
            key,
            sizing,
            tuple(children),
            layout.direction,
            layout.gap * factors[layout.direction != "across"],
            _edges(layout.padding, factors),
            layout.align,
            layout.justify,
            panel if element.stroke or element.fill else None,
        )

    def _hatch_plans(self, key: str, element: LayoutElement, rect: PdfRect) -> list[PaintPlan]:
        """Return lines at half a right angle, down to the right, cut off at the rectangle."""
        plans: list[PaintPlan] = []
        ink = color(element.fill) or PdfColor(0, 0, 0)
        left, right, top, height = rect.x_mm, rect.right_mm, rect.y_mm, rect.height_mm
        offset = left - height
        index = 0
        while offset <= right:
            x1 = max(left, offset)
            y1 = top + max(0, left - offset)
            x2 = min(right, offset + height)
            y2 = top + height - max(0, offset + height - right)
            if y1 <= top + height and y2 >= top and (x1 != x2 or y1 != y2):
                line = components.Line(f"{key}-{index}", ink, element.line_width)
                plans.append(
                    line.plan(self.surface, start_x_mm=x1, start_y_mm=y1, end_x_mm=x2, end_y_mm=y2)
                )
            offset += element.spacing
            index += 1
        return plans

    def _content_size(
        self,
        key: str,
        element: LayoutElement,
        values: Mapping[str, str | int],
        width_mm: float | None,
    ) -> flow.Size:
        """Measure text as it will be printed; without a width, as one line for each of its own."""
        if element.kind != "text":
            # A shape has no content: it is as large as its settings or its stack make it.
            return flow.Size(0, 0)
        if element.runs:
            if width_mm is None:
                raise ValueError(f"{key}: runs need a width in a stack")
            runs = self._runs_box(key, element, values)
            return flow.Size(width_mm, runs.height_mm(self.surface, width_mm))
        try:
            fit = fit_text_to_width(
                self.surface,
                bound_text(key, element.text, values),
                self._element_style(element),
                max_width_mm=_UNBOUNDED_MM if width_mm is None else width_mm,
                max_lines=element.max_lines,
                policy=TextFitPolicy.FAIL if width_mm is None else TextFitPolicy(element.fit),
                min_size_pt=_least_size(element),
                line_height_multiplier=element.line_height,
            )
        except TextFitError as exc:
            raise components.component_text_fit_error(key, exc) from exc
        return flow.Size(fit.width_mm, fit.height_mm)

    def _plan_element(self, placed: _PlacedElement) -> PaintPlan:
        """Measure one element with the method for its kind; groups are expanded before this."""
        planners = {
            "text": self._plan_text,
            "image": self._plan_image,
            "line": self._plan_line,
            "rule": self._plan_rule,
            "ellipse": self._plan_ellipse,
            "panel": self._plan_panel,
            "path": self._plan_path,
        }
        return planners[placed.element.kind](placed)

    def _plan_text(self, placed: _PlacedElement) -> PaintPlan:
        element, rect = placed.element, placed.rect
        if element.arc is not None:
            return self._plan_arc_text(placed)
        plan = self._plan_upright_text(placed)
        if not element.angle:
            return plan
        pivot = BoxFit(
            rect.width_mm / element.box[2], rect.height_mm / element.box[3], rect.x_mm, rect.y_mm
        ).point(element.pivot)
        return turned_text(self.surface, plan, angle_deg=element.angle, pivot=pivot)

    def _plan_arc_text(self, placed: _PlacedElement) -> PaintPlan:
        element = self._on_page(placed)
        assert element.arc is not None
        return ArcText(
            placed.key,
            bound_text(placed.key, element.text, placed.values),
            self._element_style(element),
            element.arc,
            shrink=element.fit == "shrink",
            min_size_pt=min(element.min_size, element.font_size or element.min_size),
            align=components.TextAlign(element.align),
        ).plan(self.surface, placed.rect)

    def _plan_upright_text(self, placed: _PlacedElement) -> components.TextPlan:
        element, rect = placed.element, placed.rect
        height = rect.height_mm if element.scale_height else max(element.box[3], rect.height_mm)
        rect = replace(rect, height_mm=height)
        if element.runs:
            return self._runs_box(placed.key, element, placed.values).plan(self.surface, rect)
        return components.TextBox(
            placed.key,
            bound_text(placed.key, element.text, placed.values),
            self._element_style(element),
            policy=TextFitPolicy(element.fit),
            max_lines=element.max_lines,
            min_size_pt=_least_size(element),
            align=components.TextAlign(element.align),
            line_height_multiplier=element.line_height,
            text_metadata=_text_metadata(placed.key, element, placed.values),
        ).plan(self.surface, rect)

    def _runs_box(
        self, key: str, element: LayoutElement, values: Mapping[str, str | int]
    ) -> RunsBox:
        return RunsBox(
            key,
            self.styled_runs(key, element, values),
            policy=TextFitPolicy(element.fit),
            max_lines=element.max_lines,
            min_size_pt=_least_size(element),
            align=components.TextAlign(element.align),
            line_height_multiplier=element.line_height,
        )

    def styled_runs(
        self, component_id: str, element: LayoutElement, values: Mapping[str, str | int]
    ) -> tuple[StyledRun, ...]:
        """Return the current text of each run; ``font_size`` changes the element's own style."""
        own_style = self._element_style(element)
        return tuple(
            StyledRun(
                bound_text(component_id, run.text, values),
                text_style(self.definition, run.style) if run.style else own_style,
            )
            for run in element.runs
        )

    def _element_style(self, element: LayoutElement) -> TextStyle:
        style = text_style(self.definition, element.style or "")
        return replace(style, size_pt=element.font_size) if element.font_size else style

    def _plan_image(self, placed: _PlacedElement) -> PaintPlan:
        if placed.item is None:
            raise ValueError("QR image must declare a slot")
        rect = placed.rect
        size = min(rect.width_mm, rect.height_mm)
        square = PdfRect(
            rect.x_mm + (rect.width_mm - size) / 2,
            rect.y_mm + (rect.height_mm - size) / 2,
            size,
            size,
        )
        return components.ImageBox(placed.key, placed.item.image).plan(self.surface, square)

    def _plan_line(self, placed: _PlacedElement) -> PaintPlan:
        return self._line_plan(placed.key, placed.element, self.scale, PdfRect(0, 0, 0, 0))

    def _line_plan(
        self, key: str, element: LayoutElement, factors: tuple[float, float], rect: PdfRect
    ) -> PaintPlan:
        """Return a line whose endpoints count from the corner of the rectangle."""
        assert element.line is not None
        across, down = factors
        start_x, start_y, end_x, end_y = element.line
        return components.Line(
            key, color(element.fill) or PdfColor(0, 0, 0), element.line_width
        ).plan(
            self.surface,
            start_x_mm=rect.x_mm + start_x * across,
            start_y_mm=rect.y_mm + start_y * down,
            end_x_mm=rect.x_mm + end_x * across,
            end_y_mm=rect.y_mm + end_y * down,
        )

    def _plan_rule(self, placed: _PlacedElement) -> PaintPlan:
        fill = color(placed.element.fill) or PdfColor(0, 0, 0)
        return components.Rule(placed.key, fill).plan(self.surface, placed.rect)

    def _plan_ellipse(self, placed: _PlacedElement) -> PaintPlan:
        element = placed.element
        return components.Ellipse(
            placed.key, color(element.stroke), color(element.fill), element.line_width
        ).plan(self.surface, placed.rect)

    def _plan_panel(self, placed: _PlacedElement) -> PaintPlan:
        element = placed.element
        return components.Panel(
            placed.key,
            color(element.stroke),
            color(element.fill),
            element.line_width,
            element.radius,
        ).plan(self.surface, placed.rect)

    def _plan_path(self, placed: _PlacedElement) -> PaintPlan:
        element = self._on_page(placed)
        assert element.path is not None
        return components.VectorPath(
            placed.key,
            element.path.closed,
            color(element.stroke),
            color(element.fill),
            element.line_width,
        ).plan(self.surface, element.path.outlines)

    def _on_page(self, placed: _PlacedElement) -> LayoutElement:
        """Return the element with its path or arc in page coordinates."""
        rect = placed.rect
        element = placed.element.with_box((rect.x_mm, rect.y_mm, rect.width_mm, rect.height_mm))
        corner = BoxFit(1, 1, rect.x_mm, rect.y_mm)
        return element.model_copy(
            update={
                "path": element.path and element.path.placed(corner),
                "arc": element.arc and element.arc.placed(corner),
            }
        )


def _grid_slots(
    grid: GridArtwork, capacity: int, count: int
) -> tuple[tuple[PdfRect, ...], tuple[PdfRect, ...]]:
    """Return the slots as the template draws them and as a page with ``count`` cards uses them."""
    layout = ResolvedGrid(
        PdfRect(*grid.box),
        grid.columns,
        grid.rows,
        *grid.card_size,
        *grid.gap,
        grid.horizontal,
        grid.vertical,
    )
    return layout.item_rects(capacity), layout.item_rects(count, reserve_all_rows=grid.reserve_rows)


def _sizing(element: LayoutElement, factors: tuple[float, float]) -> flow.Sizing:
    """Return what an element asks of its stack; a box counts from the corner of the stack."""
    across, down = factors
    x, y, box_width, box_height = element.box
    top, right, bottom, left = element.margin
    if element.angle:
        x_mm, y_mm, width_mm, height_mm = _turned_box(element, left + x, top + y, factors)
        margin = (y_mm, right * across, bottom * down, x_mm)
        return flow.Sizing(width_mm, height_mm, margin=margin, pinned=True)
    width = element.width if element.width is not None else box_width or None
    height = element.height if element.height is not None else box_height or None
    return flow.Sizing(
        width * across if isinstance(width, (int, float)) else width,
        height * down if isinstance(height, (int, float)) else height,
        element.share,
        element.min_height * down,
        ((top + y) * down, right * across, bottom * down, (left + x) * across),
        element.keep_with_next,
        element.box != (0, 0, 0, 0),
    )


def _turned_box(
    element: LayoutElement, x: float, y: float, factors: tuple[float, float]
) -> tuple[float, float, float, float]:
    """Return the box of turned text at a place, with lengths that follow the factors.

    The factors may differ across and down, so each side of a turned box scales by its own
    direction. Its pivot is carried like any other point.
    """
    scale_x, scale_y = factors
    _, _, width, height = element.box
    angle = math.radians(element.angle)
    cosine, sine = math.cos(angle), math.sin(angle)
    along = math.hypot(cosine * scale_x, sine * scale_y)
    across = math.hypot(sine * scale_x, cosine * scale_y)
    pivot_x, pivot_y = element.pivot
    return (
        (x + pivot_x) * scale_x - pivot_x * along,
        (y + pivot_y) * scale_y - pivot_y * across,
        width * along,
        height * across,
    )


def _edges(edges: flow.Edges, factors: tuple[float, float]) -> flow.Edges:
    across, down = factors
    top, right, bottom, left = edges
    return top * down, right * across, bottom * down, left * across


def _image_rect(rect: PdfRect, factors: tuple[float, float], align: str) -> PdfRect:
    """Return the largest square of the drawing that fits, at the top on the side it is aligned."""
    across, down = factors
    size = min(rect.width_mm / across, rect.height_mm / down)
    width, height = size * across, size * down
    spare = rect.width_mm - width
    x = rect.x_mm + {"left": 0.0, "center": spare / 2, "right": spare}[align]
    return PdfRect(x, rect.y_mm, width, height)


def _with_text_size(
    element: LayoutElement, size: float | None, definition: Template
) -> LayoutElement:
    """Return text at the size of its rows; a line number keeps its own size when it is smaller."""
    if size is None or element.kind != "text" or element.keeps_shape:
        return element
    if element.is_number:
        own = definition.styles[element.style or ""].size_pt
        size = max(_MINIMUM_NUMBER_SIZE_PT, min(own, size))
    return element.model_copy(update={"font_size": size})


def _least_size(element: LayoutElement) -> float:
    """Return the smallest size text may shrink to; a set size may be below the usual least."""
    return min(element.min_size, element.font_size or element.min_size)


def _text_metadata(
    key: str, element: LayoutElement, values: Mapping[str, str | int]
) -> RenderTextMetadata | None:
    if not element.metadata:
        return None
    is_passphrase = element.metadata == "recovery_passphrase"
    return RenderTextMetadata(
        element.metadata,
        str(values.get("print_mode")) if is_passphrase else None,
        continuation_index=int(values.get("continuation_index", 0)),
        value_prefix=bound_text(key, element.value_prefix, values),
    )


def bound_text(component_id: str, text: str, values: Mapping[str, str | int]) -> str:
    """Fill the bindings of a text with the values of the document."""
    try:
        return text.format_map(values)
    except KeyError as exc:
        raise ValueError(f"{component_id}: this document has no {{{exc.args[0]}}}") from exc
    except (ValueError, AttributeError, IndexError, TypeError) as exc:
        raise ValueError(f"{component_id}: cannot print {text!r}: {exc}") from exc


def text_style(definition: Template, name: str) -> TextStyle:
    data = definition.styles[name]
    return TextStyle(
        data.family,
        data.size_pt,
        data.style,
        color(data.color) or PdfColor(0, 0, 0),
        data.char_spacing_pt,
    )


def expanded_elements(
    definition: Template, elements: tuple[LayoutElement, ...]
) -> tuple[LayoutElement, ...]:
    """Expand reusable artwork without introducing design-specific drawing code."""
    result: list[LayoutElement] = []
    for element in elements:
        for index in range(element.repeat):
            dx, dy = index * element.step[0], index * element.step[1]
            if element.kind == "group":
                children = expanded_elements(definition, definition.components[element.ref or ""])
                dx += element.box[0]
                dy += element.box[1]
            else:
                children = (element,)
            for child in children:
                x, y, width, height = child.box
                if element.kind == "group" and element.box[2] and child.stretch_x:
                    width = element.box[2] - x
                if element.kind == "group" and element.box[3] and child.stretch_y:
                    height = element.box[3] - y
                update: dict[str, str | int] = {
                    "key": f"{element.key}-{index}-{child.key}"
                    if element.kind == "group" or element.repeat > 1
                    else child.key,
                    "repeat": 1,
                }
                if element.kind == "group" and child.after:
                    update["after"] = f"{element.key}-{index}-{child.after}"
                if element.qr_slot is not None:
                    update["qr_slot"] = element.qr_slot
                placed = child.with_box((x, y, width, height)).moved(dx, dy)
                if element.kind == "group" or element.repeat > 1:
                    placed = placed.with_children_named(f"{element.key}-{index}-")
                result.append(placed.model_copy(update=update))
    return tuple(result)


def _repeated(
    definition: Template, children: tuple[LayoutElement, ...]
) -> tuple[LayoutElement, ...]:
    """Return the children of a stack; one that repeats is there each time, a step further."""
    return tuple(
        copy
        for child in children
        for copy in (expanded_elements(definition, (child,)) if child.repeat > 1 else (child,))
    )


def place_elements(
    painter: Artwork,
    elements: tuple[LayoutElement, ...],
    values: Mapping[str, str | int],
    x: float,
    y: float,
    prefix: str,
    height: float | None = None,
    width: float | None = None,
) -> list[PaintPlan]:
    """Paint repeated elements, such as one table row, at a measured position."""

    placed = []
    for element in expanded_elements(painter.definition, elements):
        ex, ey, ew, eh = element.box
        takes_height = element.stretch_y or not element.keeps_shape
        box = (
            ex,
            ey,
            width if width is not None and element.stretch_x else ew,
            height if height is not None and takes_height else eh,
        )
        placed.append(element.with_box(box).moved(x, y))
    return painter.paint_plans(PageArtwork(elements=tuple(placed)), values, prefix=prefix)
