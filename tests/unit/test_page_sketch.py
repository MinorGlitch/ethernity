"""What a drawn page says, compared with the page that is really printed."""

from __future__ import annotations

import ast
import json
import shutil
from collections.abc import Callable
from dataclasses import asdict, replace
from pathlib import Path

import pytest

from ethernity.page_sizes import PAPER_SIZES
from ethernity.render.copy_catalog import build_copy_bundle
from ethernity.render.design_style import load_page_template
from ethernity.render.designs import list_design_definitions
from ethernity.render.direct_pdf.components import (
    ImageBoxPlan,
    PanelPlan,
    RulePlan,
    TextBoxPlan,
)
from ethernity.render.direct_pdf.document import build_document_surface
from ethernity.render.direct_pdf.engine import plan_document
from ethernity.render.direct_pdf.types import PdfColor
from ethernity.render.types import DocumentOrigin, RenderInputs, ShardPosition
from ethernity.tasks.models import DocumentKind
from ethernity.tasks.page_sketch import PageSketch, PrintedDocument, page_sketch
from ethernity.tasks.task_types import TaskKey
from tests.support.template_samples import inputs_for

PICTURES = Path(__file__).parents[2] / "src" / "ethernity" / "app" / "desk" / "pictures.py"

SHEET = ShardPosition(index=1, total=3, threshold=2)
# Each document as template_samples prints it, and the name it has in the design files.
DOCUMENTS: dict[str, PrintedDocument] = {
    "main": PrintedDocument("backup"),
    "recovery": PrintedDocument("guide"),
    "kit_index": PrintedDocument("inventory"),
    "shard": PrintedDocument("sheet", sheet=SHEET),
    "signing_key_shard": PrintedDocument("signing_sheet", sheet=SHEET),
    "kit": PrintedDocument("kit"),
}
DESIGNS = list_design_definitions()
EVERY_DOCUMENT = [
    pytest.param(design.name, paper, name, id=f"{design.name}-{paper}-{name}")
    for design in DESIGNS.values()
    for paper in PAPER_SIZES
    for name in sorted(design.documents)
]


def _inputs(tmp_path: Path, design: str, paper: str, name: str) -> RenderInputs:
    """What the engine gets for this document. The samples have the origin of a new backup."""
    inputs = inputs_for(tmp_path, design, name, size=PAPER_SIZES[paper])
    return replace(inputs, origin=DocumentOrigin(kind="recovery_kit")) if name == "kit" else inputs


def _printed(inputs: RenderInputs, page_number: int = 1) -> tuple[object, ...]:
    """Everything that the PDF engine puts on one page."""
    plan = plan_document(build_document_surface(inputs), inputs)
    return tuple(plan.page_plans[page_number - 1].plans)


def _text_boxes(page: tuple[object, ...]) -> list[tuple[str, TextBoxPlan]]:
    return [
        (" ".join(line.text for line in plan.lines), plan)
        for plan in page
        if isinstance(plan, TextBoxPlan)
    ]


def _texts(page: tuple[object, ...]) -> list[str]:
    return [text for text, _ in _text_boxes(page)]


def _printed_second_line(inputs: RenderInputs, page: tuple[object, ...]) -> tuple[str, str] | None:
    """The second line and its ink. None when this design does not print it."""
    words = build_copy_bundle(
        doc_type=inputs.doc_type, context={"origin": asdict(inputs.origin)}, shard=inputs.shard
    )["subtitle"]
    found = [box for box in _text_boxes(page) if box[0].upper() == str(words).upper()]
    if not found:
        return None
    text, plan = min(found, key=lambda box: box[1].rect.y_mm)
    return text, _hex(plan.fit.style.color) or ""


def _printed_rule(page: tuple[object, ...], title: TextBoxPlan, paper: str) -> str | None:
    """The colour of the first line across the top part of the page, below the title."""
    size = PAPER_SIZES[paper]
    rules = [
        plan
        for plan in page
        if isinstance(plan, RulePlan)
        and plan.rect.width_mm >= 0.6 * size.width_mm
        and title.rect.y_mm < plan.rect.y_mm < 0.3 * size.height_mm
    ]
    highest = min(rules, key=lambda plan: plan.rect.y_mm, default=None)
    return _hex(highest.color) if highest else None


