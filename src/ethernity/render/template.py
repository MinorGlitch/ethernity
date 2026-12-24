"""Validated page artwork and content slots used by PDF templates."""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ethernity.render.geometry import Bounds, BoxFit, Point, outline_bounds, turned_bounds

Color = Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$")]
Positive = Annotated[float, Field(gt=0)]
NonNegative = Annotated[float, Field(ge=0)]
Angle = Annotated[float, Field(ge=-360, le=360)]
Rectangle = tuple[float, float, NonNegative, NonNegative]
# Far beyond any paper, and small enough for exact bounds and valid PDF numbers.
Coordinate = Annotated[float, Field(ge=-10_000, le=10_000)]

_MAXIMUM_PATH_SEGMENTS = 2000
# Coordinates in a template are rounded, so a drawing may end this far outside its box.
_BOX_TOLERANCE = 0.01
# The engine measures and numbers fallback lines by these bindings, in plain text only.
_FALLBACK_BINDING = re.compile(r"\{(payload|number)\b")


class TemplateModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)


class LayoutTextStyle(TemplateModel):
    family: str
    size_pt: float = Field(ge=6)
    style: Literal["", "B", "I", "BI"] = ""
    color: Color
    char_spacing_pt: float = Field(default=0, ge=0)


class PathShape(TemplateModel):
    """Outlines of straight lines and curves, drawn from the top left corner of a box."""

    outlines: tuple[tuple[tuple[Coordinate, ...], ...], ...] = Field(min_length=1)
    closed: bool = True
    proportional: bool = False

    @model_validator(mode="after")
    def validate_outlines(self) -> Self:
        if sum(len(outline) - 1 for outline in self.outlines) > _MAXIMUM_PATH_SEGMENTS:
            raise ValueError(f"a path has at most {_MAXIMUM_PATH_SEGMENTS} segments")
        for number, outline in enumerate(self.outlines, 1):
            _validate_outline(outline, closed=self.closed, name=f"outline {number}")
        return self

    @property
    def bounds(self) -> Bounds:
        """Return the exact bounds of all outlines, without the width of their line."""
        lefts, tops, rights, bottoms = zip(*map(outline_bounds, self.outlines), strict=True)
        return min(lefts), min(tops), max(rights), max(bottoms)

    def placed(self, fit: BoxFit) -> Self:
        """Return the same drawing carried to another box or place."""
        outlines = tuple(
            tuple(fit.points(segment) for segment in outline) for outline in self.outlines
        )
        return self.model_copy(update={"outlines": outlines})


def _validate_outline(outline: tuple[tuple[float, ...], ...], *, closed: bool, name: str) -> None:
    if len(outline) < 2:
        raise ValueError(f"{name} needs a start and at least one segment")
    if len(outline[0]) != 2:
        raise ValueError(f"{name} must start with a point of two numbers")
    if any(len(segment) not in (2, 6) for segment in outline):
        raise ValueError(f"{name} takes two numbers for a line and six for a curve")
    left, top, right, bottom = outline_bounds(outline)
    if left == right and top == bottom:
        raise ValueError(f"{name} has no length")
    straight = all(len(segment) == 2 for segment in outline)
    if closed and (left == right or top == bottom or (straight and len(outline) < 3)):
        raise ValueError(f"{name} is closed but has no area")


class TextArc(TemplateModel):
    """A part of a circle that text follows, with its center measured from the box."""

    center: Point
    radius: Positive
    at: Angle = -90
    sweep: float = Field(default=360, gt=0, le=360)
    direction: Literal["clockwise", "counterclockwise"] = "clockwise"
    side: Literal["outside", "inside"] = "outside"

    def placed(self, fit: BoxFit) -> Self:
        """Return the same arc carried to another box or place; it stays circular."""
        radius = self.radius * min(fit.scale_x, fit.scale_y)
        return self.model_copy(update={"center": fit.point(self.center), "radius": radius})


class TextRun(TemplateModel):
    """A part of a text; without a style of its own it has the style of its element."""

    text: str = Field(min_length=1)
    style: str | None = None


