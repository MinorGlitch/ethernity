"""Template documents preserve their printed content and geometry."""

from __future__ import annotations

import json
import shutil
from dataclasses import replace
from pathlib import Path
from tempfile import mkdtemp

import pytest
from pypdf import PdfReader

from ethernity.formats.extension_mode import UpdateMode
from ethernity.render.backend_dispatch import plan_document_summary, render_frames_to_pdf
from ethernity.render.design_style import load_design_style
from ethernity.render.designs import list_design_definitions
from ethernity.render.direct_pdf.document import build_document_surface
from ethernity.render.direct_pdf.engine import plan_document
from ethernity.render.recovery_meta import build_recovery_meta
from ethernity.render.types import DocumentOrigin
from ethernity.render.validation import validate_rendered_pdf_document
from tests.support.samples import LAID_OUT_PAPERS
from tests.support.template_samples import inputs_for

pytestmark = pytest.mark.usefixtures("reuse_qr_images")

ROUTES = tuple(
    (design.name, kind)
    for design in list_design_definitions().values()
    for kind in sorted(design.documents)
)

UPDATES_TO_KEEP = {
    UpdateMode.CUMULATIVE: "original backup and this update. you need no earlier update",
    UpdateMode.INCREMENTAL: "original backup and every update through this one",
}


@pytest.mark.parametrize("design,kind", ROUTES)
@pytest.mark.parametrize("size", LAID_OUT_PAPERS, ids=lambda size: size.name)
def test_every_template_document_and_geometry_preserves_content(tmp_path, design, kind, size):
    inputs = inputs_for(tmp_path, design, kind, size=size)
    result = render_frames_to_pdf(inputs)
    validate_rendered_pdf_document(
        inputs=inputs, result=result, document_label=f"{design}/{kind}/{size.name}"
    )
    assert plan_document_summary(inputs) == result.document_summary


@pytest.mark.parametrize("design", tuple(list_design_definitions()))
@pytest.mark.parametrize(
    "size", (*LAID_OUT_PAPERS[:2], LAID_OUT_PAPERS[-1]), ids=lambda size: size.name
)
@pytest.mark.parametrize(
    ("kind", "mode"),
    (
        ("main", None),
        ("main", UpdateMode.CUMULATIVE),
        ("main", UpdateMode.INCREMENTAL),
        ("recovery", None),
        ("recovery", UpdateMode.CUMULATIVE),
    ),
)
def test_long_titles_and_update_notes_fit_on_every_page(tmp_path, design, size, kind, mode):
    """Print an update of this mode, or a rebuilt backup."""
    inputs = inputs_for(tmp_path, design, kind, size=size, phrase=None)
    frame = inputs.frames[0]
    if kind == "main":
        inputs = replace(
            inputs, frames=tuple(replace(frame, index=index, total=14) for index in range(14))
        )
    origin = (
        DocumentOrigin("extension", extension_index=2, update_mode=mode, root_doc_id="11" * 8)
        if mode is not None
        else DocumentOrigin("rebuilt_backup")
    )
    inputs = replace(inputs, origin=origin)
    result = render_frames_to_pdf(inputs)
    if kind == "main":
        assert result.document_summary.page_count > 1
    validate_rendered_pdf_document(
        inputs=inputs, result=result, document_label=f"{design}/{kind}/{mode}/{size.name}"
    )
    if mode is not None:
        text = PdfReader(inputs.output_path).pages[0].extract_text().lower()
        assert "update 02" in text
        assert UPDATES_TO_KEEP[mode] in " ".join(text.split())


@pytest.mark.parametrize("design", tuple(list_design_definitions()))
@pytest.mark.parametrize(
    "size", (*LAID_OUT_PAPERS[:2], LAID_OUT_PAPERS[-1]), ids=lambda size: size.name
)
@pytest.mark.parametrize("quorum", (None, 255))
def test_recovery_document_without_a_printed_passphrase_fits(tmp_path, design, size, quorum):
    inputs = replace(
        inputs_for(tmp_path, design, "recovery", size=size),
        recovery_meta=build_recovery_meta(
            passphrase=None, quorum_threshold=quorum, quorum_shares=quorum, signing_pub=None
        ),
    )
    validate_rendered_pdf_document(
        inputs=inputs, result=render_frames_to_pdf(inputs), document_label=f"{design}/{size.name}"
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
    for kind in definition["documents"]:
        inputs = inputs_for(tmp_path, str(directory), kind)
        result = render_frames_to_pdf(inputs)
        validate_rendered_pdf_document(inputs=inputs, result=result, document_label="new template")


@pytest.mark.parametrize(
    "size", (LAID_OUT_PAPERS[0], LAID_OUT_PAPERS[-1]), ids=lambda size: size.name
)
def test_kit_keeps_every_qr_in_reading_order_and_includes_instructions(tmp_path, size):
    inputs = inputs_for(tmp_path, "forge", "kit", size=size)
    frames = tuple(replace(inputs.frames[0], index=i, total=19) for i in range(19))
    inputs = replace(inputs, frames=frames, qr_payloads=tuple(f"kit-{i:02d}" for i in range(19)))
    result = render_frames_to_pdf(inputs)
    assert result.document_summary.physical_qr_payload_indexes == tuple(range(19))
    validate_rendered_pdf_document(
        inputs=inputs,
        result=result,
        document_label="kit",
        expected_text=("HOW TO REBUILD THE RECOVERY KIT", "TROUBLESHOOTING"),
    )


@pytest.mark.parametrize(
    "size", (LAID_OUT_PAPERS[0], LAID_OUT_PAPERS[-1]), ids=lambda size: size.name
)
def test_inventory_wraps_long_rows_and_paginates_without_loss(tmp_path, size):
    inputs = inputs_for(tmp_path, "forge", "kit_index", size=size)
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
    inputs = inputs_for(tmp_path, "forge", "kit_index")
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
    with pytest.raises(ValueError, match=refusal):
        plan_document(build_document_surface(inputs), inputs)


def test_templates_contain_no_python_implementation():
    for definition in list_design_definitions().values():
        assert not tuple(definition.directory.rglob("*.py"))
        assert load_design_style(definition.directory).template


def test_output_with_explicit_timestamp_is_deterministic(tmp_path):
    inputs = inputs_for(tmp_path, "forge", "shard")
    render_frames_to_pdf(inputs)
    first = inputs.output_path.read_bytes()
    render_frames_to_pdf(inputs)
    assert inputs.output_path.read_bytes() == first
