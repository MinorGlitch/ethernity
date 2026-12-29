"""Template settings that no built-in design uses keep working for external designs."""

from __future__ import annotations

import json

import pytest
from pypdf import PdfReader

from ethernity.render.backend_dispatch import render_frames_to_pdf
from ethernity.render.design_style import load_page_template
from ethernity.render.direct_pdf import engine
from ethernity.render.direct_pdf.components import ImageBoxPlan, LinePlan
from ethernity.render.direct_pdf.document import build_document_surface
from ethernity.render.direct_pdf.surface import FpdfSurface
from ethernity.render.direct_pdf.types import PdfColor, PdfRect
from ethernity.render.template import Template
from ethernity.render.validation import validate_rendered_pdf_document
from tests.support.documents import inputs_for
from tests.support.samples import A4

pytestmark = pytest.mark.usefixtures("reuse_qr_images")

LINE, FILL = PdfColor(1, 2, 3), PdfColor(4, 5, 6)


@pytest.fixture
def use_ledger(monkeypatch):
    """Render Ledger with one document layout changed the way an external template may."""

    def apply(kind, change):
        data = load_page_template("ledger", A4).model_dump()
        data["documents"][kind] = document = data["documents"][
            data["documents"][kind].get("use", kind)
        ]
        change(document)
        template = Template.model_validate_json(json.dumps(data))
        monkeypatch.setattr(engine, "load_page_template", lambda *_: template)

    return apply


def _components(result, page_number):
    return result.layout_report.pages[page_number - 1].components


def _body(document):
    """Return the children of the stack that lays out the first recovery page."""
    body = next(e for e in document["first"]["elements"] if e["key"] == "body")
    return body["stack"]["children"]


def test_recovery_page_without_a_metadata_block_prints_its_fallback(tmp_path, use_ledger):
    def leave_out_metadata(document):
        body = next(e for e in document["first"]["elements"] if e["key"] == "body")
        room = {"key": "room", "kind": "panel", "height": 17.1, "fill": "#ffffff"}
        body["stack"]["children"] = (room, *_body(document)[1:])

    use_ledger("recovery", leave_out_metadata)
    inputs = inputs_for(tmp_path, "ledger", "recovery")

    result = render_frames_to_pdf(inputs)

    assert result.fallback_summary.fully_consumed
    assert not [c for c in _components(result, 1) if "-meta-" in c.component_id]
    assert [c for c in _components(result, 1) if "-fallback-" in c.component_id]


def test_repeated_metadata_leaves_out_a_passphrase_that_has_its_own_pages(tmp_path, use_ledger):
    def repeat_first_page(document):
        document["continuation"] = None

    use_ledger("recovery", repeat_first_page)

    def later_page_roles(phrase):
        inputs = inputs_for(tmp_path, "ledger", "recovery", payload_size=8000, phrase=phrase)
        result = render_frames_to_pdf(inputs)
        validate_rendered_pdf_document(inputs=inputs, result=result, document_label="repeated")
        return {
            c.text_metadata.role
            for c in _components(result, 2)
            if "-meta-" in c.component_id and c.text_metadata is not None
        }

    others = {"recovery_quorum", "recovery_signing_public_key"}
    assert later_page_roles("alpha bravo charlie") == {*others, "recovery_passphrase"}
    assert later_page_roles(" ".join(f"word{n}" for n in range(700))) == others


def test_line_in_a_centered_qr_group_keeps_its_place_beside_the_image(tmp_path, use_ledger):
    offsets = []
    for area_top in (53, 70):

        def add_line(document, area_top=area_top):
            sheet = next(e for e in document["first"]["elements"] if e["key"] == "sheet")
            x, _, width, height = sheet["box"]
            sheet["box"] = (x, area_top, width, height - (area_top - 53))
            area = sheet["stack"]["children"][0]
            image = {"key": "image", "kind": "image", "box": (2, 2, 60, 60), "qr_slot": 0}
            line = {"key": "qr-mark", "kind": "line", "line": (20, 7, 30, 7)}
            mark = {"direction": "layers", "children": (image, line)}
            area["stack"]["children"] = (
                {"key": "qr", "kind": "stack", "width": 64, "height": 64, "stack": mark},
            )

        use_ledger("shard", add_line)
        inputs = inputs_for(tmp_path, "ledger", "shard")
        plan = engine.plan_document(build_document_surface(inputs), inputs)
        line = next(p for p in plan.page_plans[0].plans if isinstance(p, LinePlan))
        image = next(p for p in plan.page_plans[0].plans if isinstance(p, ImageBoxPlan))
        offsets.append((image.rect.y_mm, line.start_y_mm - image.rect.y_mm, line.start_x_mm))
    first, second = offsets
    assert first[0] != second[0]
    assert first[1:] == pytest.approx(second[1:])


def test_metadata_field_prints_another_value_of_the_document_in_capitals(tmp_path, use_ledger):
    def change(document):
        (fields,) = _body(document)[0]["stack"]["children"]
        (value,) = fields["stack"]["children"][-1]["stack"]["children"]
        value["text"] = "{generator_upper}"

    use_ledger("recovery", change)
    result = render_frames_to_pdf(inputs_for(tmp_path, "ledger", "recovery"))

    texts = [
        line.text
        for component in _components(result, 1)
        if "-meta-value-" in component.component_id
        for line in component.text_lines
    ]
    assert any(text.startswith("ETHERNITY") for text in texts)


@pytest.mark.parametrize(
    ("shape", "stroke", "fill", "operator"),
    (
        pytest.param("rect", LINE, None, b"S", id="rect-line"),
        pytest.param("rect", None, FILL, b"f", id="rect-fill"),
        pytest.param("rect", LINE, FILL, b"B", id="rect-both"),
        pytest.param("rounded", LINE, None, b"S", id="rounded-line"),
        pytest.param("rounded", None, FILL, b"f", id="rounded-fill"),
        pytest.param("ellipse", None, FILL, b"f", id="ellipse-fill"),
    ),
)
def test_shapes_paint_only_the_colors_they_are_given(tmp_path, shape, stroke, fill, operator):
    surface = FpdfSurface(page_width_mm=80, page_height_mm=60)
    surface.add_page()
    rect = PdfRect(10, 10, 20, 12)
    if shape == "rounded":
        surface.draw_rounded_rect(rect, corner_radius_mm=2, stroke=stroke, fill=fill)
    elif shape == "ellipse":
        surface.draw_ellipse(rect, stroke=stroke, fill=fill)
    else:
        surface.draw_rect(rect, stroke=stroke, fill=fill)
    path = tmp_path / "shape.pdf"
    surface.output(path)

    content = PdfReader(path).pages[0].get_contents().get_data()

    assert content.split()[-1] == operator
    assert (b" c\n" in content) == (shape != "rect")
    assert (b" RG" in content) == (stroke is not None)
    assert (b" rg" in content) == (fill is not None)
