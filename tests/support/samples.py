"""The papers, designs, kinds of document, windows and files that tests go through.

Data, and the few functions that make the cases of a test from it.
"""

from __future__ import annotations

from collections.abc import Collection
from pathlib import Path

import pytest

from ethernity.page_sizes import PAPER_SIZES, PaperSize
from ethernity.render.designs import list_design_definitions
from ethernity.render.doc_types import (
    DOC_TYPE_KIT,
    DOC_TYPE_KIT_INDEX,
    DOC_TYPE_MAIN,
    DOC_TYPE_RECOVERY,
    DOC_TYPE_SHARD,
    DOC_TYPE_SIGNING_KEY_SHARD,
)

# The names of the designs.
DESIGNS = tuple(list_design_definitions())
RECOVERY_DESIGNS = tuple(
    name
    for name, design in list_design_definitions().items()
    if DOC_TYPE_RECOVERY in design.documents
)

# The kinds of document as the design files call them.
KINDS = (
    DOC_TYPE_MAIN,
    DOC_TYPE_RECOVERY,
    DOC_TYPE_KIT,
    DOC_TYPE_KIT_INDEX,
    DOC_TYPE_SHARD,
    DOC_TYPE_SIGNING_KEY_SHARD,
)
SHARD_KINDS = (DOC_TYPE_SHARD, DOC_TYPE_SIGNING_KEY_SHARD)
# The documents with fallback text, which a person can type.
TYPED_KINDS = (DOC_TYPE_RECOVERY, *SHARD_KINDS)
# The documents with QR codes.
CODE_KINDS = (DOC_TYPE_MAIN, DOC_TYPE_KIT, *SHARD_KINDS)

A4, LETTER, A5 = PAPER_SIZES["A4"], PAPER_SIZES["LETTER"], PAPER_SIZES["A5"]
# The papers of the program, by name.
PAPER_NAMES = tuple(PAPER_SIZES)
# The part of a page that A4 and Letter have in common.
SHARED_PAPER = PaperSize("A4_BY_LETTER", "A4 wide, Letter high", 210, 279.4)
# A paper of a size that the program has no name for.
OWN_PAPER = PaperSize("CUSTOM", "Custom", 260, 360)
LAID_OUT_PAPERS = (A4, LETTER, SHARED_PAPER, OWN_PAPER, A5)
# Paper that every design prints with its compact layout, though it is larger than A5.
NARROW_PAPER = PaperSize("CUSTOM", "Custom", 190, 285)
# Paper that is larger than the drawing of every design: a row of fallback text is longer on it.
LARGE_PAPER = PaperSize("CUSTOM", "Custom", 250, 353)
# The papers of the program, and one that is narrower and one that is larger than A4.
PRINTED_PAPERS = (A4, A5, LETTER, NARROW_PAPER, LARGE_PAPER)

# The papers of ``long_recovery``; the last is the smallest one that a design declares.
RECOVERY_PAPERS = ("A4", "LETTER", "MINIMUM")

Size = tuple[int, int]
USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW = (120, 36), (116, 34), (160, 45)
# A window as narrow as the smallest one, and much higher.
HIGH_WINDOW = (116, 60)
# A window in which the column of Home is twice as large.
DOUBLE_WINDOW = (205, 54)
HUGE_WINDOW = (300, 90)
# Together they have a window on each side of every width and height at which a screen changes.
EVERY_WINDOW = (
    SMALLEST_WINDOW,
    USUAL_WINDOW,
    LARGE_WINDOW,
    HIGH_WINDOW,
    DOUBLE_WINDOW,
    HUGE_WINDOW,
)

# The passphrase in the pictures that have one. No picture may show it.
SECRET = "quincemarbleotter"

# Where the run screens say they are. It is on no disk.
ARCHIVE = Path("/visual-fixtures/family-records/long-archive-name-for-responsive-layout-testing")

# The file that a run can fail to open.
UNREADABLE = "legal/trust.pdf"

FILES = {
    "letters-to-the-kids/first-letter.txt": 31_400,
    "legal/deed-14-elm-street.pdf": 14_200,
    "legal/life-insurance.pdf": 9_800,
    "legal/power-of-attorney.pdf": 5_900,
    "legal/trust.pdf": 4_100,
    "legal/will-2026.pdf": 4_900,
    "photos/summer.jpg": 45_000,
    "accounts.kdbx": 11_300,
    "gpg-secret-key.asc": 5_200,
    "house-inventory.csv": 7_700,
    "recovery-codes.txt": 1_400,
}
CHOSEN = ("legal", "accounts.kdbx", "gpg-secret-key.asc", "recovery-codes.txt")

