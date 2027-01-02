"""Template documents preserve their printed content and geometry."""

from __future__ import annotations

import json
import shutil
from dataclasses import asdict, replace
from pathlib import Path
from tempfile import mkdtemp

import pytest

from ethernity.render.backend_dispatch import plan_document_summary, render_frames_to_pdf
from ethernity.render.design_style import load_design_style
from ethernity.render.designs import list_design_definitions
from ethernity.render.recovery_meta import build_recovery_meta
from ethernity.render.validation import validate_rendered_pdf_document
from tests.support.documents import document, printed_pages
from tests.support.samples import A4, A5, DESIGNS, every_document, paper_id

pytestmark = pytest.mark.usefixtures("reuse_qr_images")


@pytest.mark.parametrize("design,kind,size", every_document(kinds=("kit_index",), papers=(A4, A5)))
def test_inventory_without_rows_is_printed(tmp_path, design, kind, size):
    inputs = document(tmp_path, design, kind, paper=size)
    _, (text,) = printed_pages(inputs)
    assert "RECOVERY KIT INDEX" in text
    assert "KIT-PAGE-01 No QR chunks" in text


@pytest.mark.parametrize("design", DESIGNS)
@pytest.mark.parametrize("size", (A4, A5), ids=paper_id)
@pytest.mark.parametrize("quorum", (None, 255))
def test_recovery_document_without_a_printed_passphrase_fits(tmp_path, design, size, quorum):
    inputs = replace(
        document(tmp_path, design, "recovery", paper=size),
        recovery_meta=build_recovery_meta(
            passphrase=None, quorum_threshold=quorum, quorum_shares=quorum, signing_pub=None
        ),
    )
    layout, texts = printed_pages(inputs)
    assert ("255 of 255" in texts[0]) == (quorum == 255)
    assert all(
        part.text_metadata is None or part.text_metadata.role != "recovery_passphrase"
        for page in layout.pages
        for part in page.components
    )


def test_add_template_without_registering_code(tmp_path):
    directory = tmp_path / "new-template"
    shutil.copytree(list_design_definitions()["forge"].directory, directory)
    definition = json.loads((directory / "design.json").read_text())
    definition["name"] = "new-template"
    (directory / "design.json").write_text(json.dumps(definition))
    style = json.loads((directory / "style.json").read_text())
    style["name"] = "new-template"
    for text_style in style["template"]["styles"].values():
        text_style["color"] = "#642486"
    (directory / "style.json").write_text(json.dumps(style))

    inputs = document(tmp_path, str(directory), "main")
    planned = plan_document_summary(inputs)
    assert not inputs.output_path.exists()
    result = render_frames_to_pdf(inputs)
    assert result.document_summary == planned
    validate_rendered_pdf_document(inputs=inputs, result=result, document_label="new template")
    (page,) = result.layout_report.pages
    assert {line.color for _, line in page.painted_text_lines()} == {(100, 36, 134)}


@pytest.mark.parametrize("size", (A4, A5), ids=paper_id)
def test_inventory_wraps_long_rows_and_paginates_without_loss(tmp_path, size):
    inputs = document(tmp_path, "forge", "kit_index", paper=size)
    rows = [{"component_id": f"ROW-{i:04d}", "detail": "Long description " * 12} for i in range(30)]
    inputs = replace(inputs, context={**inputs.context, "inventory_rows": rows})
    result = render_frames_to_pdf(inputs)
    assert result.document_summary.page_count > 1
    validate_rendered_pdf_document(
        inputs=inputs,
        result=result,
        document_label="inventory",
        expected_text=(*(row["component_id"] for row in rows), "Long description"),
    )


BODY = ("documents", "recovery", "first", "elements", 1, "stack", "children")


def _load_forge(root, path=(), value=None):
    """Load a copy of Forge with the setting at this path of its template changed, if any."""
    directory = Path(mkdtemp(dir=root)) / "forge"
    shutil.copytree(list_design_definitions()["forge"].directory, directory)
    style = json.loads((directory / "style.json").read_text())
    if path:
        *parents, setting = path
        node = style["template"]
        for name in parents:
            node = node[name]
        node[setting] = value
    (directory / "style.json").write_text(json.dumps(style))
    return load_design_style(directory)


@pytest.mark.parametrize(
    ("path", "value", "message"),
    (
        (
            (*BODY, 1, "margin"),
            [float("nan"), 0, 0, 0],
            r"margin\.0 \(element 'metadata-heading'\): Input should be a finite number",
        ),
        (
            (*BODY, 0, "stack", "lines", "sizes", 0, "columns"),
            0,
            r"columns \(element 'fallback'\): Input should be greater than or equal to 1",
        ),
        (
            ("styles", "footer-caption", "color"),
            "blue",
            r"template\.styles\.footer-caption\.color: String should match pattern",
        ),
        (
            ("styles", "footer-caption", "size_pt"),
            2,
            r"template\.styles\.footer-caption\.size_pt: .* greater than or equal to 6",
        ),
        (
            ("documents", "main", "first", "elements", 0, "ref"),
            "no-such-header",
            "template: .*unknown component: no-such-header",
        ),
        (("unknown",), True, r"template\.unknown: Extra inputs are not permitted"),
    ),
    ids=("not-a-number", "no-columns", "colour", "small-type", "header", "unknown-key"),
)
def test_one_wrong_setting_in_a_template_fails_before_drawing(tmp_path, path, value, message):
    assert _load_forge(tmp_path).template

    with pytest.raises(ValueError, match=message):
        _load_forge(tmp_path, path, value)


def test_impossible_inventory_row_fails_instead_of_looping(tmp_path):
    inputs = document(tmp_path, "forge", "kit_index")
    inputs = replace(
        inputs,
        context={
            **inputs.context,
            "inventory_rows": [
                {"component_id": "too-tall", "detail": "word " * 5000},
            ],
        },
    )
    refusal = (
        r"design '\w+', document 'kit_index', paper A4 \(210 x 297 mm\):"
        " inventory: page 1 has no room for p1-inventory-0-row"
    )
    inputs.output_path.write_bytes(b"previous output")
    with pytest.raises(ValueError, match=refusal):
        render_frames_to_pdf(inputs)
    assert inputs.output_path.read_bytes() == b"previous output"


def test_templates_contain_no_python_implementation():
    for definition in list_design_definitions().values():
        assert not tuple(definition.directory.rglob("*.py")), definition.name
        assert load_design_style(definition.directory).template, definition.name


def test_output_with_explicit_timestamp_is_deterministic(tmp_path):
    inputs = document(tmp_path, "forge", "shard")
    render_frames_to_pdf(inputs)
    first = inputs.output_path.read_bytes()
    debug = tmp_path / "layout.json"
    result = render_frames_to_pdf(replace(inputs, layout_debug_json_path=debug))
    assert inputs.output_path.read_bytes() == first
    (page,) = json.loads(debug.read_text())["pages"]
    (printed,) = result.layout_report.pages
    assert page["page_num"] == page["qr_count"] == 1
    assert not page["overflow"]
    assert page["component_ids"] == list(printed.component_ids)
    assert page["separation_constraints"] == [asdict(gap) for gap in printed.separation_constraints]
