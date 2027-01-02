# Copyright (C) 2026 Alex Stoyanov
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License along with this program.
# If not, see <https://www.gnu.org/licenses/>.

import json

import pytest

from ethernity.page_sizes import PAPER_SIZES
from ethernity.render.designs import (
    PageGeometrySupport,
    list_design_definitions,
    load_design_definition,
    supported_paper_size_names,
)
from tests.support.samples import A4, A5, LETTER


def test_builtin_designs_advertise_their_documents_and_papers():
    designs = list_design_definitions()
    assert set(designs) == {"archive", "forge", "ledger", "maritime", "sentinel"}
    for name, design in designs.items():
        expected = {"kit", "main", "recovery", "shard", "signing_key_shard"}
        if name in ("forge", "sentinel"):
            expected.add("kit_index")
        assert design.name == name
        assert set(design.documents) == expected, name
        assert supported_paper_size_names(name) == ("A4", "LETTER", "A5"), name


def _load(directory, kinds, *, width=190, **changes):
    dimensions = {"minimum_width_mm": width, "minimum_height_mm": 260}
    payload = {
        "schema_version": 2,
        "name": "Custom",
        "style": "style.json",
        "documents": kinds,
        "page_support": {kind: dimensions for kind in kinds},
        **changes,
    }
    (directory / "style.json").write_text("{}")
    (directory / "design.json").write_text(json.dumps(payload))
    return load_design_definition(directory)


def test_custom_design_normalizes_names_and_enforces_physical_dimensions(tmp_path):
    definition = _load(tmp_path, ["MAIN", "recovery"])
    assert definition.name == "custom"
    assert definition.style_path == (tmp_path / "style.json").resolve()
    assert definition.documents == {"main", "recovery"}
    assert definition.supports_doc_type("MAIN")
    support = definition.page_support_for("MAIN")
    assert (support.minimum_width_mm, support.minimum_height_mm) == (190, 260)
    assert definition.supports_page_size("main", A4)
    assert not definition.supports_page_size("main", A5)
    with pytest.raises(ValueError, match="outside the supported dimensions"):
        definition.require_page_size("main", A5)


def test_each_dimension_is_an_inclusive_lower_bound():
    # Letter is shorter than A4, and A4 is narrower than Letter.
    for smallest in (A4, LETTER):
        support = PageGeometrySupport(smallest.width_mm, smallest.height_mm)
        assert [name for name, paper in PAPER_SIZES.items() if support.supports(paper)] == [
            smallest.name
        ]


def test_custom_design_requires_known_settings_and_sizes_for_every_document(tmp_path):
    with pytest.raises(ValueError, match="unknown design definition key"):
        _load(tmp_path, ["main"], extra=True)
    with pytest.raises(ValueError, match="unknown document type 'poster'"):
        _load(tmp_path, ["poster"])
    with pytest.raises(ValueError, match="page_support must match.*missing=recovery"):
        _load(tmp_path, ["main"], documents=["main", "recovery"])
    with pytest.raises(ValueError, match="page_support"):
        _load(tmp_path, ["main"], width=0)
