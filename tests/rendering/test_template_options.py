"""Template settings that no built-in design uses keep working for external designs."""

from __future__ import annotations

import pytest

from ethernity.render.backend_dispatch import render_frames_to_pdf
from ethernity.render.direct_pdf.components import ImageBoxPlan, LinePlan
from ethernity.render.errors import RenderValidationError
from ethernity.render.validation import validate_rendered_pdf_document
from tests.support.documents import changed_design, document, lay_out_document

pytestmark = pytest.mark.usefixtures("reuse_qr_images")


def _components(result, page_number):
    return result.layout_report.pages[page_number - 1].components


def _body_stack(document):
    body = next(e for e in document["first"]["elements"] if e["key"] == "body")
    return body["stack"]


def test_recovery_page_without_a_metadata_block_prints_its_fallback(tmp_path, monkeypatch):
    def leave_out_metadata(document):
        body = _body_stack(document)
        body["children"] = body["children"][1:]
        body["padding"] = (17.1, 0, 0, 0)

    changed_design(monkeypatch, "ledger", "recovery", leave_out_metadata)
    inputs = document(tmp_path, "ledger", "recovery")

    result = render_frames_to_pdf(inputs)

    assert result.fallback_summary.fully_consumed
    assert not [c for c in _components(result, 1) if "-meta-" in c.component_id]
    assert [c for c in _components(result, 1) if "-fallback-" in c.component_id]
    # Readback must get through the fallback text and refuse the missing recovery details.
    with pytest.raises(RenderValidationError, match="missing or has an incorrect recovery quorum"):
        validate_rendered_pdf_document(inputs=inputs, result=result, document_label="no metadata")


def test_repeated_metadata_leaves_out_a_passphrase_that_has_its_own_pages(tmp_path, monkeypatch):
    def repeat_first_page(document):
        document["continuation"] = None
        (fields,) = _body_stack(document)["children"][0]["stack"]["children"]
        (value,) = fields["stack"]["children"][-1]["stack"]["children"]
        value["text"] = "{generator_upper}"

    changed_design(monkeypatch, "ledger", "recovery", repeat_first_page)

    def later_page_roles(phrase):
        inputs = document(tmp_path, "ledger", "recovery", payload_size=2000, phrase=phrase)
        result = render_frames_to_pdf(inputs)
        validate_rendered_pdf_document(
            inputs=inputs, result=result, document_label="repeated", expected_text=("ETHERNITY",)
        )
        later = _components(result, 2)
        (generator,) = (c for c in later if c.component_id.endswith("-meta-value-4"))
        assert generator.text_lines[0].text.startswith("ETHERNITY")
        return {
            c.text_metadata.role
            for c in later
            if "-meta-" in c.component_id and c.text_metadata is not None
        }

    others = {"recovery_quorum", "recovery_signing_public_key"}
    assert later_page_roles("alpha bravo charlie") == {*others, "recovery_passphrase"}
    assert later_page_roles(" ".join(f"word{n}" for n in range(100))) == others


def test_line_in_a_centered_qr_group_keeps_its_place_beside_the_image(tmp_path, monkeypatch):
    positions = []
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

        changed_design(monkeypatch, "ledger", "shard", add_line)
        inputs = document(tmp_path, "ledger", "shard")
        plan = lay_out_document(inputs).plan
        line = next(p for p in plan.page_plans[0].plans if isinstance(p, LinePlan))
        image = next(p for p in plan.page_plans[0].plans if isinstance(p, ImageBoxPlan))
        assert line.start_x_mm - image.rect.x_mm == pytest.approx(18)
        assert line.start_y_mm - image.rect.y_mm == pytest.approx(5)
        positions.append((image.rect.x_mm, image.rect.y_mm))
    first, second = positions
    assert first[0] == pytest.approx(second[0])
    assert first[1] != second[1]