_FOLDERS = {
    "accounts": ("statement", 39),
    "certificates": ("certificate", 14),
    "house/deeds": ("policy", 12),
    "house/insurance": ("policy", 12),
    "house/repairs": ("invoice", 15),
    "keys-and-codes": ("code", 11),
    "letters": ("letter", 95),
    "medical": ("report", 45),
    "tax": ("return", 55),
}
MANY_FILES = {
    f"{folder}/{name}-{number:02}.pdf": 500 + 97 * number
    for folder, (name, count) in _FOLDERS.items()
    for number in range(1, count + 1)
} | {"will-2026.pdf": 4_900}
TOO_MUCH = MANY_FILES | {
    f"photos/2019-summer/photo-{number:02}.jpg": 20_000 + 331 * number for number in range(1, 84)
}

# These papers have no name of their own: the program calls each of them CUSTOM.
_IDS_OF_PAPERS = {NARROW_PAPER: "NARROW", LARGE_PAPER: "LARGE", OWN_PAPER: "OWN"}


def size_id(size: Size) -> str:
    """Name a case after its window, or after the room of a drawing: 116x34."""
    width, height = size
    return f"{width}x{height}"


def in_windows(*windows: Size) -> pytest.MarkDecorator:
    """Run a test in each of these windows. It takes the window as ``size``."""
    if not windows:
        raise ValueError("a test needs a window")
    return pytest.mark.parametrize("size", windows, ids=size_id)


in_every_window = in_windows(*EVERY_WINDOW)


def paper_id(paper: PaperSize | str) -> str:
    """Name a case after its paper: A5, NARROW, or 200x290 for a paper without a name."""
    if isinstance(paper, str):
        return paper
    if paper.name != "CUSTOM":
        return paper.name
    return _IDS_OF_PAPERS.get(paper) or f"{paper.width_mm:g}x{paper.height_mm:g}"


def smallest_paper(design: str, kind: str) -> PaperSize:
    """Return the smallest paper that a design declares for a kind of document."""
    support = list_design_definitions()[design].page_support_for(kind)
    return PaperSize(
        "MINIMUM",
        f"{design} minimum {kind} page",
        support.minimum_width_mm,
        support.minimum_height_mm,
    )


def every_document(
    *,
    papers: Collection[PaperSize | str],
    kinds: Collection[str] = KINDS,
    designs: Collection[str] = DESIGNS,
):
    """Give the cases for ``parametrize("design,kind,paper", ...)``, with ids like forge-kit-A5.

    A design has no case for a kind that it does not print. The cases go through the designs, then
    the kinds, then the papers, each in the order given. A paper stays what it is, a size or a word.
    """
    if unknown := set(kinds) - set(KINDS):
        raise ValueError(f"no design has these kinds of document: {sorted(unknown)}")
    definitions = list_design_definitions()
    cases = tuple(
        pytest.param(design, kind, paper, id=f"{design}-{kind}-{paper_id(paper)}")
        for design in designs
        for kind in kinds
        if kind in definitions[design].documents
        for paper in papers
    )
    if not cases:
        raise ValueError("no document is left for the test")
    return cases


__all__ = [
    "A4",
    "A5",
    "ARCHIVE",
    "CODE_KINDS",
    "DESIGNS",
    "DOUBLE_WINDOW",
    "EVERY_WINDOW",
    "FILES",
    "HIGH_WINDOW",
    "HUGE_WINDOW",
    "KINDS",
    "LAID_OUT_PAPERS",
    "LARGE_PAPER",
    "LARGE_WINDOW",
    "LETTER",
    "MANY_FILES",
    "NARROW_PAPER",
    "OWN_PAPER",
    "PAPER_NAMES",
    "PRINTED_PAPERS",
    "RECOVERY_DESIGNS",
    "RECOVERY_PAPERS",
    "SECRET",
    "SHARD_KINDS",
    "SHARED_PAPER",
    "SMALLEST_WINDOW",
    "Size",
    "TOO_MUCH",
    "TYPED_KINDS",
    "UNREADABLE",
    "USUAL_WINDOW",
    "every_document",
    "in_every_window",
    "in_windows",
    "paper_id",
    "size_id",
    "smallest_paper",
]