class LayoutElement(TemplateModel):
    """One measured component, with optional bindings to document content."""

    key: str
    kind: Literal["text", "panel", "rule", "ellipse", "image", "line", "group", "path"]
    box: Rectangle
    ref: str | None = None
    after: str | None = None
    gap_after: NonNegative = 0
    repeat: int = Field(default=1, ge=1, le=200)
    step: tuple[float, float] = (0, 0)
    text: str = ""
    style: str | None = None
    stroke: Color | None = None
    fill: Color | None = None
    line_width: float = Field(default=0.2, gt=0)
    radius: float = Field(default=0, ge=0)
    align: Literal["left", "center", "right"] = "left"
    fit: Literal["fail", "wrap", "shrink"] = "fail"
    min_size: float = Field(default=6, ge=6)
    max_lines: int | None = Field(default=None, ge=1)
    line_height: float = Field(default=1.2, gt=0)
    font_size: Annotated[float, Field(ge=6)] | None = None
    stretch_x: bool = False
    stretch_y: bool = False
    scale_height: bool = False
    metadata: (
        Literal["recovery_passphrase", "recovery_quorum", "recovery_signing_public_key"] | None
    ) = None
    value_prefix: str = ""
    visible: str | None = None
    line: tuple[float, float, float, float] | None = None
    qr_slot: int | None = Field(default=None, ge=0)
    path: PathShape | None = None
    runs: tuple[TextRun, ...] = ()
    angle: Angle = 0
    pivot: Point = (0, 0)
    arc: TextArc | None = None

    @model_validator(mode="after")
    def validate_component(self) -> Self:
        if self.kind == "text" and not self.style:
            raise ValueError("text requires a named style")
        if self.kind == "line" and self.line is None:
            raise ValueError("line requires endpoints")
        if self.kind == "group" and not self.ref:
            raise ValueError("group requires a component reference")
        return self

    @model_validator(mode="after")
    def validate_path(self) -> Self:
        if self.path is None:
            if self.kind == "path":
                raise ValueError("path requires outlines")
            return self
        if self.kind != "path":
            raise ValueError("only a path element has outlines")
        if self.stroke is None and self.fill is None:
            raise ValueError("path requires a stroke or a fill")
        if self.fill is not None and not self.path.closed:
            raise ValueError("an open path has no fill")
        _, _, width, height = self.box
        left, top, right, bottom = self.path.bounds
        if (
            min(left, top) < -_BOX_TOLERANCE
            or right > width + _BOX_TOLERANCE
            or bottom > height + _BOX_TOLERANCE
        ):
            raise ValueError(
                f"path leaves its box: it reaches from {left:g}, {top:g} to {right:g}, {bottom:g}"
            )
        if not width or not height:
            raise ValueError("path requires a box with a width and a height")
        return self

    @model_validator(mode="after")
    def validate_runs(self) -> Self:
        if not self.runs:
            return self
        if self.kind != "text":
            raise ValueError("only a text element has runs")
        if self.text:
            raise ValueError("text is given either as text or as runs")
        if self.metadata:
            raise ValueError("a recovery value is printed as text, not as runs")
        if any(_FALLBACK_BINDING.search(run.text) for run in self.runs):
            raise ValueError("a fallback line is printed as text, not as runs")
        return self

    @model_validator(mode="after")
    def validate_angle(self) -> Self:
        if not self.angle:
            if self.pivot != (0, 0):
                raise ValueError("pivot needs an angle")
            return self
        if self.kind != "text":
            raise ValueError("only a text element has an angle")
        if self.after:
            raise ValueError("turned text cannot follow another element")
        if _FALLBACK_BINDING.search(self.text):
            raise ValueError("a fallback line cannot be turned")
        if not self.box[2] or not self.box[3]:
            raise ValueError("turned text requires a box with a width and a height")
        return self

    @model_validator(mode="after")
    def validate_arc(self) -> Self:
        if self.arc is None:
            return self
        if self.kind != "text":
            raise ValueError("only a text element has an arc")
        if self.angle:
            raise ValueError("text on an arc is placed by the arc, not by an angle")
        if self.runs:
            raise ValueError("text on an arc has one style, not runs")
        if self.fit == "wrap" or self.max_lines is not None:
            raise ValueError("text on an arc is one line: it cannot wrap or have max_lines")
        if self.after:
            raise ValueError("text on an arc cannot follow another element")
        if self.metadata or _FALLBACK_BINDING.search(self.text):
            raise ValueError("a recovery value cannot be printed on an arc")
        if not self.box[2] or not self.box[3]:
            raise ValueError("text on an arc requires a box with a width and a height")
        return self

    @property
    def is_number(self) -> bool:
        """Whether this text prints only the number of a fallback line."""
        return self.text == "{number:02d}."

    @property
    def is_payload(self) -> bool:
        """Whether this text prints only the characters of a fallback line."""
        return self.text == "{payload}"

    @property
    def has_payload(self) -> bool:
        """Whether this text prints fallback characters, alone or after their number."""
        return "{payload}" in self.text

    @property
    def keeps_shape(self) -> bool:
        """Whether the height of the box is part of the drawing, not room for content."""
        return self.path is not None or self.arc is not None or self.angle != 0

    @property
    def vertical_extent(self) -> tuple[float, float]:
        """Return the top and bottom of the box as it lies on the page."""
        x, y, width, height = self.box
        if not self.angle:
            return y, y + height
        pivot = (x + self.pivot[0], y + self.pivot[1])
        _, top, _, bottom = turned_bounds((x, y, x + width, y + height), self.angle, pivot)
        return top, bottom

    def with_box(self, box: tuple[float, float, float, float]) -> Self:
        """Return a copy in another box; the endpoints of a line stay where they are."""
        if not self.keeps_shape or box[2:] == self.box[2:]:
            return self.model_copy(update={"box": box})
        if min(box[2:]) <= 0:
            raise ValueError(f"{self.key} has no room for its {self.kind}")
        update: dict[str, object] = {"box": box}
        if self.path:
            fit = BoxFit.between(self.box[2:], box[2:], proportional=self.path.proportional)
            update["path"] = self.path.placed(fit)
        elif self.arc:
            fit = BoxFit.between(self.box[2:], box[2:], proportional=True)
            update["arc"] = self.arc.placed(fit)
        else:
            fit = BoxFit.between(self.box[2:], box[2:], proportional=False)
            update["pivot"] = fit.point(self.pivot)
        return self.model_copy(update=update)

    def moved(self, dx: float, dy: float) -> Self:
        """Return a copy shifted together with the endpoints of its line."""
        x, y, width, height = self.box
        shifted = self.with_box((x + dx, y + dy, width, height))
        if not self.line:
            return shifted
        x1, y1, x2, y2 = self.line
        return shifted.model_copy(update={"line": (x1 + dx, y1 + dy, x2 + dx, y2 + dy)})


