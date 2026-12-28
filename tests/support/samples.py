"""The papers, designs, windows and files that tests go through. Data only."""

from __future__ import annotations

from pathlib import Path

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

Size = tuple[int, int]
USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW = (120, 36), (116, 34), (160, 45)
# A window in which the column of Home is twice as large.
DOUBLE_WINDOW = (205, 54)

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


__all__ = [
    "A4",
    "A5",
    "ARCHIVE",
    "DESIGNS",
    "DOUBLE_WINDOW",
    "FILES",
    "LAID_OUT_PAPERS",
    "LARGE_PAPER",
    "LARGE_WINDOW",
    "LETTER",
    "MANY_FILES",
    "NARROW_PAPER",
    "PRINTED_PAPERS",
    "RECOVERY_DESIGNS",
    "RECOVERY_PAPERS",
    "SECRET",
    "SMALLEST_WINDOW",
    "Size",
    "TOO_MUCH",
    "UNREADABLE",
    "USUAL_WINDOW",
]
