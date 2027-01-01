"""The names that tests take their windows, papers and documents from hold what they promise."""

from __future__ import annotations

from collections.abc import Sequence
from importlib import import_module
from itertools import pairwise
from pkgutil import walk_packages

import pytest
from textual.screen import Screen

from ethernity.app import desk
from ethernity.app.desk.widgets import dialogs
from ethernity.render.designs import list_design_definitions
from ethernity.render.doc_types import DOC_TYPES, SHARD_DOC_TYPES
from tests.support.samples import (
    CODE_KINDS,
    DESIGNS,
    EVERY_WINDOW,
    KINDS,
    PAPER_NAMES,
    PAPERS,
    RECOVERY_DESIGNS,
    SHARD_KINDS,
    SMALLEST_WINDOW,
    TYPED_KINDS,
    every_document,
    paper_id,
)

WIDTHS, HEIGHTS = zip(*EVERY_WINDOW, strict=True)


def _screens() -> list[type[Screen]]:
    """Return the screens and dialogs that the modules of the desk define."""
    modules = (
        import_module(found.name) for found in walk_packages(desk.__path__, desk.__name__ + ".")
    )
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


def test_the_kinds_are_those_of_the_program() -> None:
    assert set(KINDS) == DOC_TYPES
    assert set(SHARD_KINDS) == SHARD_DOC_TYPES
    assert set(KINDS) - set(TYPED_KINDS) == {"main", "kit", "kit_index"}
    assert set(KINDS) - set(CODE_KINDS) == {"recovery", "kit_index"}


def test_every_paper_of_the_program_is_named_after_itself() -> None:
    assert [paper_id(paper) for paper in PAPERS] == ["A4", "LETTER", "A5"]
    assert tuple(paper_id(name) for name in PAPER_NAMES) == PAPER_NAMES == ("A4", "LETTER", "A5")


def test_every_document_that_a_design_prints_has_a_case_on_every_paper() -> None:
    cases = every_document(papers=PAPERS)
    there = {
        (name, kind, paper)
        for name, design in list_design_definitions().items()
        for kind in design.documents
        for paper in PAPERS
    }

    assert {case.values for case in cases} == there
    assert len(cases) == len({case.id for case in cases}) == len(there)


def test_every_design_that_prints_a_recovery_document_is_among_them() -> None:
    cases = every_document(kinds=("recovery",), papers=PAPERS)

    assert tuple(dict.fromkeys(case.values[0] for case in cases)) == RECOVERY_DESIGNS
    assert set(RECOVERY_DESIGNS) <= set(DESIGNS)
