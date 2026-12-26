"""Validated page artwork and content slots used by PDF templates."""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from ethernity.render.geometry import Bounds, BoxFit, Point, outline_bounds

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
# The words and the number of a fallback line: only the lines of a stack print them.
_FALLBACK_BINDING = re.compile(r"\{(payload|number)\b")
# The page of a row is known when the rows are cut into pages, after they are made.
_PAGE_BINDING = re.compile(r"\{page_(number|count)\b")
_NO_PAGE_IN_ROWS = (
    "the rows of fallback lines are made before their pages are counted: they cannot print"
    " {page_number} or {page_count}"
)
# Settings that only mean something to the stack an element is a child of.
_CHILD_SETTINGS = ("width", "height", "share", "margin")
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


class GridLayout(TemplateModel):
    """Cards for the QR codes of a page: as many as the room of their stack holds.

    ``card`` is the element made for each code. ``largest`` is the size the card is drawn for:
    it is one of the lengths of its stack, as ``gap``, ``padding`` and ``grid_step`` are.
    ``smallest`` is the least size a card is printed at, in printed millimetres whatever the
    scale of the stack. A card between the two has its drawing made smaller with it.
    """

    card: LayoutElement
    largest: tuple[Positive, Positive]
    smallest: tuple[Positive, Positive]
    gap: tuple[NonNegative, NonNegative] = (0, 0)
    horizontal: Literal["start", "center", "space_between"] = "start"
    vertical: Literal["start", "center", "space_between"] = "start"
    reserve_rows: bool = False
    background: Color | None = None
    border: Color | None = None
    rule: Color | None = None
    border_width: Positive = 0.45
    grid_step: Positive = 22
    padding: NonNegative = 2

    @model_validator(mode="after")
    def validate_card(self) -> Self:
        card = self.card
        if card.kind not in ("group", "stack"):
            raise ValueError("the card of a grid is a group or a stack")
        problem = _stack_child_problem(card, "layers")
        if problem:
            raise ValueError(f"card {card.key!r}: {problem}")
        if card.qr_slot is not None:
            raise ValueError("the card of a grid shows the code the grid gives it: no qr_slot")
        if card.box != (0, 0, 0, 0) or card.width is not None or card.height is not None:
            raise ValueError("the card of a grid is as large as the grid makes it")
        if any(least > most for least, most in zip(self.smallest, self.largest, strict=True)):
            raise ValueError("the smallest card of a grid is larger than its largest")
        return self


class LineSize(TemplateModel):
    """One size at which fallback lines are printed.

    ``font_size`` and ``title_size`` are in points; without them the lines have the size of
    their styles. ``padding`` replaces the padding of the rows at this size.
    """

    font_size: Annotated[float, Field(ge=6)] | None = None
    title_size: Annotated[float, Field(ge=6)] | None = None
    columns: int = Field(default=1, ge=1, le=2)
    padding: Edges | None = None
    row_gap: NonNegative = 0


class LinesHead(TemplateModel):
    """A row over the lines of a page that names their columns."""

    style: str
    number: str = ""
    words: str = ""
    after: str = ""
    padding: Edges = (0, 0, 0, 0)


class FallbackLines(TemplateModel):
    """The rows of a stack that print fallback text: one row for each line.

    A row has the number of its line in a column of its own, as wide as the longest number
    of the page, then ``gap``, then the words, which take the rest of the row. A line has as
    many groups as fit the words at their printed size, less ``safety``. The row is as high
    as its text and ``padding``, and the text stands in the middle of that height. A design
    sets the look: the styles, whether lines are numbered (``number_style``), the padding,
    a ``rule`` under each row, a panel behind the words, an element ``after`` the words and
    a card behind each ``section``. It does not place anything in the row.

    ``sizes`` are tried in order. A document of one page prints its text at the first size
    at which all of it fits; a document of many pages at the first size at which a line
    holds a group. The lengths across follow the scale of the stack. A row is as high on
    every paper, unless ``scale_height`` is set: then it is lower on paper that is lower
    than the drawing, by as much as the paper. The text keeps its size, and a row is
    never made higher.
    """

    style: str
    number_style: str | None = None
    title_style: str
    title_align: Literal["left", "words", "center"] = "left"
    title_fill: Color | None = None
    title_stroke: Color | None = None
    line_width: Positive = 0.2
    padding: Edges = (0, 0, 0, 0)
    scale_height: bool = False
    gap: NonNegative = 2
    sizes: tuple[LineSize, ...] = Field(default=(LineSize(),), min_length=1)
    safety: NonNegative = 0.2
    rule: Color | None = None
    rule_width: Positive = 0.2
    words_fill: Color | None = None
    words_stroke: Color | None = None
    words_padding: Edges = (0, 0, 0, 0)
    after: LayoutElement | None = None
    head: LinesHead | None = None
    section: LayoutElement | None = None
    section_gap_rows: int = Field(default=0, ge=0)
    fill_rows: bool = False
    empty_rows: bool = False
    balanced_columns: bool = False

    @model_validator(mode="after")
    def validate_cells(self) -> Self:
        if self.after is not None:
            problem = _stack_child_problem(self.after, "across")
            if not problem and not isinstance(self.after.width, (int, float)):
                problem = "the element after the words has a width"
            if problem:
                raise ValueError(f"after {self.after.key!r}: {problem}")
        if self.section is not None:
            problem = _stack_child_problem(self.section, "layers")
            if problem:
                raise ValueError(f"section {self.section.key!r}: {problem}")
        if self.head is not None and self.head.after and self.after is None:
            raise ValueError("a head names what stands after the words: the rows have nothing")
        if self.head is not None and self.head.number and self.number_style is None:
            raise ValueError("a head names the numbers: the lines are not numbered")
        head = self.head
        if head is not None and _PAGE_BINDING.search(head.number + head.words + head.after):
            raise ValueError(f"head: {_NO_PAGE_IN_ROWS}")
        return self


