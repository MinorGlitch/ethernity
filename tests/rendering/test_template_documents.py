"""Template documents preserve their printed content and geometry."""

from __future__ import annotations

import json
import shutil
from dataclasses import replace

import pytest

from ethernity.formats.extension_mode import UpdateMode
from ethernity.render.backend_dispatch import plan_document_summary, render_frames_to_pdf
from ethernity.render.design_style import load_design_style
from ethernity.render.designs import list_design_definitions
from ethernity.render.direct_pdf.document import build_document_surface
from ethernity.render.direct_pdf.engine import plan_document
from ethernity.render.recovery_meta import build_recovery_meta
from ethernity.render.template import Template
from ethernity.render.types import DocumentOrigin, ShardPosition
from ethernity.render.validation import validate_rendered_pdf_document
from tests.support.template_samples import SIZES, inputs_for

pytestmark = pytest.mark.usefixtures("reuse_qr_images")

ROUTES = tuple(
    (design.name, kind)
    for design in list_design_definitions().values()
    for kind in sorted(design.documents)
)


@pytest.mark.parametrize("design,kind", ROUTES)
@pytest.mark.parametrize("size", SIZES, ids=lambda size: size.name)
def test_every_template_document_and_geometry_preserves_content(tmp_path, design, kind, size):
    inputs = inputs_for(tmp_path, design, kind, size=size)
    result = render_frames_to_pdf(inputs)
    validate_rendered_pdf_document(
        inputs=inputs, result=result, document_label=f"{design}/{kind}/{size.name}"
    )
    assert plan_document_summary(inputs) == result.document_summary


@pytest.mark.parametrize("design", tuple(list_design_definitions()))
@pytest.mark.parametrize("size", (*SIZES[:2], SIZES[-1]), ids=lambda size: size.name)
@pytest.mark.parametrize("kind", ("main", "recovery"))
@pytest.mark.parametrize("origin", ("rebuilt_backup", "extension"))
def test_long_titles_and_update_notes_fit_on_every_page(tmp_path, design, size, kind, origin):
    inputs = inputs_for(tmp_path, design, kind, size=size, phrase=None)
    frame = inputs.frames[0]
    if kind == "main":
        inputs = replace(
            inputs, frames=tuple(replace(frame, index=index, total=14) for index in range(14))
        )
    extension = origin == "extension"
    result = render_frames_to_pdf(
        inputs := replace(
            inputs,
            origin=DocumentOrigin(
                kind=origin,
                extension_index=2 if extension else None,
                update_mode=UpdateMode.CUMULATIVE if extension else None,
                root_doc_id="11" * 8 if extension else None,
            ),
        )
    )
    if kind == "main":
        assert result.document_summary.page_count > 1
    validate_rendered_pdf_document(
        inputs=inputs, result=result, document_label=f"{design}/{kind}/{origin}/{size.name}"
    )


@pytest.mark.parametrize("design", tuple(list_design_definitions()))
@pytest.mark.parametrize("size", (*SIZES[:2], SIZES[-1]), ids=lambda size: size.name)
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


@pytest.mark.parametrize("design", tuple(list_design_definitions()))
@pytest.mark.parametrize("size", (*SIZES[:2], SIZES[-1]), ids=lambda size: size.name)
@pytest.mark.parametrize("kind", ("shard", "signing_key_shard"))
@pytest.mark.parametrize("threshold, total", ((1, 3), (2, 3), (255, 255)))
def test_replacement_shard_warnings_fit(tmp_path, design, size, kind, threshold, total):
    inputs = replace(
        inputs_for(tmp_path, design, kind, size=size, payload_size=120),
        origin=DocumentOrigin(kind="replacement_recovery"),
        shard=ShardPosition(index=total, total=total, threshold=threshold),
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


@pytest.mark.parametrize("size", (SIZES[0], SIZES[-1]), ids=lambda size: size.name)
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


@pytest.mark.parametrize("size", (SIZES[0], SIZES[-1]), ids=lambda size: size.name)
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


@pytest.mark.parametrize(
    "change",
    (
        {"page": {"margin_mm": float("nan")}},
        {"main": {"columns": 0}},
        {"palette": {"paper": "blue"}},
        {"typography": {"mono_pt": 2}},
        {"page": {"header": "forge"}},
        {"unknown": True},
    ),
)
def test_invalid_templates_fail_before_drawing(change):
    with pytest.raises(ValueError):
        Template.model_validate(change)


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
