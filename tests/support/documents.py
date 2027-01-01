"""Documents for the tests of the printed pages: their inputs, their layout and the finished PDF.

``document`` gives the inputs of any document, a small one, and ``sample_document`` those of the
larger samples of the baseline script. ``changed_design`` changes a built-in design for one test,
and ``write_design`` makes a small design outside the package, for template settings that no
built-in design uses. ``plain`` and ``lay_out`` make a recovery document that is only fallback
lines, and ``long_recovery`` makes that of a built-in design with a main frame of any size.

pytest loads this module as a plugin, for its fixtures. They reuse what never changes, and every
PDF is still checked. A test asks for a fixture by its name and does not import it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from functools import cache, cached_property, lru_cache
from pathlib import Path
from shutil import copyfile
from tempfile import mkdtemp

import pypdfium2 as pdfium
import pytest
from PIL import ImageDraw, ImageOps
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, NameObject
from scripts.render_visual_baselines import VisualBaselineCase, build_sample_inputs

from ethernity.encoding.framing import DOC_ID_LEN, VERSION, Frame, FrameType
from ethernity.page_sizes import PaperSize, resolve_paper_size
from ethernity.render.backend_dispatch import (
    plan_document_summary,
    plan_page_elements,
    render_frames_to_pdf,
)
from ethernity.render.design_style import load_design_style, load_page_template
from ethernity.render.direct_pdf import document_inputs, engine
from ethernity.render.direct_pdf.artwork import document_values
from ethernity.render.direct_pdf.components import TextBoxPlan
from ethernity.render.direct_pdf.document import DirectPdfDocumentPlan, build_document_surface
from ethernity.render.direct_pdf.metadata import recovery_fields
from ethernity.render.direct_pdf.page import PaintPlan
from ethernity.render.direct_pdf.surface import PdfSurface
from ethernity.render.doc_types import DOC_TYPE_RECOVERY
from ethernity.render.recovery_meta import build_recovery_meta
from ethernity.render.template import Template
from ethernity.render.types import (
    DocumentOrigin,
    FallbackSection,
    RenderInputs,
    RenderResult,
    ShardPosition,
)
from ethernity.render.validation import validate_rendered_pdf_document
from tests.support.samples import (
    A4,
    CODE_KINDS,
    PAPERS,
    SHARD_KINDS,
    TYPED_KINDS,
    every_document,
    paper_id,
)


def shard_layouts(papers=PAPERS):
    """Use a shared sheet template once for geometry. Check the words of both kinds separately."""
    for case in every_document(kinds=SHARD_KINDS, papers=papers):
        design, kind, size = case.values
        template = load_page_template(design, size)
        if kind == "shard" or template.document(kind) is not template.document("shard"):
            yield case


def document(
    tmp_path: Path,
    design: str,
    kind: str,
    *,
    paper: PaperSize = A4,
    payload_size: int = 400,
    phrase: str | None = "alpha bravo charlie",
) -> RenderInputs:
    shard = kind in SHARD_KINDS
    frame = Frame(
        VERSION,
        FrameType.KEY_DOCUMENT if shard else FrameType.MAIN_DOCUMENT,
        b"\x88" * 8,
        0,
        1,
        b"s" * payload_size,
    )
    return RenderInputs(
        frames=() if kind == "kit_index" else (frame,),
        output_path=tmp_path / "document.pdf",
        design_name=design,
        doc_type=kind,
        page_size=paper,
        origin=DocumentOrigin(kind="root_backup"),
        context={
            "created_timestamp_utc": "2026-07-06 12:00 UTC",
            "doc_id": "88" * 8,
        },
        shard=ShardPosition(index=1, total=3, threshold=2) if shard else None,
        render_qr=kind in CODE_KINDS,
        render_fallback=kind in TYPED_KINDS,
        recovery_meta=build_recovery_meta(
            passphrase=phrase, quorum_threshold=2, quorum_shares=3, signing_pub=b"\x31" * 32
        )
        if kind == "recovery"
        else None,
        fallback_sections=(FallbackSection("SHARD PAYLOAD" if shard else "MAIN FRAME", frame),)
        if kind in TYPED_KINDS
        else (),
    )


def sample_document(
    output: Path, design: str, kind: str, paper: str | PaperSize = A4
) -> RenderInputs:
    """Return the inputs of the sample that the baseline script prints, for a PDF at ``output``."""
    return build_sample_inputs(VisualBaselineCase(design, kind, paper_id(paper)), output)


def with_codes(inputs: RenderInputs, count: int) -> RenderInputs:
    """Return the inputs of a backup or a kit with this many frames, and so this many QR codes.

    The codes repeat the ones of the inputs, whatever the count is: a drawn code can be reused.
    """
    frames, payloads = inputs.frames, inputs.encoded_payloads()
    made = tuple(replace(frames[i % len(frames)], index=i, total=count) for i in range(count))
    repeated = tuple(payloads[i % len(payloads)] for i in range(count))
    return replace(inputs, frames=made, qr_payloads=repeated)


def rewrite_page_paint(
    inputs: RenderInputs, *, prefix: bytes = b"", cover: bool = False, number: int | None = None
) -> None:
    """Alter the paint on a private copy without changing the layout or embedded resources."""
    reader = PdfReader(inputs.output_path)
    writer = PdfWriter()
    for index, page in enumerate(reader.pages, 1):
        if number is not None and number != index:
            writer.add_page(page)
            continue
        content = prefix + page.get_contents().get_data()
        if cover:
            content += (
                f"\nq 1 g 0 0 {float(page.mediabox.width)} {float(page.mediabox.height)} re f Q\n"
            ).encode("ascii")
        stream = DecodedStreamObject()
        stream.set_data(content)
        page[NameObject("/Contents")] = stream
        writer.add_page(page)
    writer.write(inputs.output_path)


@dataclass(frozen=True)
class PrintedSample:
    """An unchanged sample document that tests share: they read it and never write to it."""

    inputs: RenderInputs
    result: RenderResult
    layout_path: Path

    @property
    def path(self) -> Path:
        return Path(self.inputs.output_path)

    def copy_to(self, path: Path) -> RenderResult:
        """A writable copy with the summary pointing to the new PDF."""
        copyfile(self.path, path)
        summary = self.result.document_summary
        assert summary is not None
        return replace(self.result, document_summary=replace(summary, output_path=str(path)))

    @cached_property
    def texts(self) -> tuple[str, ...]:
        """Read the fixed sample once. Tests that edit a PDF read their own copy."""
        return tuple(page.extract_text() or "" for page in PdfReader(self.path).pages)

    def layout(self) -> dict:
        """Read the layout report that was written with the document."""
        return json.loads(self.layout_path.read_text(encoding="utf-8"))


PrintedSamples = Callable[[str, str, PaperSize | str], PrintedSample]
SampleCopies = Callable[[str, str], tuple[RenderInputs, RenderResult]]


@pytest.fixture(scope="session")
def _qr_images():
    # The complete payload and frozen QrConfig form the cache key. Opt-in layout
    # tests still paint and decode each PDF; codec tests use the uncached function.
    cached = lru_cache(maxsize=256)(document_inputs.qr_image)
    yield cached
    cached.cache_clear()


@pytest.fixture
def reuse_qr_images(monkeypatch, _qr_images):
    monkeypatch.setattr(document_inputs, "qr_image", _qr_images)


@pytest.fixture(scope="session")
def printed_sample(tmp_path_factory, _qr_images) -> PrintedSamples:
    """Print the sample of a design, a kind and a paper once for all tests of a process."""
    root = tmp_path_factory.mktemp("printed-samples")

    @cache
    def render(design: str, kind: str, paper: PaperSize) -> PrintedSample:
        name = f"{design}-{kind}-{paper.name}"
        inputs = sample_document(root / f"{name}.pdf", design, kind, paper)
        layout_path = root / f"{name}.json"
        # A shared print is independent of the calling test's QR patches.
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(document_inputs, "qr_image", _qr_images)
            result = render_frames_to_pdf(replace(inputs, layout_debug_json_path=layout_path))
        # A test that prints over a shared document fails, and not the tests that read it later.
        Path(inputs.output_path).chmod(0o444)
        return PrintedSample(inputs, result, layout_path)

    def sample(design: str, kind: str, paper: str | PaperSize, /) -> PrintedSample:
        size = resolve_paper_size(paper) if isinstance(paper, str) else paper
        return render(design, kind, size)

    return sample


@pytest.fixture
def rendered_sample(tmp_path: Path, printed_sample: PrintedSamples) -> SampleCopies:
    """Give every caller a private PDF, including tests that deliberately damage it."""
    count = 0

    def copy(design: str, kind: str, /) -> tuple[RenderInputs, RenderResult]:
        nonlocal count
        shared = printed_sample(design, kind, A4)
        path = tmp_path / f"{design}-{kind}-{count}.pdf"
        count += 1
        return replace(shared.inputs, output_path=path), shared.copy_to(path)

    return copy


def changed_design(
    monkeypatch: pytest.MonkeyPatch,
    design: str,
    kind: str,
    change: Callable[[dict], None],
    *,
    paper: PaperSize = A4,
) -> None:
    """Print every document of a test with this design, changed as an external template may be.

    ``change`` gets the layout of this kind of document as data. That is the layout of another kind
    where the design uses it for both, and both are then changed.
    """
    data = load_page_template(design, paper).model_dump()
    documents = data["documents"]
    documents[kind] = layout = documents[documents[kind].get("use", kind)]
    change(layout)
    template = Template.model_validate_json(json.dumps(data))
    monkeypatch.setattr(engine, "load_page_template", lambda *_: template)


INK = "#14285a"
STYLES = {
    "body": {"family": "Helvetica", "size_pt": 10, "color": INK},
    "strong": {"family": "Helvetica", "size_pt": 10, "style": "B", "color": "#961414"},
    "numeral": {"family": "Times", "size_pt": 34, "style": "B", "color": "#961414"},
    "label": {"family": "Public Sans", "size_pt": 8, "color": INK, "char_spacing_pt": 0.6},
}
QR = {"key": "code", "kind": "image", "box": [60, 200, 80, 80], "qr_slot": 0}


def write_design(root: Path, elements: list[dict], components: dict | None = None) -> Path:
    """Write a design for backup pages; loaded designs are cached, so each has its own directory."""

    directory = Path(mkdtemp(dir=root))
    support = {"minimum_width_mm": 148.0, "minimum_height_mm": 210.0}
    definition = {
        "schema_version": 2,
        "name": "external",
        "style": "style.json",
        "documents": ["main"],
        "page_support": {"main": support},
    }
    template = {
        "styles": STYLES,
        "components": components or {},
        "documents": {"main": {"first": {"elements": elements}}},
    }
    (directory / "design.json").write_text(json.dumps(definition))
    (directory / "style.json").write_text(json.dumps({"name": "external", "template": template}))
    return directory


def load_elements(root: Path, *elements: dict) -> None:
    load_design_style(write_design(root, list(elements)))


def plan_elements(
    root: Path, *elements: dict, size: PaperSize = A4, components: dict | None = None
) -> dict[str, PaintPlan]:
    """Lay out one page and return its plans by element key."""

    directory = write_design(root, list(elements), components)
    inputs = document(directory, str(directory), "main", paper=size)
    (page,) = lay_out_document(inputs).plan.page_plans
    return {plan.component_id.removeprefix("p1-"): plan for plan in page.plans}


def render_elements(
    root: Path, *elements: dict, size: PaperSize = A4, components: dict | None = None
) -> tuple[RenderInputs, RenderResult]:
    directory = write_design(root, list(elements), components)
    inputs = document(directory, str(directory), "main", paper=size)
    return inputs, render_frames_to_pdf(inputs)


def ink_outside(path: Path, regions) -> tuple[int, int, int, int] | None:
    """Return the bounds, in tenths of a millimeter, of ink on page one outside the regions."""

    with pdfium.PdfDocument(path) as document:
        ink = ImageOps.invert(document[0].render(scale=254 / 72).to_pil().convert("L"))
    draw = ImageDraw.Draw(ink)
    for region in regions:
        # Edge smoothing may color the next pixel.
        left, top, right, bottom = (round(value * 10) for value in edges(region))
        draw.rectangle((left - 1, top - 1, right + 1, bottom + 1), fill=0)
    # Smoothing also leaves a trace of gray, invisible in print, one pixel further away.
    return ink.point(lambda value: 255 if value >= 16 else 0).getbbox()


# What a page paints and does not count among its elements: the rows of its document, the
# ground that the engine rules behind a grid of codes, and lines.
ROWS = re.compile(r"p\d+-(fallback|inventory)-")
_GRID_GROUND = re.compile(r"p\d+-grid-(background|[xy]-\d+)$")


# Patterns that a design draws behind its text on purpose: no fault while they are painted first.
BACKGROUNDS = ("-grid-x-", "-grid-y-", "-sheet-hatch-")
# What is drawn with a fill or a stroke and has no text of its own.
SHAPES = ("rule", "line", "panel", "ellipse", "path")
SLACK_MM = 0.05


def inside(inner, outer, slack=SLACK_MM):
    return (
        inner["x_mm"] >= outer["x_mm"] - slack
        and inner["y_mm"] >= outer["y_mm"] - slack
        and inner["right_mm"] <= outer["right_mm"] + slack
        and inner["bottom_mm"] <= outer["bottom_mm"] + slack
    )


def overlap(first, second):
    width = min(first["right_mm"], second["right_mm"]) - max(first["x_mm"], second["x_mm"])
    height = min(first["bottom_mm"], second["bottom_mm"]) - max(first["y_mm"], second["y_mm"])
    return width > SLACK_MM and height > SLACK_MM


def _page_faults(page):
    """Yield what one page cuts off or prints over something else."""
    yield from (f"{name} overflows its box" for name in page["overflow_component_ids"])
    yield from (f"{name} leaves the page" for name in page["out_of_bounds_component_ids"])
    for check in page["separation_constraints"]:
        if not check["satisfied"]:
            yield f"{check['first_region_id']} is not apart from {check['second_region_id']}"

    texts = [part for part in page["components"] if part.get("used_rect")]
    for part in texts:
        if not inside(part["used_rect"], part["rect"]):
            yield f"{part['component_id']} prints outside its box"
        if not inside(part["used_rect"], page["rect"], 0):
            yield f"{part['component_id']} prints outside the page"
    yield from _printed_over(page["components"])


def _printed_over(parts):
    """Yield each text that lies over another text, an image or a rule or across a border.

    A panel has a border, drawn or not: a text or a QR code is inside it or outside it. The
    parts are in the order they are painted, so a shape that follows a QR code or a text and
    reaches into it is painted over it.
    """
    printed, shapes = [], []
    for order, part in enumerate(parts):
        name, kind = part["component_id"], part["component_type"]
        if kind == "image" or part.get("used_rect"):
            printed.append((name, kind == "image", part.get("used_rect", part["rect"]), order))
        elif kind in SHAPES:
            shapes.append((name, kind, part["rect"], order))

    for index, (name, is_image, rect, order) in enumerate(printed):
        for other, other_is_image, other_rect, _ in printed[index + 1 :]:
            if not (is_image and other_is_image) and overlap(rect, other_rect):
                yield f"{name} lies over {other}"
        for shape in shapes:
            if overlap(rect, shape[2]) and not _is_behind(shape, order):
                yield from _over_shape(name, is_image, rect, order, shape)


def _is_behind(shape, order):
    """Return whether a shape is a pattern of its design, painted before what stands on it."""
    name, _, _, painted = shape
    return painted < order and any(mark in name for mark in BACKGROUNDS)


def _over_shape(name, is_image, rect, order, shape):
    """Yield what is wrong with a text or a QR code that a shape reaches into."""
    other, kind, place, painted = shape
    if kind in ("rule", "line") and not is_image:
        yield f"{name} crosses {other}"
    if kind == "panel" and not inside(rect, place):
        yield f"{name} crosses the border of {other}"
    if painted > order and (is_image or kind not in ("rule", "line")):
        yield f"{other} is painted over {name}"


def layout_faults(layout):
    return [
        f"page {page['page_num']}: {fault}"
        for page in layout["pages"]
        for fault in _page_faults(page)
    ]


def place(rect):
    return pytest.approx((rect.x_mm, rect.y_mm, rect.width_mm, rect.height_mm), abs=0.01)


def parts_of_pages(layout):
    """Return what each page of a printed document paints, by the name of the part."""
    return [{part["component_id"]: part for part in page["components"]} for page in layout["pages"]]


def words_of(inputs, design, size):
    """Return the words that a document prints, by the names its design has for them."""
    kind = inputs.doc_type
    words = document_values(document_inputs.build_document_render_context(inputs, doc_type=kind))
    if kind == "recovery":
        layout = load_page_template(design, size).document(kind).recovery
        single_line = layout.passphrase.single_line
        words |= recovery_fields(inputs.recovery_meta, single_line_passphrase=single_line).values()
        words["print_mode"] = inputs.recovery_meta.passphrase_print_mode
    return words


def has_no_element(key, part):
    """Return whether a painted part is one that a page does not count among its elements."""
    return bool(part["component_type"] == "line" or ROWS.match(key) or _GRID_GROUND.match(key))


def sides(rect):
    return tuple(rect[side] for side in ("x_mm", "y_mm", "width_mm", "height_mm"))


def assert_matches_plan(inputs: RenderInputs, result: RenderResult) -> None:
    """The finished PDF shows its inputs, and planning alone tells what is in it."""
    assert inputs.page_size is not None
    validate_rendered_pdf_document(
        inputs=inputs,
        result=result,
        document_label=f"{inputs.design_name} {inputs.doc_type} {inputs.page_size.name}",
    )
    assert plan_document_summary(inputs) == result.document_summary


def assert_page_roles(inputs: RenderInputs, layout: dict, codes: int | None = None) -> None:
    """Check page roles and the position of each planned element on the same print."""
    design, kind, size = inputs.design_name, inputs.doc_type, inputs.page_size
    assert size is not None
    printed = parts_of_pages(layout)
    words = words_of(inputs, design, size)

    roles = []
    for number, parts in enumerate(printed, start=1):
        page = plan_page_elements(
            design, size, kind, words, page_number=number, page_count=len(printed), codes=codes
        )
        roles.append(page.role)

        assert_printed_elements(page, parts)
    assert roles[0] == "first" and set(roles[1:]) <= {"later", "trailing"}
    if codes is not None:
        assert roles[1] == "later"
    assert (roles[-1] == "trailing") == (kind == "kit")


def assert_printed_elements(page, parts):
    places = {element.key: place(element.rect) for element in page.elements}
    assert len(places) == len(page.elements)
    assert places == {
        key: sides(part["rect"]) for key, part in parts.items() if not has_no_element(key, part)
    }


def edges(rect) -> tuple[float, float, float, float]:
    return rect.x_mm, rect.y_mm, rect.right_mm, rect.bottom_mm


MONO = {"family": "Courier", "size_pt": 7, "color": "#000000"}
ROW_MM = 4
GAP_MM = 1.5
# What a line of a core font is higher than its size.
_CORE_LINE = 1.055


def plain(
    first=(10, 40, 180, 24),
    later=None,
    *,
    columns=1,
    gap=0,
    mono=MONO,
    row_mm=ROW_MM,
    lines=None,
    styles=None,
):
    """Return a recovery document that is only a stack of fallback lines on each page.

    A row is a little lower than ``row_mm``, so a stack that many times as high holds
    exactly that many rows. ``lines`` are settings of the lines that replace these.
    """
    line_mm = _CORE_LINE * mono["size_pt"] * 25.4 / 72
    padding = round((row_mm - line_mm) / 2 - 0.005, 3)
    settings = {
        "style": "mono",
        "number_style": "mono",
        "title_style": "mono",
        "padding": [padding, 0, padding, 0],
        "gap": GAP_MM,
        "sizes": [{"columns": columns}],
        "section_gap_rows": gap,
    } | (lines or {})

    def page(box):
        stack = {"key": "lines", "kind": "stack", "box": list(box), "stack": {"lines": settings}}
        return {"elements": [stack]}

    phrase = {"key": "phrase", "kind": "text", "box": [10, 10, 100, 100], "style": "mono"}
    recovery = {
        "passphrase": {
            "page": {"elements": [phrase | {"text": "{continuation_text}"}]},
            "style": "mono",
            "guidance_style": "mono",
            "width": 100,
            "height": 20,
        },
    }
    document = {"first": page(first), "continuation": page(later or first), "recovery": recovery}
    template = {"styles": {"mono": mono} | (styles or {}), "documents": {"recovery": document}}
    return Template.model_validate_json(json.dumps(template))


def width_for(groups, mono=MONO):
    """Return a width that holds `groups` groups after a two-digit number, and no digit more."""
    character_mm = 0.6 * mono["size_pt"] * 25.4 / 72
    return (len("00.") + 5 * groups - 1 + 0.5) * character_mm + GAP_MM + 0.2


@dataclass(frozen=True)
class Line:
    """One printed fallback line: the name of its row, its number if it has one, its words."""

    key: str
    number: TextBoxPlan | None
    words: TextBoxPlan

    @property
    def text(self) -> str:
        """Return the line as a reader of the page copies it."""
        words = self.words.lines[0].text
        return words if self.number is None else f"{self.number.lines[0].text} {words}"


def lines_of(plans: list[PaintPlan]) -> list[Line]:
    """Return the fallback lines among the plans of a page, in the order they are printed."""
    texts = {plan.component_id: plan for plan in plans if isinstance(plan, TextBoxPlan)}
    return [
        Line(name.removesuffix("-words"), texts.get(name.removesuffix("words") + "number"), plan)
        for name, plan in texts.items()
        if "-fallback-" in name and name.endswith("-words")
    ]


@dataclass(frozen=True)
class LaidOut:
    """A document laid out, with the surface that measured it."""

    inputs: RenderInputs
    surface: PdfSurface
    plan: DirectPdfDocumentPlan

    def page(self, number: int = 1) -> list[PaintPlan]:
        return list(self.plan.page_plans[number - 1].plans)

    def part(self, number: int, name: str):
        """Return the one plan of a page whose name ends like this."""
        (found,) = (plan for plan in self.page(number) if plan.component_id.endswith(name))
        return found


def lay_out_document(inputs: RenderInputs) -> LaidOut:
    """Lay out a document as it is printed, without painting it."""
    surface = build_document_surface(inputs)
    return LaidOut(inputs, surface, engine.plan_document(surface, inputs))


def lay_out(
    tmp_path,
    monkeypatch,
    template,
    *payloads,
    design="archive",
    size=A4,
    titled=True,
) -> LaidOut:
    """Lay out a recovery document that has one section for each payload, titled or not."""
    monkeypatch.setattr(engine, "load_page_template", lambda *_: template)
    inputs = document(tmp_path, design, "recovery", paper=size)
    frames = tuple(replace(inputs.frames[0], data=payload) for payload in payloads)
    sections = tuple(
        FallbackSection(f"FRAME {i}" if titled else None, frame) for i, frame in enumerate(frames)
    )
    return lay_out_document(replace(inputs, frames=frames, fallback_sections=sections))


def characters_of(byte_count: int) -> int:
    """Return how many characters the fallback text of this many bytes has."""
    return (byte_count * 8 + 4) // 5


def characters_in(line: str) -> int:
    """Return how many characters of the fallback text one printed line holds."""
    return sum(character not in {" ", "-"} for character in line)


def long_recovery(design: str, paper: str, *, main_bytes: int = 12_000) -> RenderInputs:
    """Return a recovery document with a main frame of this size. It is laid out, not written."""
    page_size = resolve_paper_size(paper)
    doc_id = b"\x33" * DOC_ID_LEN
    auth = Frame(VERSION, FrameType.AUTH, doc_id, 0, 1, b"a" * 500)
    main = Frame(VERSION, FrameType.MAIN_DOCUMENT, doc_id, 0, 1, b"m" * main_bytes)
    return RenderInputs(
        frames=(auth, main),
        output_path=Path("not-written.pdf"),
        context={
            "paper_size": page_size.name,
            "doc_id": doc_id.hex(),
            "created_timestamp_utc": "2026-07-13 12:00 UTC",
        },
        doc_type=DOC_TYPE_RECOVERY,
        design_name=design,
        origin=DocumentOrigin(kind="root_backup"),
        render_qr=False,
        render_fallback=True,
        recovery_meta=build_recovery_meta(
            passphrase="alpha bravo charlie delta echo foxtrot",
            quorum_threshold=2,
            quorum_shares=3,
            signing_pub=b"\x31" * 32,
        ),
        fallback_sections=(
            FallbackSection(label="AUTH FRAME", frame=auth),
            FallbackSection(label="MAIN FRAME", frame=main),
        ),
        page_size=page_size,
    )


__all__ = [
    "GAP_MM",
    "INK",
    "LaidOut",
    "Line",
    "MONO",
    "PrintedSample",
    "PrintedSamples",
    "QR",
    "ROW_MM",
    "ROWS",
    "STYLES",
    "SampleCopies",
    "assert_matches_plan",
    "assert_page_roles",
    "assert_printed_elements",
    "changed_design",
    "characters_in",
    "characters_of",
    "document",
    "edges",
    "has_no_element",
    "ink_outside",
    "inside",
    "lay_out",
    "lay_out_document",
    "layout_faults",
    "lines_of",
    "load_elements",
    "long_recovery",
    "overlap",
    "parts_of_pages",
    "place",
    "plain",
    "plan_elements",
    "render_elements",
    "sample_document",
    "shard_layouts",
    "sides",
    "width_for",
    "with_codes",
    "words_of",
    "write_design",
]
