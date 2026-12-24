"""Paint declared template components with current document values."""

from __future__ import annotations

import math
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


@dataclass(frozen=True)
class _PlacedElement:
    """One element on the page, with the values and QR image it may show."""

    key: str
    element: LayoutElement
    rect: PdfRect
    values: Mapping[str, str | int]
    item: document_inputs.QrPayloadItem | None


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
    ) -> list[PaintPlan]:
        plans, _ = self.place(artwork, values, prefix=prefix, items=items)
        return plans

    def place(
        self,
        artwork: PageArtwork,
        values: Mapping[str, str | int],
        *,
        prefix: str,
        items: Sequence[document_inputs.QrPayloadItem] = (),
    ) -> tuple[list[PaintPlan], dict[str, PdfRect]]:
        """Return the plans of a page and, by element key, the place each element took."""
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
                preceding[element.key], stack_plans = self._plan_stack(placed, prefix)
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
            # The page may scale differently across and down, so each side of a turned box
            # scales by its own direction. Its pivot is carried like any other point.
            angle = math.radians(element.angle)
            cosine, sine = math.cos(angle), math.sin(angle)
            along = math.hypot(cosine * scale_x, sine * scale_y)
            across = math.hypot(sine * scale_x, cosine * scale_y)
            pivot_x, pivot_y = element.pivot
            return PdfRect(
                (x + offset[0] + pivot_x) * scale_x - pivot_x * along,
                (y + offset[1] + pivot_y) * scale_y - pivot_y * across,
                width * along,
                height * across,
            )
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

    def _plan_stack(self, placed: _PlacedElement, prefix: str) -> tuple[PdfRect, list[PaintPlan]]:
        """Measure a stack, then place its children in the box that its content needs."""
        element, rect = placed.element, placed.rect
        assert element.stack is not None
        node = self._stack_node(element, placed.values, prefix)
        height = rect.height_mm
        if not node.children:
            # A stack with nothing to show is not there: it has no panel and takes no room.
            return replace(rect, height_mm=0), []
        if not element.box[3]:
            height = max(element.min_height, node.measure(rect.width_mm).height_mm)
        top = rect.y_mm - height if element.stack.anchor == "bottom" else rect.y_mm
        rect = PdfRect(rect.x_mm, top, rect.width_mm, height)
        return rect, node.place(rect)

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
            return [self.flow_node(child, values, prefix(page)) for child in head]

        def row(child: LayoutElement, page: int) -> flow.Node:
            return self.flow_node(child, values, prefix(page))

        pages = flow.break_rows(
            flow.ListRows([partial(row, child) for child in shown[len(head) :]]),
            room,
            flow.BreakRules(f"{prefix(0)}-{element.key}", layout.gap, breaks.min_rows),
            header,
        )
        return [
            self._stack_node(element, values, prefix(page), (*header(page), *rows)).place(
                frames[min(page, 1)]
            )
            for page, rows in enumerate(pages)
        ]

    @staticmethod
    def _shows(element: LayoutElement, values: Mapping[str, str | int]) -> bool:
        return not element.visible or bool(values.get(element.visible))

    def flow_node(
        self, element: LayoutElement, values: Mapping[str, str | int], prefix: str
    ) -> flow.Node:
        """Return an element as the stack sees it: something to measure, then to place."""
        if element.stack is not None:
            return self._stack_node(element, values, prefix)
        key = f"{prefix}-{element.key}"

        def plan(rect: PdfRect) -> PaintPlan:
            return self._plan_element(_PlacedElement(key, element, rect, values, None))

        return flow.Leaf(
            key, _sizing(element), partial(self._content_size, key, element, values), plan
        )

    def _stack_node(
        self,
        element: LayoutElement,
        values: Mapping[str, str | int],
        prefix: str,
        children: Sequence[flow.Node] | None = None,
    ) -> flow.Stack:
        """Return a stack of the children that are shown, or of the rows of one page."""
        layout = element.stack
        assert layout is not None
        key = f"{prefix}-{element.key}"
        if children is None:
            children = [
                self.flow_node(child, values, prefix)
                for child in layout.children
                if self._shows(child, values)
            ]

        def panel(rect: PdfRect) -> PaintPlan:
            return self._plan_panel(_PlacedElement(key, element, rect, values, None))

        return flow.Stack(
            key,
            _sizing(element),
            tuple(children),
            layout.direction == "across",
            layout.gap,
            layout.padding,
            layout.align,
            layout.justify,
            panel if element.stroke or element.fill else None,
        )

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
        element = placed.element
        assert element.line is not None
        scale_x, scale_y = self.scale
        start_x, start_y, end_x, end_y = element.line
        return components.Line(
            placed.key, color(element.fill) or PdfColor(0, 0, 0), element.line_width
        ).plan(
            self.surface,
            start_x_mm=start_x * scale_x,
            start_y_mm=start_y * scale_y,
            end_x_mm=end_x * scale_x,
            end_y_mm=end_y * scale_y,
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


def _sizing(element: LayoutElement) -> flow.Sizing:
    return flow.Sizing(
        element.width,
        element.height,
        element.share,
        element.min_height,
        element.margin,
        element.keep_with_next,
    )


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
