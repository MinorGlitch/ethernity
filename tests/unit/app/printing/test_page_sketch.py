"""Preview page selection, instructions and fallback behavior."""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from itertools import product
from pathlib import Path

import pytest

from ethernity.app.desk.printing.page_sketch import PageSketch, PrintedDocument, page_sketch
from ethernity.app.desk.task_types import TaskKey
from ethernity.jobs.shared.documents import DocumentKind
from ethernity.render.designs import list_design_definitions
from ethernity.render.types import DocumentOrigin, ShardPosition
from tests.support.samples import PAPER_NAMES

pytestmark = pytest.mark.slow

SHEET = ShardPosition(index=1, total=3, threshold=2)
DESIGNS = list_design_definitions()


def test_kit_finishes_with_instructions_instead_of_codes() -> None:
    kit = PrintedDocument("kit", "kit")
    before, last = (page_sketch("ledger", "A4", kit, number, 6) for number in (5, 6))

    assert before.codes and not last.codes
    assert last.title == "RECOVERY KIT"
    assert (last.paper, last.ink) == (before.paper, before.ink)


@pytest.mark.parametrize(
    "design,paper,expected", [("archive", "A4", 1), ("forge", "A4", 2), ("forge", "A5", 1)]
)
def test_guide_shows_the_columns_of_text_to_type(design: str, paper: str, expected: int) -> None:
    for number in (1, 2):
        sketch = page_sketch(design, paper, PrintedDocument("guide"), number)
        # The transcription block spans many lines, unlike the nearby labels.
        columns = [
            m for m in sketch.marks if m.kind == "words" and m.line > 0 and m.height > m.line * 4
        ]
        assert len(columns) == expected
        assert all(m.y + m.height <= 1 for m in columns)
        if expected == 2:
            assert columns[0].x + columns[0].width <= columns[1].x


def test_a_page_that_is_not_full_has_only_the_codes_that_are_left(
    subtests: pytest.Subtests,
) -> None:
    for design in DESIGNS:
        with subtests.test(design):
            _check_codes_that_are_left(design)


def _check_codes_that_are_left(design: str) -> None:
    document = PrintedDocument("backup")
    first = len(page_sketch(design, "A4", document).codes)
    later = page_sketch(design, "A4", document, 2).codes

    document = PrintedDocument("backup", codes=first + len(later) + 2)

    assert len(page_sketch(design, "A4", document, 1).codes) == first
    assert page_sketch(design, "A4", document, 2).codes == later
    left = page_sketch(design, "A4", document, 3).codes
    # Some designs spread the codes of a row that is not full, and some put them in the middle.
    assert len(left) == 2
    assert {(code.y, code.width, code.height) for code in left} == {
        (code.y, code.width, code.height) for code in later[:2]
    }


def test_a_document_has_the_title_of_the_task_that_prints_it(subtests: pytest.Subtests) -> None:
    titles: tuple[tuple[DocumentKind, TaskKey, str], ...] = (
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
    )

    for kind, task, title in titles:
        with subtests.test(f"{kind} of {task}"):
            sheet = SHEET if kind in ("sheet", "signing_sheet") else None
            sketch = page_sketch("sentinel", "A4", PrintedDocument(kind, task, sheet=sheet))
            assert sketch.title == title


def test_a_kit_never_comes_from_a_backup() -> None:
    assert PrintedDocument("kit").origin == DocumentOrigin(kind="recovery_kit")
    assert PrintedDocument("kit", "kit").origin == DocumentOrigin(kind="recovery_kit")


def test_a_design_prints_its_second_line_only_where_it_wants_to() -> None:
    update = PrintedDocument("backup", "add_files", update_number=3, backup_id="8d44f129")

    assert page_sketch("maritime", "A4", PrintedDocument("backup")).subtitle_ink is None
    assert page_sketch("maritime", "A4", update).subtitle_ink == "#0c2230"


