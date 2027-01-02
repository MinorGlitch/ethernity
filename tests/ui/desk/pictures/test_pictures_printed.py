"""The terminal must show the right document and leave its codes and warnings legible."""

from __future__ import annotations

from dataclasses import replace
from itertools import combinations

import pytest
import zxingcpp
from PIL import Image, ImageColor

from ethernity.app.desk.pictures.canvas import Canvas
from ethernity.app.desk.pictures.page import PageDrawing
from ethernity.app.desk.printing.page_sketch import PageSketch, PrintedDocument, page_sketch
from ethernity.jobs.shared.documents import DocumentKind
from ethernity.render.types import ShardPosition
from tests.support.cells import PAGE_LOOK, WARNING, Drawing, read_drawing
from tests.support.samples import DESIGNS

SHEET = ShardPosition(index=1, total=3, threshold=2)


def _canvas(page: PageSketch, width: int) -> Canvas:
    return Canvas(width, round(width * page.height_mm / page.width_mm / 2), PAGE_LOOK.ground)


def paint(page: PageSketch, width: int, kind: DocumentKind, *, passphrase: bool = False) -> Drawing:
    canvas = _canvas(page, width)
    codes = PageDrawing(canvas, canvas.area, 0, PAGE_LOOK).draw(
        page,
        "NAME",
        0,
        kind=kind,
        number=("PAGE 1 / 1",),
        passphrase=WARNING if passphrase else None,
    )
    picture = read_drawing(canvas.strips())
    assert picture.letters[-1].strip() == "PAGE 1 / 1"
    assert len(codes) == len(page.codes)
    assert all(not a.overlaps(b) for a, b in combinations(codes, 2))
    for code in codes:
        assert canvas.area.contains_region(code)
        colours = {
            c for row in picture.halves[code.y : code.bottom] for c in row[code.x : code.right]
        }
        assert len(colours) > 1, "a code cannot be a blank square"
        for line in picture.letters[code.y // 2 : (code.bottom + 1) // 2]:
            assert not line[code.x : code.right].strip()
    return picture


@pytest.mark.parametrize(
    "design,paper,kind,width,title,count",
    [
        ("archive", "A4", "backup", 22, "MAIN DOCUMENT", 12),
        ("sentinel", "Letter", "backup", 40, "MAIN DOCUMENT", 4),
        ("maritime", "A5", "backup", 26, "MAIN DOCUMENT", 4),
        ("forge", "A4", "guide", 60, "RECOVERY DOCUMENT", 0),
        ("forge", "Letter", "inventory", 40, "RECOVERY KIT INDEX", 0),
        ("archive", "A4", "sheet", 25, "REPLACEMENT SHARD", 1),
    ],
)
def test_printed_preview(
    design: str, paper: str, kind: DocumentKind, width: int, title: str, count: int
) -> None:
    document = (
        PrintedDocument("sheet", "replace_recovery_docs", sheet=SHEET)
        if kind == "sheet"
        else PrintedDocument(kind, "backup")
    )
    page = page_sketch(design, paper, document, 1, 1)
    picture = paint(page, width, kind)
    assert page.marks and page.paper
    assert len(page.codes) == count
    assert [s.strip() for s in picture.letters[:-1] if s.strip()] == [title]
    if not count:
        assert any(
            c != page.paper for row in picture.halves[len(picture.letters) : -4] for c in row[2:-2]
        )


@pytest.mark.parametrize("beside,limit", [(False, 22), (True, 40)])
def test_detail_needs_both_width_and_marks(beside: bool, limit: int) -> None:
    page = page_sketch("sentinel", "A4", PrintedDocument("backup", "backup"), 1, 1)
    plain = replace(page, marks=())
    for width in (limit - 1, limit):
        canvases = []
        for shown in (page, plain, replace(plain, title_at=(0.4, 0.4))):
            canvas = _canvas(page, width)
            PageDrawing(canvas, canvas.area, 0, PAGE_LOOK, beside=beside).draw(shown, "MAIN", 0)
            canvases.append(canvas.lines())
        printed, simple, moved = canvases
        assert simple == moved
        assert (printed != simple) == (width >= limit)


@pytest.mark.parametrize("design", DESIGNS)
def test_a_printed_sheet_shows_the_place_of_the_passphrase_and_its_number(design: str) -> None:
    page = page_sketch(design, "A4", PrintedDocument("sheet", "backup", sheet=SHEET), 1, 1)
    picture = paint(page, 22, "sheet", passphrase=True)
    (line,) = [y for y, words in enumerate(picture.letters) if "PASSPHRASE" in words]
    warning = WARNING.ground.hex.lower()
    assert warning in picture.halves[2 * line]
    assert warning not in picture.halves[-1]
    assert warning not in paint(page, 22, "sheet").colours()


def test_the_largest_sheet_preview_does_not_scan_as_a_real_shard() -> None:
    sheet = PrintedDocument("sheet", "backup", sheet=SHEET)
    picture = paint(page_sketch("sentinel", "A4", sheet, 1, 1), 110, "sheet")
    image = Image.new("RGB", (110, len(picture.halves)))
    image.putdata([ImageColor.getrgb(c) for row in picture.halves for c in row])
    expanded = image.resize((4 * image.width, 4 * image.height), Image.Resampling.NEAREST)
    assert not zxingcpp.read_barcodes(expanded)
