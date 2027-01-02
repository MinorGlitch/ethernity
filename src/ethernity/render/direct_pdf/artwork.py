"""Paint declared template components with current document values."""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import partial
from typing import overload

from ethernity.render.direct_pdf import components, document_inputs, flow
from ethernity.render.direct_pdf.page import PaintPlan
from ethernity.render.direct_pdf.placed_text import ArcText, turned_text
from ethernity.render.direct_pdf.responsive_layout import GridPolicy, ResolvedGrid, resolve_grid
from ethernity.render.direct_pdf.surface import PdfSurface
from ethernity.render.direct_pdf.text_fit import TextFitError, TextFitPolicy, fit_text_to_width
from ethernity.render.direct_pdf.text_runs import RunsBox, StyledRun
from ethernity.render.direct_pdf.types import PdfColor, PdfRect, TextStyle
from ethernity.render.doc_types import DOC_TYPE_KIT
from ethernity.render.geometry import BoxFit
from ethernity.render.template import GridLayout, LayoutElement, PageArtwork, Template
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
    values |= copy_values(context.copy, context.instructions_label, context.instruction_lines)
    values.setdefault("copy_document_id_label", values["document_id_label"])
    return in_capitals_too(values)


def copy_values(
    copy: Mapping[str, object], instructions_label: str, instruction_lines: Sequence[str]
) -> dict[str, str | int]:
    """Name the copy and the instructions of a document as a template asks for them."""
    values: dict[str, str | int] = {}
    for name, value in copy.items():
        if isinstance(value, str):
            values["copy_" + name] = value
        elif isinstance(value, (tuple, list)):
            for index, item in enumerate(value):
                values[f"copy_{name}_{index}"] = str(item)
    values["instructions_label"] = instructions_label
    values["instructions_text"] = str(copy.get("scan_instructions") or "\n".join(instruction_lines))
    for index, value in enumerate(instruction_lines):
        values[f"instruction_{index}"] = value
    return values


def in_capitals_too(values: Mapping[str, str | int]) -> dict[str, str | int]:
    """Add every text once more in capitals, under its name with ``_upper``."""
    capitals = {
        name + "_upper": value.upper() for name, value in values.items() if isinstance(value, str)
    }
    return {**values, **capitals}


def qr_values(item: document_inputs.QrPayloadItem, *, is_kit: bool) -> dict[str, str | int]:
    values: dict[str, str | int] = {"segment_number": item.label_index}
    if item.label is not None:
        values["copy_segment_prefix_upper"] = item.label.word
    elif is_kit and item.payload_index < 2:
        values["copy_segment_prefix_upper"] = "START"
    return values


# Wider than any page: text measured against it keeps the lines it was given.
_UNBOUNDED_MM = 1e6


@dataclass(frozen=True)
class _PlacedElement:
    """One element on the page, with the values and QR image it may show."""

    key: str
    element: LayoutElement
    rect: PdfRect
    values: Mapping[str, str | int]
    item: document_inputs.QrPayloadItem | None


@dataclass(frozen=True)
class PlacedPart:
    """An element of a page and the place it is printed at; a code has its number."""

    key: str
    element: LayoutElement
    rect: PdfRect
    code: int | None = None


@dataclass(frozen=True)
class _Filling:
    """What the elements of a stack show, and how its lengths become printed millimetres."""

    values: Mapping[str, str | int]
    prefix: str
    items: Sequence[document_inputs.QrPayloadItem] = ()
    item: document_inputs.QrPayloadItem | None = None
    factors: tuple[float, float] = (1.0, 1.0)
    rows: Sequence[flow.Node] = ()
    # The codes of the page that its grid shows: those no element shows by its slot.
    cards: Sequence[document_inputs.QrPayloadItem] = ()
    # When the room of the grid is asked for, it is put here and no card is made.
    rooms: list[_GridRoom] | None = None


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
class _Drawn:
    """Something without content that is drawn over the rectangle the stack gives it."""

    key: str
    sizing: flow.Sizing
    plans: Callable[[PdfRect], list[PaintPlan]]

    def measure(self, width_mm: float | None) -> flow.Size:
        _ = width_mm
        return flow.Size(0, 0)

    def place(self, rect: PdfRect) -> list[PaintPlan]:
        return self.plans(rect)