def _hex(colour: PdfColor | None) -> str | None:
    return None if colour is None else f"#{colour.red:02x}{colour.green:02x}{colour.blue:02x}"


def _code_places(page: tuple[object, ...], paper: str) -> list[tuple[float, ...]]:
    size = PAPER_SIZES[paper]
    return [
        (
            plan.rect.x_mm / size.width_mm,
            plan.rect.y_mm / size.height_mm,
            plan.rect.width_mm / size.width_mm,
            plan.rect.height_mm / size.height_mm,
        )
        for plan in page
        if isinstance(plan, ImageBoxPlan)
    ]


def _places(sketch: PageSketch) -> list[tuple[float, ...]]:
    return [(code.x, code.y, code.width, code.height) for code in sketch.codes]


def _with_codes(inputs: RenderInputs, count: int) -> RenderInputs:
    frames = tuple(replace(inputs.frames[0], index=i, total=count) for i in range(count))
    return replace(inputs, frames=frames, qr_payloads=tuple(f"code {i}" for i in range(count)))


@pytest.mark.parametrize("design,paper,name", EVERY_DOCUMENT)
def test_a_page_has_the_paper_the_words_the_inks_and_the_lines_that_are_printed(
    tmp_path: Path, design: str, paper: str, name: str
) -> None:
    size = PAPER_SIZES[paper]
    inputs = _inputs(tmp_path, design, paper, name)
    page = _printed(inputs)
    panels = [plan for plan in page if isinstance(plan, PanelPlan) and plan.fill is not None]
    papers = [_hex(plan.fill) for plan in panels if plan.rect.height_mm > 0.99 * size.height_mm]
    bands = [
        _hex(plan.fill)
        for plan in panels
        if plan.rect.y_mm < 0.1
        and plan.rect.width_mm > 0.99 * size.width_mm
        and plan.rect.height_mm < size.height_mm / 5
    ]

    sketch = page_sketch(design, paper, DOCUMENTS[name])

    texts = _texts(page)
    assert (sketch.width_mm, sketch.height_mm) == (size.width_mm, size.height_mm)
    assert [sketch.paper] == (papers or ["#ffffff"])
    assert sketch.title in texts
    title = min(
        (plan for text, plan in _text_boxes(page) if text == sketch.title),
        key=lambda plan: plan.rect.y_mm,
    )
    assert sketch.ink == _hex(title.fit.style.color)
    second_line = (sketch.subtitle, sketch.subtitle_ink) if sketch.subtitle else None
    assert second_line == _printed_second_line(inputs, page)
    assert sketch.rule == _printed_rule(page, title, paper)
    assert [sketch.band.fill if sketch.band else None] == (bands or [None])
    if sketch.band:
        assert " // ".join(sketch.band.phrases) in texts


@pytest.mark.parametrize("design,paper,name", EVERY_DOCUMENT)
def test_the_codes_stand_where_they_are_printed(
    tmp_path: Path, design: str, paper: str, name: str
) -> None:
    inputs = _inputs(tmp_path, design, paper, name)
    sketch = page_sketch(design, paper, DOCUMENTS[name])
    if len(sketch.codes) > 1:
        inputs = _with_codes(inputs, len(sketch.codes))

    printed = _code_places(_printed(inputs), paper)

    sheet = load_page_template(DESIGNS[design].directory, PAPER_SIZES[paper]).document(name).sheet
    if sheet is None or sheet.qr_area_top is None:
        assert _places(sketch) == pytest.approx(printed, abs=1e-6)
        return
    ((x, y, width, height),) = _places(sketch)
    ((printed_x, printed_y, printed_width, printed_height),) = printed
    assert (x, width, height) == pytest.approx((printed_x, printed_width, printed_height))
    # These designs move the code of a sheet down when there are few lines of text below it.
    assert -1e-6 <= printed_y - y < 0.17