class StackLayout(TemplateModel):
    """Children placed after each is measured: one after another, or over each other in layers.

    Lengths in a stack are printed millimetres unless ``scale`` is ``page``: then they follow
    the page like a box. A stack without the setting has that of the stack it lies in.

    A stack has either children or ``rows``: templates by role for rows that the document
    supplies, such as the entries of an inventory. Or it has ``lines``: the rows of a fallback
    text; ``column_gap`` lies between their columns. Or it has a ``grid``: cards for the QR
    codes of the page, as many as its room holds.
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
    grid: GridLayout | None = None
    lines: FallbackLines | None = None

    @model_validator(mode="after")
    def validate_children(self) -> Self:
        held = (bool(self.children), bool(self.rows), self.grid is not None, self.lines is not None)
        if sum(held) != 1:
            raise ValueError("a stack has either children, rows, lines or a grid")
        if (self.rows or self.lines) and self.direction != "down":
            raise ValueError("rows run down the page")
        if (self.rows or self.lines) and self.gap:
            # Pages are cut by the heights of the rows; a gap between them would not be counted.
            raise ValueError("a stack with rows or lines has no gap: a row has its own room")
        if self.grid is not None:
            self._validate_grid_settings()
        for child in (*self.children, *self.rows.values()):
            problem = _stack_child_problem(child, self.direction)
            if problem:
                raise ValueError(f"child {child.key!r}: {problem}")
        return self

    def _validate_grid_settings(self) -> None:
        """Refuse settings that place children: a grid places its cards by its own."""
        defaults = type(self).model_fields
        for name in ("direction", "gap", "align", "justify", "column_gap"):
            if getattr(self, name) != defaults[name].default:
                raise ValueError(f"a stack with a grid has no {name}: the grid places its cards")

    @property
    def holds_rows(self) -> bool:
        """Whether the document supplies rows to this stack or to a stack inside it."""
        return bool(self.rows or self.lines) or any(
            child.stack is not None and child.stack.holds_rows for child in self.children
        )

    @property
    def holds_grid(self) -> bool:
        """Whether this stack, or a stack inside it, has the grid of the page."""
        return self.grid is not None or any(
            child.stack is not None and child.stack.holds_grid for child in self.children
        )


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

    @model_validator(mode="after")
    def validate_stack(self) -> Self:
        if self.stack is None:
            if self.kind == "stack":
                raise ValueError("stack requires children")
            return self
        if self.kind != "stack":
            raise ValueError("only a stack element has children")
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
        return self

    @model_validator(mode="after")
    def validate_no_fallback_line(self) -> Self:
        texts = (self.text, *(run.text for run in self.runs))
        if any(_FALLBACK_BINDING.search(text) for text in texts):
            raise ValueError(
                "a fallback line is printed by the lines of a stack, not by a text of the design"
            )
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
        if self.metadata:
            raise ValueError("a recovery value cannot be printed on an arc")
        if not self.box[2] or not self.box[3]:
            raise ValueError("text on an arc requires a box with a width and a height")
        return self

    @property
    def keeps_shape(self) -> bool:
        """Whether the height of the box is part of the drawing, not room for content."""
        return self.path is not None or self.arc is not None or self.angle != 0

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
    if child.after:
        return "a child of a stack follows the one before it: it takes no after"
    if child.repeat > 1 and (child.box == (0, 0, 0, 0) or child.kind == "group"):
        return "only a child with a box repeats"
    if child.qr_slot is not None and child.kind not in ("group", "image"):
        return "only a group or an image shows a QR code"
    if child.stack:
        return _stack_in_stack_problem(child, direction)
    if child.kind in ("text", "group"):
        return "runs need a width in a stack" if child.runs and child.width == "content" else None
    if "content" in (child.width, child.height):
        return f"a {child.kind} has no content to measure: give it a length or let it fill"
    if direction != "layers" and (child.height if direction == "down" else child.width) is None:
        return f"a {child.kind} needs a length along its stack"
    return None


def _stack_in_stack_problem(child: LayoutElement, direction: str) -> str | None:
    """Say why a stack cannot be a child of a stack that runs in a direction."""
    assert child.stack is not None
    if child.stack.anchor != "top":
        return "only a stack with a box of its own is anchored"
    if child.stack.grid and not _has_room_along(child, direction):
        return "a grid has no content to measure: give it a length or let it fill"
    return None


def _has_room_along(child: LayoutElement, direction: str) -> bool:
    """Whether a child without content is given a length along its stack, or fills it."""
    along = {"down": child.height, "across": child.width}.get(direction, "fill")
    return along is not None and along != "content"


def _has_no_place(element: LayoutElement) -> bool:
    """Whether a box of zeros says nothing of the element: a group or a line has other places."""
    return element.kind not in ("group", "line") and element.box == (0, 0, 0, 0)


def _placed_by_box(elements: tuple[LayoutElement, ...]) -> tuple[LayoutElement, ...]:
    """Refuse an element outside a stack that has no box or is sized like a child of one."""
    defaults = LayoutElement.model_fields
    for element in elements:
        if "box" not in element.model_fields_set or _has_no_place(element):
            raise ValueError(f"element {element.key!r}: an element outside a stack needs a box")
        if element.stack and element.stack.holds_rows and (element.after or element.repeat > 1):
            raise ValueError(f"element {element.key!r}: a stack with rows takes no after or repeat")
        if element.stack and element.stack.holds_grid:
            if element.after or element.repeat > 1 or not element.box[3]:
                raise ValueError(
                    f"element {element.key!r}: a stack with a grid has a box with a height,"
                    " and takes no after or repeat"
                )
        for name in _CHILD_SETTINGS:
            if getattr(element, name) != defaults[name].default:
                raise ValueError(f"element {element.key!r}: only a child of a stack has {name}")
    return elements


Elements = Annotated[tuple[LayoutElement, ...], AfterValidator(_placed_by_box)]


class PageArtwork(TemplateModel):
    elements: Elements


class DocumentArtwork(TemplateModel):
    first: PageArtwork
    continuation: PageArtwork | None = None
    trailing: tuple[PageArtwork, ...] = ()
    recovery: RecoveryArtwork | None = None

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

    @model_validator(mode="after")
    def validate_component_uses(self) -> Self:
        """Check each component where it is used: on a page by its boxes, in a stack as layers."""
        for document in self.documents.values():
            if isinstance(document, DocumentArtwork):
                phrase = document.recovery.passphrase.page if document.recovery else None
                for page in (document.first, document.continuation, *document.trailing, phrase):
                    self._check_uses(page.elements if page else (), in_stack=False)
        return self

    def _check_uses(
        self, elements: Iterable[LayoutElement], *, in_stack: bool, in_lines: bool = False
    ) -> None:
        """Check the elements of a page or a stack; ``in_lines`` are those of fallback rows."""
        for element in elements:
            texts = (element.text, *(run.text for run in element.runs))
            if in_lines and any(_PAGE_BINDING.search(text) for text in texts):
                raise ValueError(f"element {element.key!r}: {_NO_PAGE_IN_ROWS}")
            if element.kind == "group":
                component = self.components[element.ref or ""]
                _check_component(element.ref or "", component, in_stack=in_stack)
                self._check_uses(component, in_stack=in_stack, in_lines=in_lines)
            if element.stack is not None:
                held = (*element.stack.children, *element.stack.rows.values())
                if element.stack.grid is not None:
                    held = (*held, element.stack.grid.card)
                self._check_uses(held, in_stack=True, in_lines=in_lines)
                lines = element.stack.lines
                if lines is not None:
                    parts = tuple(part for part in (lines.after, lines.section) if part)
                    self._check_uses(parts, in_stack=True, in_lines=True)

    def _check_component_cycle(self, name: str, ancestors: tuple[str, ...]) -> None:
        if name in ancestors:
            raise ValueError(f"cyclic component reference: {name}")
        for element in self.components[name]:
            if element.ref:
                self._check_component_cycle(element.ref, (*ancestors, name))


def _check_component(name: str, component: tuple[LayoutElement, ...], *, in_stack: bool) -> None:
    """Refuse a component whose elements cannot lie where it is used."""
    try:
        if not in_stack:
            _placed_by_box(component)
            return
        for child in component:
            problem = _stack_child_problem(child, "layers")
            if problem:
                raise ValueError(f"child {child.key!r}: {problem}")
    except ValueError as exc:
        raise ValueError(f"component {name!r}: {exc}") from exc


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


class PassphraseLayout(TemplateModel):
    """A passphrase too long for the first page continues on pages of its own.

    ``width`` and ``height`` are the room its lines have on the first page. A later page prints
    what its text with ``{continuation_text}`` has room for.
    """

    page: PageArtwork
    style: str
    guidance_style: str
    width: Positive
    height: Positive
    line_height: Positive = 1.15
    single_line: bool = False


class RecoveryArtwork(TemplateModel):
    """How a recovery document prints a passphrase that is too long for its first page."""

    passphrase: PassphraseLayout