class GridArtwork(TemplateModel):
    box: Rectangle
    columns: int = Field(ge=1)
    rows: int = Field(ge=1)
    card_size: tuple[Positive, Positive]
    gap: tuple[NonNegative, NonNegative]
    horizontal: Literal["start", "center", "space_between"] = "start"
    vertical: Literal["start", "center", "space_between"] = "start"
    reserve_rows: bool = False
    background: Color | None = None
    border: Color | None = None
    rule: Color | None = None
    border_width: float = 0.45
    grid_step: Positive = 22
    padding: float = 2


class PageArtwork(TemplateModel):
    elements: tuple[LayoutElement, ...]
    qr_capacity: int = Field(default=0, ge=0)
    grid: GridArtwork | None = None
    inventory: InventoryArtwork | None = None


class DocumentArtwork(TemplateModel):
    first: PageArtwork
    continuation: PageArtwork | None = None
    trailing: tuple[PageArtwork, ...] = ()
    recovery: RecoveryArtwork | None = None
    sheet: SheetFallback | None = None

    def page(self, number: int) -> PageArtwork:
        """Return the artwork of a content page; pages are counted from one."""
        return self.first if number == 1 else self.continuation or self.first


class DocumentReference(TemplateModel):
    use: str


class Template(TemplateModel):
    """Artwork is template data; pagination and payload handling remain shared."""

    reference_size: tuple[Positive, Positive] = (210, 297)
    styles: dict[str, LayoutTextStyle]
    documents: dict[str, DocumentArtwork | DocumentReference]
    components: dict[str, tuple[LayoutElement, ...]] = Field(default_factory=dict)

    def document(self, name: str) -> DocumentArtwork:
        """Documents may share composition while keeping their own typed content and copy."""
        visited: set[str] = set()
        while True:
            if name in visited:
                raise ValueError(f"cyclic document layout: {name}")
            visited.add(name)
            if name not in self.documents:
                raise ValueError(f"unknown document layout: {name}")
            document = self.documents[name]
            if isinstance(document, DocumentArtwork):
                return document
            name = document.use

    @model_validator(mode="after")
    def validate_references(self) -> Self:
        for owner, node in _nodes(self.model_dump()):
            _validate_flow_references(node)
            for key, value in node.items():
                if (key == "style" or key.endswith("_style")) and value and "family" not in node:
                    if value not in self.styles:
                        raise ValueError(f"{owner}unknown text style: {value}")
            if node.get("kind") == "group" and node["ref"] not in self.components:
                raise ValueError(f"unknown component: {node['ref']}")
        for name in self.components:
            self._check_component_cycle(name, ())
        for name in self.documents:
            self.document(name)
        return self

    def _check_component_cycle(self, name: str, ancestors: tuple[str, ...]) -> None:
        if name in ancestors:
            raise ValueError(f"cyclic component reference: {name}")
        for element in self.components[name]:
            if element.ref:
                self._check_component_cycle(element.ref, (*ancestors, name))