@pytest.mark.parametrize("design", DESIGNS)
@pytest.mark.parametrize("paper", PAPER_SIZES)
@pytest.mark.parametrize("name", ["main", "kit"])
def test_later_pages_have_their_own_places_for_codes(
    tmp_path: Path, design: str, paper: str, name: str
) -> None:
    first = page_sketch(design, paper, DOCUMENTS[name])
    second = page_sketch(design, paper, DOCUMENTS[name], 2)
    count = len(first.codes) + len(second.codes)
    inputs = _with_codes(_inputs(tmp_path, design, paper, name), count)
    page = _printed(inputs, 2)

    assert second.codes
    assert _places(second) == pytest.approx(_code_places(page, paper), abs=1e-6)
    assert second.title in _texts(page)
    second_line = (second.subtitle, second.subtitle_ink) if second.subtitle else None
    assert second_line == _printed_second_line(inputs, page)


@pytest.mark.parametrize("design", DESIGNS)
def test_a_page_that_is_not_full_has_only_the_codes_that_are_left(design: str) -> None:
    document = PrintedDocument("backup")
    first = len(page_sketch(design, "A4", document).codes)
    later = page_sketch(design, "A4", document, 2).codes

    document = PrintedDocument("backup", codes=first + len(later) + 2)

    assert len(page_sketch(design, "A4", document, 1).codes) == first
    assert page_sketch(design, "A4", document, 2).codes == later
    assert page_sketch(design, "A4", document, 3).codes == later[:2]


@pytest.mark.parametrize(
    "design,paper,ink,second_ink,rule,band",
    [
        ("archive", "#ffffff", "#111418", "#111418", "#0f172a", None),
        ("forge", "#ffffff", "#0f172a", "#475569", "#0f172a", None),
        ("ledger", "#fbf6ef", "#0b1a26", "#2f4352", "#2b3f46", None),
        ("maritime", "#f2f6f7", "#0c2230", None, "#1f5e73", None),
        ("sentinel", "#ffffff", "#000000", "#9c7f49", "#000000", "#f2a20d"),
    ],
)
def test_each_design_has_its_own_colours(
    design: str, paper: str, ink: str, second_ink: str | None, rule: str, band: str | None
) -> None:
    sketch = page_sketch(design, "A4", PrintedDocument("backup"))

    assert (sketch.paper, sketch.ink) == (paper, ink)
    assert (sketch.subtitle_ink, sketch.rule) == (second_ink, rule)
    assert (sketch.band.fill if sketch.band else None) == band


def test_every_design_has_its_colours_checked_above() -> None:
    assert set(DESIGNS) == {"archive", "forge", "ledger", "maritime", "sentinel"}


@pytest.mark.parametrize(
    "document,task,title",
    [
        ("backup", "backup", "MAIN DOCUMENT"),
        ("backup", "add_files", "UPDATE DOCUMENT"),
        ("backup", "rebuild", "REBUILT BACKUP MAIN DOCUMENT"),
        ("guide", "backup", "RECOVERY DOCUMENT"),
        ("guide", "add_files", "RECOVERY DOCUMENT"),
        ("guide", "rebuild", "RECOVERY DOCUMENT"),
        ("inventory", "backup", "RECOVERY KIT INDEX"),
        ("inventory", "rebuild", "REBUILT BACKUP RECOVERY KIT INDEX"),
        ("sheet", "backup", "SHARD DOCUMENT"),
        ("sheet", "add_files", "REPLACEMENT SHARD DOCUMENT"),
        ("sheet", "rebuild", "REBUILT BACKUP SHARD DOCUMENT"),
        ("sheet", "replace_recovery_docs", "REPLACEMENT SHARD DOCUMENT"),
        ("signing_sheet", "backup", "SIGNING KEY SHARD"),
        ("signing_sheet", "add_files", "REPLACEMENT SIGNING KEY SHARD"),
        ("signing_sheet", "rebuild", "REBUILT BACKUP SIGNING KEY SHARD"),
        ("signing_sheet", "replace_recovery_docs", "REPLACEMENT SIGNING KEY SHARD"),
        ("kit", "kit", "RECOVERY KIT"),
    ],
)
def test_a_document_has_the_title_of_the_task_that_prints_it(
    document: DocumentKind, task: TaskKey, title: str
) -> None:
    sheet = SHEET if document in ("sheet", "signing_sheet") else None

    sketch = page_sketch("sentinel", "A4", PrintedDocument(document, task, sheet=sheet))

    assert sketch.title == title


