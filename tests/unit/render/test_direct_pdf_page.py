"""Plan page geometry before painting any of its components."""

from dataclasses import replace
from functools import partial

import pytest

from ethernity.render.direct_pdf.components import ImageBox, Line, Panel, Rule, TextBox
from ethernity.render.direct_pdf.page import (
    ComponentGroup,
    LayoutRegion,
    SeparationConstraint,
    build_page_plan,
)
from ethernity.render.direct_pdf.surface import FpdfSurface
from ethernity.render.direct_pdf.types import PdfColor, PdfRect, TextStyle

BLACK = PdfColor(0, 0, 0)
page = partial(build_page_plan, page_number=1, rect=PdfRect(0, 0, 80, 80))


@pytest.fixture
def surface():
    return FpdfSurface(page_width_mm=80, page_height_mm=80)


def test_component_ids_are_unique_and_preserve_paint_order(surface):
    panel = Panel("panel", stroke=BLACK).plan(surface, PdfRect(5, 5, 40, 30))
    rule = Rule("rule", color=BLACK).plan(surface, PdfRect(5, 40, 40, 0.4))
    layout = page(plans=(panel, rule)).layout
    assert layout.component_ids == ("panel", "rule")
    assert layout.overflow_component_ids == ()
    assert not layout.overflow
    with pytest.raises(ValueError, match="duplicate component id"):
        page(plans=(panel, panel))


def test_each_box_fits_the_page_and_its_ink_fits_the_box(surface):
    outside = Panel("outside", stroke=BLACK).plan(surface, PdfRect(70, 70, 20, 20))
    with pytest.raises(ValueError, match="component outside page bounds: outside"):
        page(plans=(outside,))

    text = TextBox("bad-text", "x", TextStyle("Courier", 10)).plan(surface, PdfRect(10, 10, 20, 20))
    extra_ink = replace(text.layout, used_rect=PdfRect(10, 10, 24, 10))
    with pytest.raises(ValueError, match="component used rect outside assigned bounds: bad-text"):
        page(plans=(replace(text, layout=extra_ink),))


@pytest.mark.parametrize(
    "gap,minimum,error",
    [
        (0, 0, None),
        (2, 2, None),
        (-1, 0, "rectangles overlap"),
        (2, 2.1, r"required 2\.100 mm, measured 2\.000 mm"),
    ],
)
def test_column_gutter_accepts_its_exact_minimum(surface, gap, minimum, error):
    left = Panel("left", stroke=BLACK).plan(surface, PdfRect(5, 5, 20, 20))
    right = Panel("right", stroke=BLACK).plan(surface, PdfRect(25 + gap, 5, 20, 20))
    gutter = SeparationConstraint(
        "column-gutter",
        ComponentGroup("left-column", ("left",)),
        ComponentGroup("right-column", ("right",)),
        minimum,
    )
    if error:
        with pytest.raises(
            ValueError, match=f"layout separation constraint 'column-gutter' violated:.*{error}"
        ):
            page(plans=(left, right), separation_constraints=(gutter,))
        return
    planned = page(plans=(left, right), separation_constraints=(gutter,))
    (measurement,) = planned.layout.separation_constraints
    assert measurement.satisfied
    assert measurement.measured_clearance_mm == minimum
    assert measurement.checked_pair_count == 1


def test_separation_targets_are_unique_and_present(surface):
    with pytest.raises(ValueError, match="duplicate component id in component group: qr"):
        ComponentGroup("qr-grid", ("qr", "qr"))
    qr = Panel("qr", stroke=BLACK).plan(surface, PdfRect(5, 5, 20, 20))
    footer = LayoutRegion("footer-zone", PdfRect(5, 60, 70, 10))
    grid = ComponentGroup("qr-grid", ("qr", "missing-qr"))
    with pytest.raises(
        ValueError,
        match="constraint 'qr-footer' group 'qr-grid' references missing component id: missing-qr",
    ):
        page(plans=(qr,), separation_constraints=(SeparationConstraint("qr-footer", grid, footer),))
    header = LayoutRegion("header-zone", PdfRect(0, 0, 80, 10))
    content = LayoutRegion("content-zone", PdfRect(0, 15, 80, 40))
    zones = tuple(
        SeparationConstraint("safe-zones", region, footer) for region in (header, content)
    )
    with pytest.raises(
        ValueError, match="duplicate separation constraint id in page plan: safe-zones"
    ):
        page(plans=(), separation_constraints=zones)


def test_a_code_on_the_page_cannot_cover_a_reserved_footer():
    surface = FpdfSurface(page_width_mm=210, page_height_mm=297)
    qr = Panel("qr-last-row", stroke=BLACK).plan(surface, PdfRect(17, 220, 55, 60))
    sheet = partial(build_page_plan, page_number=2, rect=PdfRect(0, 0, 210, 297), plans=(qr,))
    assert not sheet().layout.overflow
    keep_clear = SeparationConstraint(
        "qr-footer",
        ComponentGroup("qr-grid", ("qr-last-row",)),
        LayoutRegion("footer-zone", PdfRect(14, 263, 182, 20)),
        3.5,
    )
    with pytest.raises(
        ValueError,
        match="constraint 'qr-footer' violated: component 'qr-last-row'.*"
        "region 'footer-zone'.*rectangles overlap",
    ):
        sheet(separation_constraints=(keep_clear,))


def test_shapes_require_visible_content():
    with pytest.raises(ValueError, match="stroke or fill is required"):
        Panel("empty-panel")
    with pytest.raises(ValueError, match="image must be non-empty"):
        ImageBox("qr", b"")


def test_empty_or_impossible_shapes_are_rejected_at_layout(surface):
    rounded = Panel("rounded-panel", stroke=BLACK, corner_radius_mm=6)
    with pytest.raises(ValueError, match="rounded-panel corner radius is too large"):
        rounded.plan(surface, PdfRect(10, 12, 20, 10))
    with pytest.raises(ValueError, match="divider height must be positive"):
        Rule("divider", BLACK).plan(surface, PdfRect(0, 0, 20, 0))
    with pytest.raises(ValueError, match="empty-line line must have non-zero length"):
        Line("empty-line", BLACK).plan(
            surface, start_x_mm=10, start_y_mm=12, end_x_mm=10, end_y_mm=12
        )
