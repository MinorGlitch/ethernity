"""Made-up photos of a backup: what each file has, told step by step as a worker tells it.

The backup has 70 codes on 8 pages: 9 on each, and on the last one 7 and the signature.
"""

from __future__ import annotations

from collections.abc import Collection, Iterator, Sequence
from itertools import groupby
from pathlib import Path

from textual.geometry import Region

from ethernity.tasks.backup_snapshot import OpenProblem, WayOn
from ethernity.tasks.page_layouts import PageLayout
from ethernity.tasks.read_files import (
    Began,
    DocumentCodes,
    Expected,
    FileCodes,
    PagesRead,
    ReadStep,
)
from ethernity.tasks.recovery_inputs import CheckedSheet
from tests.support.cells import Drawing

BACKUP = b"a backup"
CODES, PAGES = 70, 8
_ON_A_PAGE = 9

# What reading a backup finds when codes are missing.
PAGES_MISSING = OpenProblem(
    "SOURCE_PAGES_MISSING",
    "Some pages are missing",
    "The backup needs every page.",
    (WayOn("add_files", "Add a better scan"), WayOn("type_text", "Type its text")),
)


def photo(number: int, *, codes: int | None = None, document: bytes = BACKUP) -> FileCodes:
    """A photo of a page. With ``codes``, only so many of its codes could be read."""
    start = _ON_A_PAGE * (number - 1)
    places = frozenset(range(start, min(CODES, start + _ON_A_PAGE))[:codes])
    found = DocumentCodes(document, CODES, places)
    signatures = frozenset({document} if number == PAGES else ())
    file = Path(f"/photos/photo-{number}.jpg")
    return FileCodes(file, len(places) + len(signatures), (found,), signatures=signatures)


def photos(
    *, without: Collection[int] = (), partly: dict[int, int] | None = None
) -> list[FileCodes]:
    """The photos of all pages. ``partly`` says how many codes could be read of some."""
    partly = partly or {}
    return [
        photo(number, codes=partly.get(number))
        for number in range(1, PAGES + 1)
        if number not in without
    ]


def one_pdf(codes: int = CODES) -> FileCodes:
    """A PDF with all pages. ``codes`` are those that could be read."""
    found = DocumentCodes(BACKUP, CODES, frozenset(range(codes)))
    return FileCodes(Path("/photos/backup.pdf"), codes, (found,), one_page=False)


def shard_in(
    file: Path, number: int, *, needed: int = 2, total: int = 3, backup: bytes = BACKUP
) -> FileCodes:
    """A file with one shard, as the shard names itself. It is for the backup it names."""
    named = CheckedSheet(
        file=file,
        kind="passphrase",
        number=number,
        needed=needed,
        total=total,
        words=f"Shard {number} of another backup",
        fault="another_backup",
        backup_id=backup.hex(),
    )
    return FileCodes(file, 1, sheets=(named,))


def steps_of(files: Sequence[FileCodes], *, as_shards: bool = False) -> Iterator[ReadStep]:
    """The steps of reading these files one after the other."""
    yield Expected(tuple(found.file for found in files), as_shards)
    for found in files:
        yield Began(found.file)
        yield found
    if not as_shards:
        yield PagesRead((PageLayout(_ON_A_PAGE, _ON_A_PAGE),))


def things_in(picture: Drawing) -> list[Region]:
    """What lies beside each other in a picture of gathered papers, from left to right.

    A paper counts with the edges of those behind it. A free place is only a line, and does not
    count. Above and below, a place is given in half lines.
    """
    ground = picture.halves[-1][0]
    columns = [
        {y for y, row in enumerate(picture.halves) if row[x] != ground}
        | {2 * y for y, line in enumerate(picture.letters) if line[x] in "▌▐"}
        for x in range(len(picture.halves[0]))
    ]
    things = []
    for drawn, group in groupby(enumerate(columns), key=lambda column: bool(column[1])):
        if drawn:
            beside, lines = zip(*group, strict=True)
            rows = set().union(*lines)
            corners = (beside[0], min(rows), beside[-1] + 1, max(rows) + 1)
            things.append(Region.from_corners(*corners))
    return things


__all__ = [
    "BACKUP",
    "CODES",
    "PAGES",
    "PAGES_MISSING",
    "one_pdf",
    "photo",
    "photos",
    "shard_in",
    "steps_of",
    "things_in",
]