def test_a_kit_never_comes_from_a_backup() -> None:
    assert PrintedDocument("kit").origin == DocumentOrigin(kind="recovery_kit")
    assert PrintedDocument("kit", "kit").origin == DocumentOrigin(kind="recovery_kit")


@pytest.mark.parametrize(
    "name,body",
    [
        ("main", "codes"),
        ("recovery", "text"),
        ("kit_index", "table"),
        ("shard", "sheet"),
        ("signing_key_shard", "sheet"),
        ("kit", "codes"),
    ],
)
def test_a_page_says_what_it_is_filled_with(name: str, body: str) -> None:
    sketch = page_sketch("sentinel", "A4", DOCUMENTS[name])

    assert sketch.body == body
    assert bool(sketch.codes) == (body in ("codes", "sheet"))


def test_a_design_without_a_line_below_the_title_gets_none() -> None:
    sheet = PrintedDocument("sheet", sheet=SHEET)

    assert page_sketch("ledger", "A4", sheet).rule is None
    assert page_sketch("sentinel", "A4", sheet).rule == "#000000"


def test_a_design_prints_its_second_line_only_where_it_wants_to() -> None:
    update = PrintedDocument("backup", "add_files", update_number=3, backup_id="8d44f129")

    assert page_sketch("maritime", "A4", PrintedDocument("backup")).subtitle is None
    assert page_sketch("maritime", "A4", update).subtitle == (
        "Update 03 | Original backup ID: 8d44f129"
    )


@pytest.mark.parametrize("known", [{}, {"update_number": 3}, {"backup_id": "8d44f129"}])
def test_an_update_has_no_second_line_until_its_number_and_backup_are_known(known) -> None:
    sketch = page_sketch("sentinel", "A4", PrintedDocument("backup", "add_files", **known))

    assert (sketch.title, sketch.subtitle, sketch.subtitle_ink) == ("UPDATE DOCUMENT", None, None)


def test_the_band_of_a_sheet_says_whether_it_opens_the_backup_by_itself() -> None:
    def last_phrase(needed: int) -> str:
        place = ShardPosition(index=1, total=3, threshold=needed)
        band = page_sketch("sentinel", "A4", PrintedDocument("sheet", sheet=place)).band
        assert band is not None
        return band.phrases[-1]

    assert last_phrase(2) == "SINGLE SHARD CANNOT RECOVER THE SECRET"
    assert last_phrase(1) == "THIS SHARD ALONE RECOVERS THE SECRET"


@pytest.mark.parametrize("document", ["sheet", "signing_sheet"])
def test_a_sheet_must_say_which_one_it_is(document: DocumentKind) -> None:
    with pytest.raises(ValueError, match="sheet"):
        PrintedDocument(document)


def test_only_a_sheet_has_a_place_among_the_sheets() -> None:
    with pytest.raises(ValueError, match="sheet"):
        PrintedDocument("backup", sheet=SHEET)


@pytest.mark.parametrize("design", DESIGNS)
@pytest.mark.parametrize("paper", PAPER_SIZES)
def test_the_last_page_of_a_kit_is_instructions(design: str, paper: str) -> None:
    kit = PrintedDocument("kit", "kit")
    before, last = (page_sketch(design, paper, kit, number, 6) for number in (5, 6))

    assert before.body == "codes" and before.codes
    assert last.body == "instructions" and not last.codes
    assert last.title == "RECOVERY KIT"
    assert (last.paper, last.ink) == (before.paper, before.ink)


def test_a_page_count_that_nobody_knows_stays_unknown() -> None:
    document = PrintedDocument("guide")

    unknown = page_sketch("sentinel", "A4", document)
    known = page_sketch("sentinel", "A4", document, 21, 54)

    assert (unknown.page_number, unknown.page_count) == (1, None)
    assert (known.page_number, known.page_count) == (21, 54)