def _nodes(value: object, owner: str = "") -> Iterator[tuple[str, dict]]:
    """Yield every object in template data, with the start of an error message about it."""
    if isinstance(value, dict):
        if "kind" in value:
            owner = f"element {value['key']!r}: "
        yield owner, value
        for child in value.values():
            yield from _nodes(child, owner)
    elif isinstance(value, (list, tuple)):
        for child in value:
            yield from _nodes(child, owner)


def _validate_flow_references(node: dict) -> None:
    for sequence in node.values():
        if not isinstance(sequence, (tuple, list)):
            continue
        preceding: set[str] = set()
        for element in sequence:
            if not isinstance(element, dict) or "kind" not in element:
                continue
            if element.get("after") and element["after"] not in preceding:
                raise ValueError(
                    f"flow reference must name a preceding element: {element['after']}"
                )
            preceding.add(element["key"])


class FallbackProfile(TemplateModel):
    box: Rectangle
    row_height: float = Field(gt=0)
    body_style: str
    number_style: str
    left: float = 0
    right: float = 0
    reserved: float = 0
    number_gap: float = 0
    number_width: float = 0
    number_maximum_width: Positive | None = None
    number_padding: float = 0
    inline_number: bool = False
    safety: float = 0.2
    columns: int = Field(default=1, ge=1, le=2)
    column_gap: float = 0
    fill_rows: bool = False
    title: tuple[LayoutElement, ...] = ()
    row: tuple[LayoutElement, ...]
    section: tuple[LayoutElement, ...] = ()
    empty: tuple[LayoutElement, ...] = ()


class PassphraseLayout(TemplateModel):
    page: PageArtwork
    style: str
    guidance_style: str
    width: float
    height: float
    continuation_box: Rectangle
    line_height: float = 1.15
    single_line: bool = False


class RecoveryArtwork(TemplateModel):
    first: FallbackProfile
    continuation: FallbackProfile
    passphrase: PassphraseLayout
    metadata: MetadataArtwork | None = None
    section_gap_rows: int = Field(default=0, ge=0)


class HeaderField(TemplateModel):
    name: str
    label: str
    x: float
    width: float
    y: float = 0
    label_style: str
    value_style: str
    placement: Literal["above", "beside", "prefix", "value"] = "above"
    minimum_height: float = 4
    label_line_height: float = 1.2
    label_height: float = 0
    label_width: float = 0
    label_gap: float = 0
    padding: float = 0
    top_padding: float = 0
    bottom_padding: float = 0
    line_height: float = 1.12
    uppercase: bool = False
    align: Literal["left", "right"] = "left"
    stroke: Color | None = None
    fill: Color | None = None
    line_width: float = 0.35


class MetadataArtwork(TemplateModel):
    flow: Literal["columns", "stack", "boxes"]
    box: Rectangle
    reference_bottom: float
    gap: float = 1.2
    bottom_anchor: bool = False
    repeat_on_continuation: bool = True
    quorum_in_header: bool = False
    heading_height: float = 0
    fields: tuple[HeaderField, ...] = ()
    label_style: str
    value_style: str
    guidance_style: str
    border: Color = "#bbbbbb"
    fill: Color = "#ffffff"
    label_height: float = 4.8
    box_offset: float = 5.2
    minimum_height: float = 7.8
    padding: float = 3
    measurement_padding: float = 2.2
    bottom_inset: float = 0
    label_right_inset: float = 0
    line_width: float = 0.2
    line_height: float = 1.2
    shift_start: float = 0
    shift_end: float = 0
    minimum_bottom: float = 0


class SheetDensity(TemplateModel):
    columns: int = Field(default=1, ge=1, le=2)
    row_height: float = Field(gt=0)
    font_size: float = Field(ge=6)
    title_size: float = Field(ge=6)
    title_height: Positive | None = None
    row_gap: float = Field(default=0, ge=0)

    @property
    def title_extra_height(self) -> float:
        return max(0, (self.title_height or self.row_height) - self.row_height)


class SheetFallback(TemplateModel):
    balanced_columns: bool = False
    box: Rectangle
    bottom_anchor: bool = True
    qr_area_top: NonNegative | None = None
    qr_bottom_gap: NonNegative | None = None
    padding: float = 0
    payload_inset: float = 0
    column_gap: float = 4
    top: float = 0
    bottom: float = 0
    safety: float = 0.2
    numbering: Literal["none", "inline", "separate"] = "separate"
    body_style: str
    profiles: tuple[SheetDensity, ...]
    decoration: tuple[LayoutElement, ...] = ()
    title: tuple[LayoutElement, ...]
    row: tuple[LayoutElement, ...]
    hatch: Color | None = None
    hatch_step: Positive = 2.75
    hatch_inset: float = 0.6


class InventoryArtwork(TemplateModel):
    top: float
    row_height: Positive
    capacity: int = Field(ge=1)
    row: tuple[LayoutElement, ...]
