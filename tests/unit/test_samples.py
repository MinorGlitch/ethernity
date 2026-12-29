"""The names that tests take their windows, papers and documents from hold what they promise."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from importlib import import_module
from itertools import pairwise
from pkgutil import iter_modules

import pytest
from textual.screen import Screen

from ethernity.app import desk
from ethernity.app.desk import dialogs
from ethernity.page_sizes import PaperSize
from ethernity.render.designs import list_design_definitions
from ethernity.render.doc_types import DOC_TYPES, SHARD_DOC_TYPES
from tests.support.samples import (
    A5,
    CODE_KINDS,
    DESIGNS,
    EVERY_WINDOW,
    KINDS,
    LAID_OUT_PAPERS,
    LARGE_PAPER,
    LETTER,
    NARROW_PAPER,
    OWN_PAPER,
    PRINTED_PAPERS,
    RECOVERY_DESIGNS,
    SHARD_KINDS,
    SMALLEST_WINDOW,
    TYPED_KINDS,
    USUAL_WINDOW,
    Size,
    every_document,
    in_every_window,
    in_windows,
    paper_id,
    smallest_paper,
)

WIDTHS, HEIGHTS = zip(*EVERY_WINDOW, strict=True)
EVERY_PAPER = tuple(dict.fromkeys((*PRINTED_PAPERS, *LAID_OUT_PAPERS)))


def _screens() -> list[type[Screen]]:
    """Return the screens and dialogs that the modules of the desk define."""
    modules = [
        import_module(f"{desk.__name__}.{found.name}") for found in iter_modules(desk.__path__)
    ]
    return [
        item
        for module in modules
        for item in vars(module).values()
        if isinstance(item, type)
        and issubclass(item, Screen)
        and item.__module__ == module.__name__
    ]


def _limits(breakpoints: str, smallest: int) -> list[list[int]]:
    """Return where each screen changes, without what is below the smallest window.

    The question before the app closes stands in windows of any size, and has limits below it.
    """
    declared = [getattr(screen, breakpoints) or [] for screen in _screens()]
    limits = [[at for at, _ in points if at > smallest] for points in declared]
    return [found for found in limits if found]


@pytest.mark.parametrize(
    "breakpoints,sides,limits",
    [
        pytest.param("HORIZONTAL_BREAKPOINTS", WIDTHS, {120, 150, 200}, id="widths"),
        pytest.param("VERTICAL_BREAKPOINTS", HEIGHTS, {36, 44, 45, 54}, id="heights"),
    ],
)
def test_the_windows_reach_every_layout_of_every_screen(
    breakpoints: str, sides: Sequence[int], limits: set[int]
) -> None:
    screens = _limits(breakpoints, min(sides))

    assert set().union(*screens) == limits
    for found in screens:
        for low, high in pairwise((min(sides), *found, max(sides) + 1)):
            assert any(low <= side < high for side in sides), f"no window from {low} to {high}"


def test_the_smallest_window_is_that_of_the_app() -> None:
    assert SMALLEST_WINDOW == min(EVERY_WINDOW) == tuple(dialogs.SMALLEST_WINDOW)


@in_every_window
def test_a_case_is_named_after_its_window(request: pytest.FixtureRequest, size: Size) -> None:
    assert request.node.callspec.id == f"{size[0]}x{size[1]}"


@pytest.mark.parametrize(
    "mark,ids",
    [
        (in_every_window, ["116x34", "120x36", "160x45", "116x60", "205x54", "300x90"]),
        (in_windows(USUAL_WINDOW, SMALLEST_WINDOW), ["120x36", "116x34"]),
        (in_windows((80, 24)), ["80x24"]),
    ],
    ids=["every", "two", "one of its own"],
)
def test_windows_are_run_in_the_order_given(mark: pytest.MarkDecorator, ids: list[str]) -> None:
    name, windows = mark.args

    assert name == "size"
    assert [mark.kwargs["ids"](window) for window in windows] == ids


def test_a_test_in_no_window_is_refused() -> None:
    with pytest.raises(ValueError, match="needs a window"):
        in_windows()


def test_the_kinds_are_those_of_the_program() -> None:
    assert set(KINDS) == DOC_TYPES
    assert set(SHARD_KINDS) == SHARD_DOC_TYPES
    assert set(KINDS) - set(TYPED_KINDS) == {"main", "kit", "kit_index"}
    assert set(KINDS) - set(CODE_KINDS) == {"recovery", "kit_index"}


def test_every_paper_has_an_id_of_its_own() -> None:
    ids = [paper_id(paper) for paper in EVERY_PAPER]

    assert ids == ["A4", "A5", "LETTER", "NARROW", "LARGE", "A4_BY_LETTER", "OWN"]
    assert paper_id("MINIMUM") == "MINIMUM"
    assert paper_id(PaperSize("CUSTOM", "Custom", 201.5, 288.5)) == "201.5x288.5"


def test_the_smallest_paper_is_the_one_that_the_design_declares() -> None:
    for design, definition in list_design_definitions().items():
        for kind in definition.documents:
            paper = smallest_paper(design, kind)
            lower = PaperSize("LOWER", "Lower", paper.width_mm, paper.height_mm - 0.1)
            narrower = PaperSize("NARROWER", "Narrower", paper.width_mm - 0.1, paper.height_mm)

            assert definition.supports_page_size(kind, paper), (design, kind)
            assert not definition.supports_page_size(kind, lower), (design, kind)
            assert not definition.supports_page_size(kind, narrower), (design, kind)


def test_every_document_that_a_design_prints_has_a_case_on_every_paper() -> None:
    cases = every_document(papers=EVERY_PAPER)
    there = {
        (name, kind, paper)
        for name, design in list_design_definitions().items()
        for kind in design.documents
        for paper in EVERY_PAPER
    }

    assert {case.values for case in cases} == there
    assert len(cases) == len({case.id for case in cases}) == len(there)


def test_documents_come_in_the_order_given() -> None:
    cases = every_document(
        designs=("sentinel", "archive"),
        kinds=("kit_index", "main"),
        papers=(LETTER, OWN_PAPER, "A5"),
    )

    assert [case.id for case in cases] == [
        "sentinel-kit_index-LETTER",
        "sentinel-kit_index-OWN",
        "sentinel-kit_index-A5",
        "sentinel-main-LETTER",
        "sentinel-main-OWN",
        "sentinel-main-A5",
        "archive-main-LETTER",
        "archive-main-OWN",
        "archive-main-A5",
    ]
    assert cases[0].values == ("sentinel", "kit_index", LETTER)
    assert cases[-1].values == ("archive", "main", "A5")


@pytest.mark.parametrize(
    "select,error",
    [
        (lambda: every_document(papers=()), ValueError),
        (lambda: every_document(papers=(A5,), kinds=()), ValueError),
        (lambda: every_document(papers=(A5,), designs=()), ValueError),
        (
            lambda: every_document(papers=(A5,), designs=("archive",), kinds=("kit_index",)),
            ValueError,
        ),
        (lambda: every_document(papers=(A5,), kinds=("main", "shards")), ValueError),
        (lambda: every_document(papers=(A5,), designs=("archive", "archives")), KeyError),
    ],
    ids=["no paper", "no kind", "no design", "no such document", "unknown kind", "unknown design"],
)
def test_a_wrong_or_empty_choice_is_refused(
    select: Callable[[], object], error: type[Exception]
) -> None:
    with pytest.raises(error):
        select()


def test_every_design_that_prints_a_recovery_document_is_among_them() -> None:
    cases = every_document(kinds=("recovery",), papers=(NARROW_PAPER, LARGE_PAPER))

    assert tuple(dict.fromkeys(case.values[0] for case in cases)) == RECOVERY_DESIGNS
    assert set(RECOVERY_DESIGNS) <= set(DESIGNS)