@pytest.mark.parametrize("number,count", [(0, None), (0, 3), (4, 3)])
def test_a_page_that_does_not_exist_is_refused(number: int, count: int | None) -> None:
    with pytest.raises(ValueError, match="page"):
        page_sketch("sentinel", "A4", PrintedDocument("backup"), number, count)


def test_a_paper_size_that_does_not_exist_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown paper size"):
        page_sketch("sentinel", "A0", PrintedDocument("backup"))


def _is_plain(sketch: PageSketch, title: str) -> bool:
    colours = (sketch.paper, sketch.ink, sketch.subtitle_ink, sketch.band, sketch.rule)
    return sketch.title == title and not any(colours) and not sketch.codes and not sketch.subtitle


def test_an_unknown_design_gives_a_plain_page_with_the_name_of_the_document() -> None:
    sketch = page_sketch("nobody-has-this", "A5", PrintedDocument("backup", "rebuild"), 2, 9)

    assert _is_plain(sketch, "REBUILT BACKUP MAIN DOCUMENT")
    assert (sketch.width_mm, sketch.height_mm) == (148, 210)
    assert (sketch.page_number, sketch.page_count) == (2, 9)


@pytest.mark.parametrize("paper", PAPER_SIZES)
def test_a_document_that_a_design_never_prints_is_plain(paper: str) -> None:
    without = [name for name, design in DESIGNS.items() if "kit_index" not in design.documents]

    assert without
    for design in without:
        assert _is_plain(
            page_sketch(design, paper, PrintedDocument("inventory")), "RECOVERY KIT INDEX"
        )


@pytest.fixture
def own_design(tmp_path: Path) -> Callable[[str, Callable[[dict], None]], str]:
    """Make a changed copy of a design under another name."""

    def make(original: str, change: Callable[[dict], None]) -> str:
        folder = tmp_path / "own"
        shutil.copytree(DESIGNS[original].directory, folder)
        for name in ("design.json", "style.json"):
            path = folder / name
            data = json.loads(path.read_text(encoding="utf-8"))
            data["name"] = "own"
            change(data)
            path.write_text(json.dumps(data), encoding="utf-8")
        return str(folder)

    return make


def _first_page(data: dict) -> list[dict]:
    """The elements of the main document. Nothing for the file that has no template."""
    template = data.get("template")
    return template["documents"]["main"]["first"]["elements"] if template else []


def _add_band(data: dict, words: str) -> None:
    if elements := _first_page(data):
        styles = data["template"]["styles"]
        styles["band"] = {**next(iter(styles.values())), "color": "#fafafa"}
        elements += [
            {"key": "stripe", "kind": "panel", "box": [0, 0, 210, 9], "fill": "#336699"},
            {"key": "edge", "kind": "rule", "box": [0, 9, 210, 1], "fill": "#abcdef"},
            {
                "key": "words",
                "kind": "text",
                "box": [10, 2, 190, 5],
                "text": words,
                "style": "band",
            },
        ]


def test_a_design_that_adds_a_band_gets_one(own_design) -> None:
    words = "PAGE {page_number} // {copy_header_guidance_upper} // KEEP DRY"
    design = own_design("archive", lambda data: _add_band(data, words))

    sketch = page_sketch(design, "A4", PrintedDocument("backup"))

    assert sketch.band is not None
    assert asdict(sketch.band) == {
        "fill": "#336699",
        "phrases": ("PAGE 1", "USE WITH MATCHING RECOVERY DOCUMENT", "KEEP DRY"),
        "ink": "#fafafa",
    }
    # The line at the edge of the band is not the one below the title.
    assert sketch.rule == page_sketch("archive", "A4", PrintedDocument("backup")).rule


def test_a_band_with_words_that_are_not_known_yet_stays_empty(own_design) -> None:
    words = "{doc_id} // PAGE {page_number} OF {page_count}"
    design = own_design("archive", lambda data: _add_band(data, words))

    band = page_sketch(design, "A4", PrintedDocument("backup")).band

    assert band is not None
    assert (band.fill, band.phrases) == ("#336699", ())


