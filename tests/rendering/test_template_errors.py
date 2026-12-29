"""A mistake in a template is reported with its file, its setting and the key of the element."""

from __future__ import annotations

import json

import pytest

from ethernity.render.design_style import load_design_style, load_page_template
from tests.support.documents import QR, plan_elements
from tests.support.samples import A5

TITLE = {"key": "title", "kind": "text", "box": [10, 10, 50, 8], "text": "x", "style": "body"}


def _write(directory, elements, **style):
    template = {
        "styles": {"body": {"family": "Helvetica", "size_pt": 10, "color": "#123456"}},
        "documents": {"main": {"first": {"elements": elements}}},
    }
    (directory / "style.json").write_text(
        json.dumps({"name": "custom", "template": template, **style})
    )


@pytest.mark.parametrize(
    ("change", "setting"),
    (
        ({"dashes": 3}, "dashes"),
        ({"box": [10, 10, float("inf"), 8]}, "box.2"),
        ({"fill": "red"}, "fill"),
        ({"style": "missing"}, "unknown text style: missing"),
    ),
)
def test_template_error_names_the_element(tmp_path, change, setting):
    _write(tmp_path, [TITLE, {**TITLE, "key": "notes", **change}])

    with pytest.raises(ValueError) as caught:
        load_design_style(tmp_path)

    message = str(caught.value)
    assert str(tmp_path / "style.json") in message
    assert setting in message
    assert "element 'notes'" in message
    assert "title" not in message


def test_component_library_error_names_the_file_and_the_element(tmp_path):
    _write(tmp_path, [TITLE], component_sources=["cards.json"])
    card = {**TITLE, "key": "card-title", "radius": -1}
    (tmp_path / "cards.json").write_text(json.dumps({"components": {"card": [card]}}))

    with pytest.raises(ValueError, match=r"cards\.json.*radius \(element 'card-title'\)"):
        load_design_style(tmp_path)


def test_compact_layout_error_names_the_file_and_the_element(tmp_path):
    compact = {"source": "small.json", "below_width_mm": 200, "below_height_mm": 279}
    _write(tmp_path, [TITLE], compact_layout={**compact, "styles": {}})
    page = {"elements": [{**TITLE, "key": "small-title", "min_size": 2}]}
    (tmp_path / "small.json").write_text(json.dumps({"documents": {"main": {"first": page}}}))

    with pytest.raises(ValueError, match=r"small\.json.*min_size \(element 'small-title'\)"):
        load_page_template(tmp_path, A5)


@pytest.mark.parametrize(
    "content",
    (
        {"text": "Sheet {sheet_number}"},
        {"text": "Sheet {sheet_number}", "angle": 90},
        {"text": "{sheet_number}", "arc": {"center": [25, 4], "radius": 20}},
        {"text": "", "runs": [{"text": "Sheet "}, {"text": "{sheet_number:02d}"}]},
    ),
    ids=("plain", "turned", "arc", "runs"),
)
def test_text_without_a_value_in_the_document_names_the_element_and_the_binding(tmp_path, content):
    with pytest.raises(ValueError, match=r"p1-title: this document has no \{sheet_number\}"):
        plan_elements(tmp_path, {**TITLE, **content}, QR)


BINDINGS_THAT_CANNOT_BE_PRINTED = (
    "{doc_id",
    "{}",
    "{doc_id:02d}",
    "{doc_id!z}",
    "{doc_id.missing}",
    "{doc_id[999]}",
    "{shard_index[0]}",
)


@pytest.mark.parametrize(
    ("form", "binding"),
    (
        *(("plain", binding) for binding in BINDINGS_THAT_CANNOT_BE_PRINTED),
        *((form, "{doc_id") for form in ("turned", "arc", "runs")),
    ),
)
def test_malformed_binding_names_the_element_and_its_text(tmp_path, form, binding):
    content = {
        "plain": {"text": binding},
        "turned": {"text": binding, "angle": 90},
        "arc": {"text": binding, "arc": {"center": [25, 4], "radius": 20}},
        "runs": {"text": "", "runs": [{"text": "No. "}, {"text": binding}]},
    }[form]
    with pytest.raises(ValueError) as caught:
        plan_elements(tmp_path, {**TITLE, **content}, QR)
    where = "design 'external', document 'main', paper A4 (210 x 297 mm)"
    assert str(caught.value).startswith(f"{where}: p1-title: cannot print {binding!r}: ")