@dataclass(frozen=True)
class _Code(flow.Leaf):
    """The image of a QR code; ``square`` is where the code is printed in its rectangle."""

    square: Callable[[PdfRect], PdfRect]


@dataclass(frozen=True)
class _GridRoom:
    """The room a page gives its grid, and the scale of the lengths of the grid."""

    layout: GridLayout
    factors: tuple[float, float]
    rect: PdfRect

    def resolved(self) -> ResolvedGrid:
        """Return the grid with the most cards that the room holds.

        A page that makes the largest card smaller than the smallest prints the smallest.
        """
        across, down = self.factors
        grid = self.layout
        return resolve_grid(
            self.rect,
            GridPolicy(
                max(grid.largest[0] * across, grid.smallest[0]),
                max(grid.largest[1] * down, grid.smallest[1]),
                *grid.smallest,
                grid.gap[0] * across,
                grid.gap[1] * down,
                grid.horizontal,
                grid.vertical,
            ),
        )


@dataclass(frozen=True)
class CodesPlace:
    """Where the QR codes of a page stand: in the slots of its elements, then in its grid.

    ``slots`` has the square of the code of each slot, or nothing for a code that is placed
    only when its page is printed. ``code`` is the square of a code in its card, from the
    corner of the card.
    """

    slots: tuple[PdfRect | None, ...] = ()
    grid: ResolvedGrid | None = None
    reserve_rows: bool = False
    code: PdfRect | None = None

    @property
    def capacity(self) -> int:
        """How many codes the page shows at most."""
        return len(self.slots) + (self.grid.capacity if self.grid else 0)

    def cards(self, count: int) -> tuple[PdfRect, ...]:
        """Return the cards of the grid on a page that shows ``count`` codes."""
        if self.grid is None:
            return ()
        in_grid = max(0, count - len(self.slots))
        return self.grid.item_rects(in_grid, reserve_all_rows=self.reserve_rows)

    def codes(self, count: int) -> tuple[PdfRect, ...]:
        """Return the square of each code on a page that shows ``count`` codes.

        A code whose square is known only when its page is printed is left out.
        """
        if count > self.capacity:
            raise ValueError(f"a page for {self.capacity} QR codes cannot show {count}")
        squares = [slot for slot in self.slots[:count] if slot is not None]
        if self.code is not None:
            code = self.code
            squares.extend(
                PdfRect(card.x_mm + code.x_mm, card.y_mm + code.y_mm, code.width_mm, code.height_mm)
                for card in self.cards(count)
            )
        return tuple(squares)