def test_codes_fill_their_places_in_the_order_of_the_design(own_design) -> None:
    def number_backwards(data: dict) -> None:
        if elements := _first_page(data):
            first = data["template"]["documents"]["main"]["first"]
            first["qr_capacity"], first["grid"] = 2, None
            elements[:] = [element for element in elements if element["key"] != "codes"] + [
                {"key": f"code-{slot}", "kind": "image", "box": [x, 99, 42, 42], "qr_slot": slot}
                for slot, x in ((1, 105), (0, 21))
            ]

    design = own_design("archive", number_backwards)

    (code,) = page_sketch(design, "A4", PrintedDocument("backup", codes=1)).codes

    assert code.x == pytest.approx(21 / 210)


def test_a_design_that_drops_its_band_has_none(own_design) -> None:
    def drop(node: object) -> object:
        if isinstance(node, dict):
            return {key: drop(value) for key, value in node.items()}
        if isinstance(node, list):
            return [drop(item) for item in node if not _is_orange(item)]
        return node

    def _is_orange(item: object) -> bool:
        return isinstance(item, dict) and item.get("fill") == "#f2a20d"

    def drop_band(data: dict) -> None:
        data.update({key: drop(value) for key, value in data.items()})

    design = own_design("sentinel", drop_band)
    sketch = page_sketch(design, "A4", PrintedDocument("backup"))

    assert sketch.title == "MAIN DOCUMENT"
    assert sketch.band is None


def test_a_design_without_a_title_gives_a_plain_page(own_design) -> None:
    def forget_title(data: dict) -> None:
        if elements := _first_page(data):
            elements[:] = [
                {"key": "paper", "kind": "panel", "box": [0, 0, 210, 297], "fill": "#123456"}
            ]

    design = own_design("archive", forget_title)

    assert _is_plain(page_sketch(design, "A4", PrintedDocument("backup")), "MAIN DOCUMENT")


def _without_main_layout(data: dict) -> None:
    if "template" in data:
        del data["template"]["documents"]["main"]


def _with_open_brace(data: dict) -> None:
    if elements := _first_page(data):
        style = next(iter(data["template"]["styles"]))
        elements.append(
            {"key": "more", "kind": "text", "box": [9, 99, 99, 5], "text": "a { b", "style": style}
        )


@pytest.mark.parametrize("damage", [_without_main_layout, _with_open_brace, dict.clear])
def test_a_broken_design_gives_a_plain_page(own_design, damage: Callable[[dict], None]) -> None:
    design = own_design("archive", damage)

    assert _is_plain(page_sketch(design, "A4", PrintedDocument("backup")), "MAIN DOCUMENT")


def test_a_paper_that_a_design_does_not_print_on_gives_a_plain_page(own_design) -> None:
    def want_large_paper(data: dict) -> None:
        for support in data.get("page_support", {}).values():
            support["minimum_width_mm"] = 200

    design = own_design("archive", want_large_paper)

    assert page_sketch(design, "A4", PrintedDocument("backup")).paper == "#ffffff"
    assert _is_plain(page_sketch(design, "A5", PrintedDocument("backup")), "MAIN DOCUMENT")


def _asked_for(protocol: str) -> list[str]:
    """What the drawing side reads. It imports Textual, so its source is read instead."""
    tree = ast.parse(PICTURES.read_text(encoding="utf-8"))
    (found,) = [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == protocol]
    return [node.name for node in found.body if isinstance(node, ast.FunctionDef)]


def test_a_page_has_everything_that_the_drawing_needs() -> None:
    page = page_sketch("sentinel", "A4", PrintedDocument("backup"))

    for protocol, thing in (
        ("PrintedPage", page),
        ("PrintedBand", page.band),
        ("PrintedCode", page.codes[0]),
    ):
        assert _asked_for(protocol)
        assert [name for name in _asked_for(protocol) if not hasattr(thing, name)] == []
    # The drawing remembers finished pictures by their pages.
    assert hash(page) == hash(replace(page))