def test_an_update_has_no_second_line_until_its_number_and_backup_are_known(
    subtests: pytest.Subtests,
) -> None:
    updates = {
        "nothing known": PrintedDocument("backup", "add_files"),
        "number known": PrintedDocument("backup", "add_files", update_number=3),
        "backup known": PrintedDocument("backup", "add_files", backup_id="8d44f129"),
    }

    for known, update in updates.items():
        with subtests.test(known):
            sketch = page_sketch("sentinel", "A4", update)
            assert (sketch.title, sketch.subtitle_ink) == ("UPDATE DOCUMENT", None)


def test_a_shard_and_nothing_else_has_a_place_among_the_shards(subtests: pytest.Subtests) -> None:
    refused: tuple[tuple[DocumentKind, ShardPosition | None], ...] = (
        ("sheet", None),
        ("signing_sheet", None),
        ("backup", SHEET),
    )

    for kind, place in refused:
        with subtests.test(kind), pytest.raises(ValueError, match="sheet"):
            PrintedDocument(kind, sheet=place)


def test_a_page_count_that_nobody_knows_stays_unknown() -> None:
    document = PrintedDocument("guide")

    unknown = page_sketch("sentinel", "A4", document)
    known = page_sketch("sentinel", "A4", document, 21, 54)

    assert (unknown.page_number, unknown.page_count) == (1, None)
    assert (known.page_number, known.page_count) == (21, 54)


def test_a_page_that_does_not_exist_is_refused(subtests: pytest.Subtests) -> None:
    for number, count in ((0, None), (0, 3), (4, 3)):
        with subtests.test(f"page {number} of {count}"), pytest.raises(ValueError, match="page"):
            page_sketch("sentinel", "A4", PrintedDocument("backup"), number, count)


def test_a_paper_size_that_does_not_exist_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown paper size"):
        page_sketch("sentinel", "A0", PrintedDocument("backup"))


def _is_plain(sketch: PageSketch, title: str) -> bool:
    colours = (sketch.paper, sketch.ink, sketch.subtitle_ink, sketch.band, sketch.rule)
    has_nothing_on_it = not any(colours) and not sketch.codes and not sketch.marks
    return sketch.title == title and has_nothing_on_it and sketch.title_at == (0.07, 0.05)


def test_an_unknown_design_gives_a_plain_page_with_the_name_of_the_document() -> None:
    sketch = page_sketch("nobody-has-this", "A5", PrintedDocument("backup", "rebuild"), 2, 9)

    assert _is_plain(sketch, "REBUILT BACKUP MAIN DOCUMENT")
    assert (sketch.width_mm, sketch.height_mm) == (148, 210)
    assert (sketch.page_number, sketch.page_count) == (2, 9)


def test_a_document_that_a_design_never_prints_is_plain(subtests: pytest.Subtests) -> None:
    without = [name for name, design in DESIGNS.items() if "kit_index" not in design.documents]

    assert without
    for design, paper in product(without, PAPER_NAMES):
        with subtests.test(f"{design} on {paper}"):
            sketch = page_sketch(design, paper, PrintedDocument("inventory"))
            assert _is_plain(sketch, "RECOVERY KIT INDEX")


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


def _document(data: dict, name: str) -> dict:
    """The layout of a document. Nothing for the file that has no template."""
    return data["template"]["documents"][name] if "template" in data else {}


def _first_page(data: dict) -> list[dict]:
    """The elements of the main document. Nothing for the file that has no template."""
    layout = _document(data, "main")
    return layout["first"]["elements"] if layout else []


def test_codes_fill_their_places_in_the_order_of_the_design(own_design) -> None:
    def number_backwards(data: dict) -> None:
        if elements := _first_page(data):
            elements[:] = [element for element in elements if element["key"] != "body"] + [
                {"key": f"code-{slot}", "kind": "image", "box": [x, 99, 42, 42], "qr_slot": slot}
                for slot, x in ((1, 105), (0, 21))
            ]

    design = own_design("archive", number_backwards)

    (code,) = page_sketch(design, "A4", PrintedDocument("backup", codes=1)).codes

    assert code.x == pytest.approx(21 / 210)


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


def test_a_broken_design_gives_a_plain_page(own_design) -> None:
    design = own_design("archive", _without_main_layout)
    assert _is_plain(page_sketch(design, "A4", PrintedDocument("backup")), "MAIN DOCUMENT")
