"""Validated page artwork and content slots used by PDF templates."""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from ethernity.render.geometry import Bounds, BoxFit, Point, outline_bounds, turned_bounds

Color = Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$")]
Positive = Annotated[float, Field(gt=0)]
NonNegative = Annotated[float, Field(ge=0)]
Angle = Annotated[float, Field(ge=-360, le=360)]
Rectangle = tuple[float, float, NonNegative, NonNegative]
# Far beyond any paper, and small enough for exact bounds and valid PDF numbers.
Coordinate = Annotated[float, Field(ge=-10_000, le=10_000)]
# Top, right, bottom and left, in the order of the same settings in CSS.
Edges = tuple[NonNegative, NonNegative, NonNegative, NonNegative]
# How a child of a stack gets a side: a length, the size of its content, or the room left over.
Extent = NonNegative | Literal["content", "fill"]

_MAXIMUM_PATH_SEGMENTS = 2000
# Coordinates in a template are rounded, so a drawing may end this far outside its box.
_BOX_TOLERANCE = 0.01
# The engine measures and numbers fallback lines by these bindings, in plain text only.
_FALLBACK_BINDING = re.compile(r"\{(payload|number)\b")
# Settings that only mean something to the stack an element is a child of.
_CHILD_SETTINGS = ("width", "height", "share", "margin", "keep_with_next")
_STACK_CHILD_KINDS = ("text", "panel", "rule", "ellipse", "stack", "group", "image", "hatch")
# In layers a child may also be a drawing in its box or a line between two points.
_LAYER_KINDS = (*_STACK_CHILD_KINDS, "path", "line")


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


class StackBreaks(TemplateModel):
    """How the rows of a stack continue on later pages."""

    continuation_box: Rectangle
    header: int = Field(default=0, ge=0)
    min_rows: int = Field(default=1, ge=1)


class StackLayout(TemplateModel):
    """Children placed after each is measured: one after another, or over each other in layers.

    Lengths in a stack are printed millimetres unless ``scale`` is ``page``: then they follow
    the page like a box. A stack without the setting has that of the stack it lies in.

    A stack has either children or ``rows``: templates by role for rows that the document
    supplies, such as the lines of a fallback text. ``column_gap`` lies between their columns.
    """

    direction: Literal["down", "across", "layers"] = "down"
    scale: Literal["none", "page"] | None = None
    gap: NonNegative = 0
    padding: Edges = (0, 0, 0, 0)
    align: Literal["start", "center", "end"] = "start"
    justify: Literal["start", "center", "end"] = "start"
    anchor: Literal["top", "bottom"] = "top"
    children: tuple[LayoutElement, ...] = ()
    rows: dict[str, LayoutElement] = Field(default_factory=dict)
    column_gap: NonNegative = 0
    breaks: StackBreaks | None = None

    @model_validator(mode="after")
    def validate_children(self) -> Self:
        if bool(self.children) == bool(self.rows):
            raise ValueError("a stack has either children or rows")
        if self.rows and self.direction != "down":
            raise ValueError("rows run down the page")
        for child in (*self.children, *self.rows.values()):
            problem = _stack_child_problem(child, self.direction)
            if problem:
                raise ValueError(f"child {child.key!r}: {problem}")
        return self

    @property
    def holds_rows(self) -> bool:
        """Whether the document supplies rows to this stack or to a stack inside it."""
        return bool(self.rows) or any(
            child.stack is not None and child.stack.holds_rows for child in self.children
        )

    @model_validator(mode="after")
    def validate_breaks(self) -> Self:
        if self.breaks is None:
            return self
        if self.direction != "down":
            raise ValueError("only a stack that runs down the page breaks across pages")
        if self.anchor != "top":
            raise ValueError("a stack that breaks across pages is anchored at its top")
        if any(child.height == "fill" for child in self.children):
            raise ValueError("a row of a stack that breaks across pages cannot fill its height")
        if self.breaks.header >= len(self.children):
            raise ValueError("a stack that breaks needs a row after its header")
        return self


class LayoutElement(TemplateModel):
    """One measured component, with optional bindings to document content."""

    key: str
    kind: Literal[
        "text", "panel", "rule", "ellipse", "image", "line", "group", "path", "stack", "hatch"
    ]
    # A child of a stack has no box: the stack gives it one.
    box: Rectangle = (0, 0, 0, 0)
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
    # The distance between the slanted lines of a hatch, in printed millimetres.
    spacing: Positive = 2.75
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
    stack: StackLayout | None = None
    width: Extent | None = None
    height: Extent | None = None
    share: Positive = 1
    min_height: NonNegative = 0
    margin: Edges = (0, 0, 0, 0)
    keep_with_next: bool = False

    @model_validator(mode="after")
    def validate_stack(self) -> Self:
        if self.stack is None:
            if self.kind == "stack":
                raise ValueError("stack requires children")
            return self
        if self.kind != "stack":
            raise ValueError("only a stack element has children")
        if self.stack.breaks and not self.box[3]:
            raise ValueError("a stack that breaks across pages needs a box with a height")
        return self

    @model_validator(mode="after")
    def validate_component(self) -> Self:
        if self.kind == "text" and not self.style:
            raise ValueError("text requires a named style")
        if self.kind == "line" and self.line is None:
            raise ValueError("line requires endpoints")
        if self.kind == "group" and not self.ref:
            raise ValueError("group requires a component reference")
        if self.kind == "hatch" and not self.fill:
            raise ValueError("hatch requires a fill for its lines")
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

    def with_children_named(self, prefix: str) -> Self:
        """Return a copy in which every element a stack holds has a prefix before its key."""
        if self.stack is None:
            return self
        children = tuple(
            child.with_children_named(prefix).model_copy(update={"key": prefix + child.key})
            for child in self.stack.children
        )
        return self.model_copy(
            update={"stack": self.stack.model_copy(update={"children": children})}
        )

    def moved(self, dx: float, dy: float) -> Self:
        """Return a copy shifted together with the endpoints of its line."""
        x, y, width, height = self.box
        shifted = self.with_box((x + dx, y + dy, width, height))
        if not self.line:
            return shifted
        x1, y1, x2, y2 = self.line
        return shifted.model_copy(update={"line": (x1 + dx, y1 + dy, x2 + dx, y2 + dy)})


