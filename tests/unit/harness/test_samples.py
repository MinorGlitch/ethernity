"""Keep the fixture matrix aligned with supported papers, documents and screen size."""

from ethernity.app.desk.widgets import dialogs
from ethernity.render.designs import list_design_definitions
from ethernity.render.doc_types import DOC_TYPES, SHARD_DOC_TYPES
from tests.support import samples


def test_smallest_window_matches_the_desk() -> None:
    assert samples.SMALLEST_WINDOW == tuple(dialogs.SMALLEST_WINDOW)


def test_document_types_and_carriers_match_the_renderer() -> None:
    assert set(samples.KINDS) == DOC_TYPES
    assert set(samples.SHARD_KINDS) == SHARD_DOC_TYPES
    assert DOC_TYPES - set(samples.TYPED_KINDS) == {"main", "kit", "kit_index"}
    assert DOC_TYPES - set(samples.CODE_KINDS) == {"recovery", "kit_index"}


def test_the_matrix_includes_every_printable_document() -> None:
    designs = list_design_definitions()
    assert set(samples.RECOVERY_DESIGNS) == {
        name for name, design in designs.items() if "recovery" in design.documents
    }
    cases = samples.every_document(papers=samples.PAPERS)
    expected = {
        (name, kind, paper)
        for name, design in designs.items()
        for kind in design.documents
        for paper in ("A4", "LETTER", "A5")
    }
    assert {(d, k, p.name) for d, k, p in (case.values for case in cases)} == expected
    assert len(cases) == len({case.id for case in cases}) == len(expected)