@dataclass(frozen=True)
class Artwork:
    surface: PdfSurface
    definition: Template
    page: PdfRect
    # Each element that is planned is put here when a page is laid out only to be looked at.
    record: list[PlacedPart] | None = None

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
        elements = expanded_elements(self.definition, artwork.elements)
        # The grid of the page shows the codes that no element shows by its slot.
        cards = items[len(self._slots(elements)) :]
        preceding: dict[str, PdfRect] = {}
        for element in elements:
            if not self._shows(element, values):
                continue
            item = None
            content = values
            if element.qr_slot is not None:
                if element.qr_slot >= len(items):
                    continue
                item = items[element.qr_slot]
                content = {**values, **qr_values(item, is_kit=bool(values.get("is_kit")))}
            rect = self._placed_rect(element, preceding)
            placed = _PlacedElement(f"{prefix}-{element.key}", element, rect, content, item)
            if element.stack is not None:
                filling = _Filling(content, prefix, items, item, rows=rows, cards=cards)
                preceding[element.key], stack_plans = self._plan_stack(placed, filling)
                plans.extend(stack_plans)
                continue
            plan = self._plan_element(placed)
            preceding[element.key] = getattr(plan.layout, "used_rect", rect)
            plans.append(plan)
        return plans, preceding

    def placed_parts(
        self,
        artwork: PageArtwork,
        values: Mapping[str, str | int],
        *,
        prefix: str,
        codes: int = 0,
        rows: Sequence[flow.Node] | None = None,
    ) -> tuple[PlacedPart, ...]:
        """Lay out a page as it is printed and return its elements in the order of painting.

        The page shows ``codes`` codes and ``rows``. Without rows the stack that takes them
        is as high as it is when they fill it. The background of a stack is there as the
        stack; the lines and the background of a grid are left out. So is what belongs to a
        row: the painter that made the row records it.
        """
        record: list[PlacedPart] = []
        items = stand_in_codes(codes)
        if rows is None:
            rows = self._full_rows(artwork, values, prefix, items)
        replace(self, record=record).place(artwork, values, prefix=prefix, items=items, rows=rows)
        return tuple(record)

    def _full_rows(
        self,
        artwork: PageArtwork,
        values: Mapping[str, str | int],
        prefix: str,
        items: Sequence[document_inputs.QrPayloadItem],
    ) -> tuple[flow.Node, ...]:
        """Return one empty row that takes all the room a page has for rows, if it takes any."""
        if not self.takes_rows(artwork, values):
            return ()
        place = self.rows_place(artwork, values, prefix=prefix, items=items)
        sizing = flow.Sizing(height=place.room.height_mm)
        return (_Drawn(f"{place.key}-room", sizing, lambda _rect: []),)

    def takes_rows(self, artwork: PageArtwork, values: Mapping[str, str | int]) -> bool:
        """Return whether the page has a stack for the rows of its document."""
        return any(
            element.stack is not None and element.stack.holds_rows and self._shows(element, values)
            for element in expanded_elements(self.definition, artwork.elements)
        )

    def _placed_rect(self, element: LayoutElement, preceding: Mapping[str, PdfRect]) -> PdfRect:
        """Convert template coordinates to the page and keep clear of the element above."""
        scale_x, scale_y = self.scale
        x, y, width, height = element.box
        if element.angle:
            return PdfRect(*_turned_box(element, x, y, self.scale))
        top_mm = y * scale_y
        if element.after in preceding:
            # An element that is not shown holds nothing back.
            top_mm = max(top_mm, preceding[element.after].bottom_mm + element.gap_after)
        return PdfRect(x * scale_x, top_mm, width * scale_x, height * scale_y)

    def codes_place(
        self, artwork: PageArtwork, values: Mapping[str, str | int], *, prefix: str
    ) -> CodesPlace:
        """Return where the QR codes of a page stand, and so how many it holds.

        The grid of a page is in the room its stack leaves it. The page is laid out for this
        as it is printed, with a code in every slot and none in the grid.
        """
        elements = expanded_elements(self.definition, artwork.elements)
        slots = self._slots(elements)
        if slots != set(range(len(slots))):
            raise ValueError(
                f"{prefix}: its QR slots are {sorted(slots)}, not 0 to {len(slots) - 1}"
            )
        squares: dict[int, PdfRect] = {}
        rooms: list[_GridRoom] = []
        stand_ins = stand_in_codes(len(slots))
        for element in elements:
            if not self._shows(element, values):
                continue
            rect = self._placed_rect(element, {})
            if element.qr_slot is not None and element.kind == "image":
                squares[element.qr_slot] = _code_square(rect)
            if element.stack is not None and element.stack.holds_grid:
                placed = _PlacedElement(f"{prefix}-{element.key}", element, rect, values, None)
                self._plan_stack(placed, _Filling(values, prefix, stand_ins, rooms=rooms))
        if len(rooms) > 1:
            raise ValueError(f"{prefix}: a page has one grid, and this one has {len(rooms)}")
        known = tuple(squares.get(index) for index in range(len(slots)))
        if not rooms:
            return CodesPlace(known)
        resolved = rooms[0].resolved()
        size = flow.Size(resolved.item_width_mm, resolved.item_height_mm)
        code = self._code_in_card(rooms[0], _Filling(values, prefix), size)
        return CodesPlace(known, resolved, rooms[0].layout.reserve_rows, code)

    def _slots(self, elements: Iterable[LayoutElement]) -> set[int]:
        """Return the slots of the QR codes that the elements show, stacks and groups included."""
        slots: set[int] = set()
        for element in elements:
            if element.qr_slot is not None:
                slots.add(element.qr_slot)
            elif element.kind == "group":
                slots |= self._slots(self.definition.components[element.ref or ""])
            if element.stack is not None:
                slots |= self._slots(element.stack.children)
        return slots

    def _plan_cards(
        self, element: LayoutElement, filling: _Filling, rect: PdfRect
    ) -> list[PaintPlan]:
        """Return a card for each code of the grid, in the room of its stack."""
        layout = element.stack
        assert layout is not None and layout.grid is not None
        top, right, bottom, left = _edges(layout.padding, filling.factors)
        room = _GridRoom(
            layout.grid,
            filling.factors,
            PdfRect(
                rect.x_mm + left,
                rect.y_mm + top,
                rect.width_mm - (left + right),
                rect.height_mm - (top + bottom),
            ),
        )
        if filling.rooms is not None:
            filling.rooms.append(room)
            return []
        if not filling.cards:
            return []
        grid = room.resolved()
        slots = grid.item_rects(len(filling.cards), reserve_all_rows=layout.grid.reserve_rows)
        plans = self._grid_background(room, slots, filling.prefix)
        size = flow.Size(grid.item_width_mm, grid.item_height_mm)
        for index, (slot, item) in enumerate(zip(slots, filling.cards, strict=True)):
            plans.extend(self._card_node(room, filling, size, index, item).place(slot))
        return plans

    def _card_node(
        self,
        room: _GridRoom,
        filling: _Filling,
        size: flow.Size,
        index: int,
        item: document_inputs.QrPayloadItem,
    ) -> flow.Leaf | flow.Stack | _Drawn:
        """Return the card of one code; its lengths are smaller as the card is than drawn."""
        grid = room.layout
        card = grid.card.model_copy(update={"key": f"{grid.card.key}-{index}"})
        is_kit = bool(filling.values.get("is_kit"))
        values = {**filling.values, **qr_values(item, is_kit=is_kit)}
        factors = (size.width_mm / grid.largest[0], size.height_mm / grid.largest[1])
        return self.flow_node(
            card, replace(filling, values=values, item=item, factors=factors, cards=(), rooms=None)
        )

    def _code_in_card(self, room: _GridRoom, filling: _Filling, size: flow.Size) -> PdfRect | None:
        """Return the square of the code in a card of this size, from the corner of the card."""
        card = self._card_node(room, filling, size, 0, _stand_in(0))
        if not isinstance(card, flow.Stack):
            return None
        whole = PdfRect(0, 0, size.width_mm, size.height_mm)
        codes = (leaf.square(rect) for leaf, rect in card.leaves(whole) if isinstance(leaf, _Code))
        return next(codes, None)

    def _grid_background(
        self, room: _GridRoom, slots: Sequence[PdfRect], prefix: str
    ) -> list[PaintPlan]:
        """Return the panel behind the cards of a grid, ruled every ``grid_step``."""
        grid = room.layout
        if grid.background is None or not slots:
            return []
        scale_x, scale_y = room.factors
        left = min(slot.x_mm for slot in slots) - grid.padding * scale_x
        top = min(slot.y_mm for slot in slots) - grid.padding * scale_y
        right = max(slot.right_mm for slot in slots) + grid.padding * scale_x
        bottom = max(slot.bottom_mm for slot in slots) + grid.padding * scale_y
        rect = PdfRect(left, top, right - left, bottom - top)
        result: list[PaintPlan] = [
            components.Panel(
                prefix + "-grid-background",
                color(grid.border),
                color(grid.background),
                grid.border_width,
            ).plan(self.surface, rect)
        ]
        ink = color(grid.rule) or PdfColor(0, 0, 0)
        for axis, length, scale in (("x", rect.width_mm, scale_x), ("y", rect.height_mm, scale_y)):
            for position in _steps(grid.grid_step, length / scale):
                rule_rect = (
                    PdfRect(left + position * scale_x, top, 0.18 * scale_x, rect.height_mm)
                    if axis == "x"
                    else PdfRect(left, top + position * scale_y, rect.width_mm, 0.18 * scale_y)
                )
                result.append(
                    components.Rule(f"{prefix}-grid-{axis}-{position}", ink).plan(
                        self.surface, rule_rect
                    )
                )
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
        if isinstance(node, _Drawn):
            return rect, node.place(rect)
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
            rect = self._placed_rect(element, {})
            if not rect.height_mm:
                raise ValueError(f"{prefix}-{element.key}: a stack with rows needs a height")
            holder, factors = self._rows_holder(element, (1.0, 1.0))
            node = self._stack_node(element, _Filling(values, prefix, items))
            assert isinstance(node, flow.Stack)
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
        if layout.rows or layout.lines:
            return element, factors
        inner = next(child for child in layout.children if child.stack and child.stack.holds_rows)
        return self._rows_holder(inner, factors)

    def _factors(self, scale: str | None, inherited: tuple[float, float]) -> tuple[float, float]:
        if scale is None:
            return inherited
        return self.scale if scale == "page" else (1.0, 1.0)

    def row_node(
        self, place: RowsPlace, role: str, values: Mapping[str, str | int], prefix: str
    ) -> flow.Node:
        """Return one row of a document, made from the template of its role."""
        assert place.element.stack is not None
        template = place.element.stack.rows.get(role)
        if template is None:
            raise ValueError(f"{prefix}: the stack {place.element.key} has no {role} row")
        return self.flow_node(template, _Filling(values, prefix, factors=place.factors))

    def element_node(
        self,
        element: LayoutElement,
        values: Mapping[str, str | int],
        prefix: str,
        *,
        factors: tuple[float, float] = (1.0, 1.0),
    ) -> flow.Leaf | flow.Stack | _Drawn:
        """Return an element as a node for a stack that the document builds itself."""
        return self.flow_node(element, _Filling(values, prefix, factors=factors))

    @staticmethod
    def _shows(element: LayoutElement, values: Mapping[str, str | int]) -> bool:
        return not element.visible or bool(values.get(element.visible))

    def flow_node(
        self, element: LayoutElement, filling: _Filling
    ) -> flow.Leaf | flow.Stack | _Drawn:
        """Return an element as the stack sees it: something to measure, then to place."""
        if element.kind == "group":
            return self._group_node(element, filling)
        if element.stack is not None:
            return self._stack_node(element, filling)
        key = f"{filling.prefix}-{element.key}"
        sizing = _sizing(element, filling.factors)
        if element.kind == "hatch":
            return _Drawn(key, sizing, partial(self._hatch_plans, key, element))
        if element.kind == "line":
            # A line fills its layer: its endpoints count from the corner of the stack.
            return flow.Leaf(
                key,
                flow.Sizing(),
                lambda _width: flow.Size(0, 0),
                partial(self._line_plan, key, element, filling.factors),
            )
        return self._leaf_node(key, element, filling)

    def _leaf_node(self, key: str, element: LayoutElement, filling: _Filling) -> flow.Leaf:
        """Return an element that plans itself in the rectangle it is given."""
        sizing = _sizing(element, filling.factors)
        item = filling.item
        if element.qr_slot is not None:
            item = filling.items[element.qr_slot]

        def image_rect(rect: PdfRect) -> PdfRect:
            if element.box[2] and element.box[3]:
                return rect
            return _image_rect(rect, filling.factors, element.align)

        def plan(rect: PdfRect) -> PaintPlan:
            if element.kind == "image":
                rect = image_rect(rect)
            return self._plan_element(_PlacedElement(key, element, rect, filling.values, item))

        content = partial(self._content_size, key, element, filling.values)
        if element.kind == "image":
            return _Code(key, sizing, content, plan, lambda rect: _code_square(image_rect(rect)))
        return flow.Leaf(key, sizing, content, plan)

    def _shown(self, elements: Sequence[LayoutElement], filling: _Filling) -> list[LayoutElement]:
        """Return the elements that have something to show with these values and QR codes."""
        return [
            element
            for element in elements
            if self._shows(element, filling.values)
            and (element.qr_slot is None or element.qr_slot < len(filling.items))
            and self._has_children_to_show(element, filling)
        ]

    def _has_children_to_show(self, element: LayoutElement, filling: _Filling) -> bool:
        """Whether an element is anything but a stack or a component with all of it left out.

        A stack with nothing to show is not there, however deep it lies: it has no panel and
        takes no room and no gap, whatever its least height. A component is not there when
        none of its elements is. A stack of rows, of lines or of codes is given its content
        by the document and is always there.
        """
        if element.kind == "group":
            component = _repeated(self.definition, self.definition.components[element.ref or ""])
            return bool(self._shown(component, self._group_filling(element, filling)))
        layout = element.stack
        if layout is None or layout.rows or layout.lines or layout.grid is not None:
            return True
        return bool(self._shown(_repeated(self.definition, layout.children), filling))

    def _group_filling(self, element: LayoutElement, filling: _Filling) -> _Filling:
        """Return what the elements of a component are filled with: its code, if it shows one."""
        inner = replace(filling, prefix=f"{filling.prefix}-{element.key}-0")
        if element.qr_slot is None:
            return inner
        item = filling.items[element.qr_slot]
        is_kit = bool(filling.values.get("is_kit"))
        return replace(
            inner, item=item, values={**filling.values, **qr_values(item, is_kit=is_kit)}
        )

    def _group_node(self, element: LayoutElement, filling: _Filling) -> flow.Stack:
        """Return the elements of a component as layers, each where its box puts it."""
        key = f"{filling.prefix}-{element.key}"
        inner = self._group_filling(element, filling)
        component = self.definition.components[element.ref or ""]
        shown = self._shown(_repeated(self.definition, component), inner)
        children = tuple(self.flow_node(child, inner) for child in shown)
        return flow.Stack(key, _sizing(element, filling.factors), children, "layers")

    def _stack_node(self, element: LayoutElement, filling: _Filling) -> flow.Stack | _Drawn:
        """Return a stack of the children that are shown, or of the rows it is given.

        A stack with a grid is the cards of the codes of its page, in the room it is given.
        """
        layout = element.stack
        assert layout is not None
        key = f"{filling.prefix}-{element.key}"
        factors = self._factors(layout.scale, filling.factors)
        inner = replace(filling, factors=factors)
        if layout.grid is not None:
            sizing = _sizing(element, filling.factors)
            return _Drawn(key, sizing, partial(self._plan_cards, element, inner))
        shown = self._shown(_repeated(self.definition, layout.children), inner)
        children = (
            filling.rows
            if layout.rows or layout.lines
            else [self.flow_node(child, inner) for child in shown]
        )

        def panel(rect: PdfRect) -> PaintPlan:
            return self._plan_element(_PlacedElement(key, element, rect, filling.values, None))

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
            # A stack is planned as the panel behind its children.
            "stack": self._plan_panel,
        }
        plan = planners[placed.element.kind](placed)
        if self.record is not None:
            is_code = placed.element.kind == "image" and placed.item is not None
            code = placed.item.payload_index if placed.item is not None and is_code else None
            self.record.append(PlacedPart(placed.key, placed.element, plan.layout.rect, code))
        return plan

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
        square = _code_square(placed.rect)
        image = components.ImageBox(placed.key, placed.item.image, placed.item.payload_index)
        return image.plan(self.surface, square)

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


def _code_square(rect: PdfRect) -> PdfRect:
    """Return the largest square in the middle of the rectangle: a QR code is never stretched."""
    size = min(rect.width_mm, rect.height_mm)
    return PdfRect(
        rect.x_mm + (rect.width_mm - size) / 2,
        rect.y_mm + (rect.height_mm - size) / 2,
        size,
        size,
    )


def _stand_in(index: int) -> document_inputs.QrPayloadItem:
    """Return a code that takes the place of a real one while a page is only measured."""
    return document_inputs.QrPayloadItem(index, "", b"-")


def stand_in_codes(count: int) -> tuple[document_inputs.QrPayloadItem, ...]:
    """Return codes that take the places of the real ones while a page is only measured."""
    return tuple(_stand_in(index) for index in range(count))


def _steps(step: float, length: float) -> Iterator[float]:
    """Yield each multiple of a step that lies inside a length."""
    position = step
    while position < length:
        yield position
        position += step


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
        pinned=element.box != (0, 0, 0, 0),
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
        continuation_index=int(values.get("continuation_index") or 0),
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
                placed = child.moved(dx, dy)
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