def _stack_child_problem(child: LayoutElement, direction: str) -> str | None:
    """Say why an element cannot be a child of a stack, or nothing when it can."""
    if direction != "layers" and child.box != (0, 0, 0, 0):
        return "only a child in layers keeps a box: others are sized by width and height"
    if child.kind not in (_LAYER_KINDS if direction == "layers" else _STACK_CHILD_KINDS):
        return f"a stack that runs {direction} holds no {child.kind}"
    if child.after or child.repeat > 1:
        return "a child of a stack takes no after or repeat"
    if child.qr_slot is not None and child.kind not in ("group", "image"):
        return "only a group or an image shows a QR code"
    if child.stack and (child.stack.breaks or child.stack.anchor != "top"):
        return "only a stack with a box of its own breaks across pages or is anchored"
    if child.kind in ("text", "stack", "group"):
        return "runs need a width in a stack" if child.runs and child.width == "content" else None
    if "content" in (child.width, child.height):
        return f"a {child.kind} has no content to measure: give it a length or let it fill"
    if direction != "layers" and (child.height if direction == "down" else child.width) is None:
        return f"a {child.kind} needs a length along its stack"
    return None


def _placed_by_box(elements: tuple[LayoutElement, ...]) -> tuple[LayoutElement, ...]:
    """Refuse an element outside a stack that has no box or is sized like a child of one."""
    defaults = LayoutElement.model_fields
    for element in elements:
        if "box" not in element.model_fields_set:
            raise ValueError(f"element {element.key!r}: an element outside a stack needs a box")
        if element.stack and element.stack.breaks:
            raise ValueError(
                f"element {element.key!r}: nothing continues this place on later pages,"
                " so a stack here cannot have breaks"
            )
        if element.stack and element.stack.holds_rows and (element.after or element.repeat > 1):
            raise ValueError(f"element {element.key!r}: a stack with rows takes no after or repeat")
        for name in _CHILD_SETTINGS:
            if getattr(element, name) != defaults[name].default:
                raise ValueError(f"element {element.key!r}: only a child of a stack has {name}")
    return elements


Elements = Annotated[tuple[LayoutElement, ...], AfterValidator(_placed_by_box)]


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
    elements: Elements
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
    components: dict[str, Elements] = Field(default_factory=dict)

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
    title: Elements = ()
    row: Elements
    section: Elements = ()
    empty: Elements = ()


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


def _refuse_retired(value: object) -> None:
    if value is not None:
        raise ValueError(
            "no longer read: recovery metadata is a list of elements under 'content',"
            " laid out by stacks"
        )


_Retired = Annotated[None, BeforeValidator(_refuse_retired)]


class MetadataArtwork(TemplateModel):
    """Recovery facts that are measured before the fallback text gets what room is left.

    The content is placed like the elements of a page. Content that grows down the page says
    where its bottom lies in the drawing with ``reference_bottom``; content that is anchored
    at its bottom and grows up the page says where its top lies with ``reference_top``. The
    measured edge moves the fallback text, and the page elements whose top lies from
    ``shift_start`` to ``shift_end``, by the difference.
    """

    content: Elements
    reference_bottom: float | None = None
    reference_top: float | None = None
    repeat_on_continuation: bool = True
    shift_start: float = 0
    shift_end: float = 0
    minimum_bottom: float = 0
    # The settings of the fixed field layouts, named so that an older design is told what changed.
    flow: _Retired = Field(default=None, exclude=True)
    fields: _Retired = Field(default=None, exclude=True)

    @model_validator(mode="after")
    def validate_reference(self) -> Self:
        if not self.content:
            raise ValueError("recovery metadata needs content")
        if (self.reference_bottom is None) == (self.reference_top is None):
            raise ValueError("recovery metadata needs reference_bottom or reference_top, not both")
        return self

    @property
    def bottom_anchor(self) -> bool:
        """Whether the content grows up the page from a fixed bottom."""
        return self.reference_top is not None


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
    """How densely a one-page sheet may print its fallback text.

    The first density whose lines fit the room of the stack with rows on the page is used.
    That stack has a ``title`` and a ``row`` template; a line is as long as the text of the
    row template that prints ``{payload}`` is wide, less ``safety``.
    """

    balanced_columns: bool = False
    safety: float = 0.2
    profiles: tuple[SheetDensity, ...] = Field(min_length=1)


class InventoryArtwork(TemplateModel):
    top: float
    row_height: Positive
    capacity: int = Field(ge=1)
    row: Elements
