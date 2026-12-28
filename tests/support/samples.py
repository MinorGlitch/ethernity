"""The papers and designs that tests go through. Data only."""

from __future__ import annotations

from ethernity.page_sizes import PAPER_SIZES, PaperSize
from ethernity.render.designs import list_design_definitions
from ethernity.render.doc_types import DOC_TYPE_RECOVERY

DESIGNS = tuple(list_design_definitions())

A4, LETTER, A5 = PAPER_SIZES["A4"], PAPER_SIZES["LETTER"], PAPER_SIZES["A5"]
LAID_OUT_PAPERS = (
    A4,
    LETTER,
    # The part of a page that A4 and Letter have in common.
    PaperSize("A4_BY_LETTER", "A4 wide, Letter high", 210, 279.4),
    PaperSize("CUSTOM", "Custom", 260, 360),
    A5,
)
# Paper that every design prints with its compact layout, though it is larger than A5.
NARROW_PAPER = PaperSize("CUSTOM", "Custom", 190, 285)
# Paper that is larger than the drawing of every design: a row of fallback text is longer on it.
LARGE_PAPER = PaperSize("CUSTOM", "Custom", 250, 353)
# The papers of the program, and one that is narrower and one that is larger than A4.
PRINTED_PAPERS = (A4, A5, LETTER, NARROW_PAPER, LARGE_PAPER)

RECOVERY_DESIGNS = tuple(
    name
    for name, design in list_design_definitions().items()
    if DOC_TYPE_RECOVERY in design.documents
)
# The papers of ``long_recovery``; the last is the smallest one that a design declares.
RECOVERY_PAPERS = ("A4", "LETTER", "MINIMUM")


__all__ = [
    "A4",
    "A5",
    "DESIGNS",
    "LAID_OUT_PAPERS",
    "LARGE_PAPER",
    "LETTER",
    "NARROW_PAPER",
    "PRINTED_PAPERS",
    "RECOVERY_DESIGNS",
    "RECOVERY_PAPERS",
]
