"""The papers of a backup while it is opened: what lies there, what is missing, what is said."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import replace
from pathlib import Path

import pytest

from ethernity.app.desk.opening.backup_snapshot import OpenBackupSnapshot
from ethernity.app.desk.opening.page_layouts import printed_layouts
from ethernity.app.desk.opening.papers import Asked, Paper, PapersFacts, listed, papers_facts
from ethernity.app.desk.opening.read_files import (
    Began,
    DocumentCodes,
    Expected,
    FileCodes,
    PagesRead,
    ReadFiles,
    ReadStep,
)
from ethernity.jobs.shared.recovery.recovery_inputs import CheckedSheet, SheetFault, SheetKind

DOCUMENT, STRANGER = b"document", b"stranger"
TOTAL = 70
# Which codes are on each of nine pages. The first has fewer, and the last has the rest.
PAGES = (range(4), *(range(first, first + 9) for first in range(4, 67, 9)), range(67, TOTAL))
BACKUP = Path("backup.pdf")


def photo_name(number: int) -> Path:
    return Path(f"IMG_{number}.jpg")


def photo(number: int, *, codes: int | None = None) -> FileCodes:
    """The photo of one page, or only so many of its codes. The last page has the signature too."""

    places = PAGES[number - 1][:codes]
    signature = number == len(PAGES)
    document = DocumentCodes(DOCUMENT, TOTAL, frozenset(places))
    signatures = frozenset({DOCUMENT} if signature else ())
    return FileCodes(
        photo_name(number), len(places) + signature, (document,), signatures=signatures
    )


def photo_of(name: str, *places: int, total: int, signed: bool = False) -> FileCodes:
    """A photo with these codes of a backup that has ``total``."""

    documents = (DocumentCodes(DOCUMENT, total, frozenset(places)),) if places else ()
    signatures = frozenset({DOCUMENT} if signed else ())
    return FileCodes(Path(f"{name}.jpg"), len(places) + signed, documents, signatures=signatures)


def photos(*missing: int) -> list[FileCodes]:
    return [photo(number) for number in range(1, len(PAGES) + 1) if number not in missing]


def in_one_pdf(*places: int) -> FileCodes:
    document = DocumentCodes(DOCUMENT, TOTAL, frozenset(places))
    return FileCodes(BACKUP, len(places) + 1, (document,), one_page=False)


def shard_name(number: int) -> Path:
    return Path(f"shard-{number}.jpg")


def shard(
    number: int,
    *,
    needed: int = 3,
    total: int = 5,
    kind: SheetKind = "passphrase",
    fault: SheetFault | None = None,
    file: Path | None = None,
) -> CheckedSheet:
    """A shard that the backup has checked: one of its own, or one with a fault."""

    return CheckedSheet(
        file=file or shard_name(number),
        kind=kind,
        number=number,
        needed=needed,
        total=total,
        fits=fault is None,
        words=f"Shard {number}",
        belongs_to="document" if fault is None else None,
        fault=fault,
    )


def shard_file(sheet: CheckedSheet) -> FileCodes:
    """The photo of a shard, before the backup has checked it."""

    assert sheet.file is not None
    return FileCodes(sheet.file, 1, sheets=(sheet,))


def after(*steps: ReadStep) -> ReadFiles:
    read = ReadFiles(layouts=printed_layouts())
    for step in steps:
        read = read.after(step)
    return read


def loading(*files: Path) -> Expected:
    return Expected(files, as_shards=True)


def locked(*sheets: CheckedSheet) -> OpenBackupSnapshot:
    return OpenBackupSnapshot(
        phase="locked", form="files", documents=1, signatures="verified", sheets=sheets
    )


def locked_papers(*sheets: CheckedSheet, **changes: bool) -> PapersFacts:
    """The papers of a whole backup that is locked, with these shards loaded and checked."""

    files = tuple(sheet.file for sheet in sheets if sheet.file is not None)
    read = after(*photos(), loading(*files), *map(shard_file, sheets))
    return papers_facts(read, locked(*sheets), stage="locked", sheet_files=files, **changes)


def missing_papers(*steps: ReadStep) -> PapersFacts:
    return papers_facts(after(*steps), None, stage="problem")


def row(papers: Iterable[Paper]) -> list[str]:
    """What lies in the row: the names of the photos, and the words of the gaps."""

    return [paper.file.stem if paper.file else paper.words[0] for paper in papers]


def of_kind(facts: PapersFacts, *kinds: str) -> list[Paper]:
    return [paper for paper in facts.papers if paper.kind in kinds]


# The pages


@pytest.mark.parametrize(
    ("missing", "fact"),
    [
        ([], "70 of 70 codes"),
        ([1], "66 of 70 codes"),
        ([4], "61 of 70 codes"),
        ([4, 6], "52 of 70 codes"),
        ([9], "67 of 70 codes"),
        ([8, 9], "58 of 70 codes"),
        ([1, 9], "63 of 70 codes"),
        ([2, 3, 4], "43 of 70 codes"),
        ([3, 5, 6], "43 of 70 codes"),
        ([3, 4, 5, 6, 9], "31 of 70 codes"),
    ],
    ids=str,
)
def test_a_missing_page_leaves_a_gap_where_it_belongs(missing: list[int], fact: str) -> None:
    among_them = shard_file(shard(1))

    facts = missing_papers(*photos(*missing), among_them)

    assert facts.fact == fact
    assert row(facts.papers) == [
        *(f"page {n}" if n in missing else f"IMG_{n}" for n in range(1, 10)),
        "shard-1",
    ]
    assert [gap.number for gap in of_kind(facts, "gap")] == missing
    assert [page.number for page in of_kind(facts, "page")] == [
        number for number in range(1, 10) if number not in missing
    ]
    assert {page.tone for page in of_kind(facts, "page")} == {"good"}


def test_a_page_that_was_read_in_part_says_how_much_of_it_was_read() -> None:
    facts = missing_papers(*photos(5), photo(5, codes=7))

    (part,) = [paper for paper in facts.papers if paper.tone == "asks"]
    assert facts.fact == "68 of 70 codes"
    assert (part.file, part.number, part.words) == (photo_name(5), 5, ("7 of 9",))
    assert of_kind(facts, "gap") == []
    assert facts.asked == Asked("Some codes could not be read", "Add a better scan")


def test_the_signature_is_no_code_of_the_page_that_has_it() -> None:
    whole = missing_papers(*photos(4)).papers[-1]
    part = missing_papers(*photos(9), photo(9, codes=2)).papers[-1]

    # The heading counts without it, so the page does too.
    assert whole.words == ("3 codes", "3")
    assert part.words == ("2 of 3",)


def test_a_better_scan_of_the_same_page_makes_it_whole() -> None:
    better = FileCodes(Path("again.jpg"), 9, photo(5).documents)

    facts = missing_papers(*photos(5), photo(5, codes=7), better)

    # Two photos of the same page are one page.
    assert [paper.number for paper in facts.papers] == list(range(1, 10))
    assert facts.fact == "70 of 70 codes"
    assert {paper.tone for paper in facts.papers} == {"good"}
    assert facts.asked is None


@pytest.mark.parametrize(
    ("missing", "asked"),
    [
        ([4], Asked("Page 4 is missing", "Add page 4")),
        ([4, 6], Asked("Pages 4 and 6 are missing", "Add pages 4 and 6")),
        ([2, 3, 4], Asked("Pages 2, 3 and 4 are missing", "Add pages 2, 3 and 4")),
        ([2, 3, 4, 6], Asked("4 pages are missing", "Add the missing pages")),
    ],
    ids=str,
)
def test_missing_pages_are_asked_for_by_their_numbers(missing: list[int], asked: Asked) -> None:
    facts = missing_papers(*photos(*missing))

    assert facts.asked == asked
    assert (facts.title, facts.wrong, facts.gathered) == ("Pages", True, False)


def test_a_missing_page_is_asked_for_before_a_better_scan_of_another() -> None:
    facts = missing_papers(*photos(4, 5), photo(5, codes=7))

    assert facts.asked == Asked("Page 4 is missing", "Add page 4")


@pytest.mark.parametrize(
    "files",
    [
        [in_one_pdf(*range(61))],
        [photo(3)],
        [photo(2, codes=4), photo(6, codes=5)],
        [*photos(4), FileCodes(Path("x.jpg"), 1, (DocumentCodes(STRANGER, 2, frozenset({0})),))],
        [*photos(4, 5), in_one_pdf(*PAGES[4])],
        # The design "sentinel" on A4, with 4, 9 and 1 codes. The second page is missing.
        [photo_of("a", *range(4), total=14), photo_of("b", 13, total=14)],
        # Two of four pages with 18 codes each, both read in part.
        [photo_of("a", *range(17), total=70), photo_of("b", *range(18, 34), total=70)],
        # The photo of the last of two pages could also show the end of a longer one.
        [photo_of("a", *range(5), total=15), photo_of("b", *range(10, 15), total=15)],
        # One photo of two pages, and one of the third of four.
        [photo_of("a", *range(18), total=36), photo_of("b", *range(18, 27), total=36)],
    ],
    ids=[
        "one PDF",
        "one photo",
        "two parts of pages",
        "two backups",
        "a PDF among photos",
        "the first and the last of three",
        "two pages in part",
        "the first and the last of three with the same size",
        "two pages in one photo",
    ],
)
def test_no_page_number_is_guessed(files: Sequence[FileCodes]) -> None:
    facts = missing_papers(*files)

    assert of_kind(facts, "gap") == []
    assert {paper.number for paper in facts.papers} == {None}
    assert {paper.tone for paper in facts.papers} == {"good"}
    assert facts.asked == Asked("Some pages are missing", "Add the missing pages")


@pytest.mark.parametrize("state", ["waiting", "read"])
def test_a_pdf_that_still_waits_can_have_every_missing_page(state: str) -> None:
    pdf = Expected((BACKUP,)) if state == "waiting" else FileCodes(BACKUP, one_page=False)

    facts = missing_papers(*photos(4), pdf)

    assert of_kind(facts, "gap") == []


def test_the_pages_lie_in_their_order_whatever_the_files_are_called() -> None:
    facts = missing_papers(*reversed(photos(4)))

    assert row(facts.papers) == [
        *(f"IMG_{number}" for number in (1, 2, 3)),
        "page 4",
        *(f"IMG_{number}" for number in range(5, 10)),
    ]


def test_photos_without_numbers_lie_in_their_order_too() -> None:
    facts = missing_papers(photo(6, codes=5), photo(2, codes=4))

    assert row(facts.papers) == ["IMG_2", "IMG_6"]


def page_of_nine(number: int, *, total: int = 36, signed: bool = False) -> FileCodes:
    """A page of a design with nine codes on each. After 36 codes, the signature is on page 5."""

    places = range(9 * (number - 1), min(total, 9 * number))
    return photo_of(f"p{number}", *places, total=total, signed=signed)


def test_a_page_that_has_only_the_signature_is_a_page() -> None:
    files = [page_of_nine(5, signed=True), *map(page_of_nine, range(1, 5))]

    facts = missing_papers(*files)

    assert row(facts.papers) == ["p1", "p2", "p3", "p4", "p5"]
    assert facts.papers[-1] == Paper(
        Path("p5.jpg"), "page", tone="good", number=5, words=("signature",)
    )
    assert papers_facts(after(*files), locked(), stage="locked").pages == 5


def test_a_missing_page_with_only_the_signature_has_its_gap_too() -> None:
    signature = page_of_nine(5, signed=True)

    both = missing_papers(*map(page_of_nine, (1, 3, 4)))
    other = missing_papers(signature, *map(page_of_nine, (1, 2, 4)))

    assert row(both.papers) == ["p1", "page 2", "p3", "p4", "page 5"]
    assert both.asked == Asked("Pages 2 and 5 are missing", "Add pages 2 and 5")
    assert row(other.papers) == ["p1", "p2", "page 3", "p4", "p5"]


def test_a_page_whose_signature_was_not_read_says_so() -> None:
    last = photo_of("last", *PAGES[8], total=TOTAL)

    facts = missing_papers(*photos(4, 9), last)

    assert facts.papers[-1] == Paper(
        Path("last.jpg"), "page", tone="asks", number=9, words=("no signature",)
    )


@pytest.mark.parametrize(
    "files",
    [
        # The reports of the checkers: pages 1, 2 and 3, and 4 and 5, of nine.
        [photo(1), *(photo_of(f"p{n}", *PAGES[n - 1], *PAGES[n], total=TOTAL) for n in (2, 4))],
        # Four pages of 16, each as two photos of 8. One half is missing.
        [
            photo_of(f"h{n}", *range(8 * n, min(63, 8 * n + 8)), total=63, signed=n == 7)
            for n in range(8)
            if n != 4
        ],
        # Of each page only the first eight of 16 codes were read.
        [photo_of(f"p{n}", *range(16 * n, 16 * n + 8), total=63) for n in range(4)],
        # One code of each page.
        [photo_of(f"p{n}", n, total=27) for n in (3, 12, 22)],
        # The upper half of pages with twelve.
        [photo_of(f"p{n}", *range(12 * n, 12 * n + 6), total=36) for n in range(3)],
    ],
    ids=["two pages in a photo", "halves of 16", "tops of 16", "one code each", "tops of 12"],
)
def test_no_wrong_page_is_named(files: Sequence[FileCodes]) -> None:
    facts = missing_papers(*files)

    assert of_kind(facts, "gap") == []
    assert {paper.number for paper in facts.papers} == {None}


def test_photos_of_two_pages_are_not_counted_as_pages() -> None:
    pairs = [
        photo_of(f"p{n}", *PAGES[n - 1], *PAGES[n], total=TOTAL, signed=n == 8)
        for n in range(2, 9, 2)
    ]

    assert papers_facts(after(photo(1), *pairs), locked(), stage="locked").pages == 0
    assert papers_facts(after(*photos()), locked(), stage="locked").pages == 9


def test_the_pages_of_a_backup_and_its_update_are_counted_together() -> None:
    update = [
        replace(
            page_of_nine(number, total=24, signed=number == 3),
            file=Path(f"u-{number}.jpg"),
            documents=(
                DocumentCodes(b"update", 24, frozenset(range(24)[9 * number - 9 : 9 * number])),
            ),
            signatures=frozenset({b"update"} if number == 3 else ()),
        )
        for number in (1, 2, 3)
    ]

    assert papers_facts(after(*photos(), *update), locked(), stage="locked").pages == 12
    # One that is not laid out for sure leaves the whole number open.
    assert papers_facts(after(*photos(), *update[:1]), locked(), stage="locked").pages == 0


def test_two_photos_of_one_page_count_as_one() -> None:
    again = FileCodes(Path("again.jpg"), 9, photo(5).documents)

    facts = papers_facts(after(*photos(), again), locked(), stage="locked")

    assert facts.pages == 9
    assert row(facts.papers) == [f"IMG_{number}" for number in range(1, 10)]


def test_two_photos_that_each_have_a_part_make_a_page_whole() -> None:
    parts = [
        photo_of("top", *PAGES[4][:6], total=TOTAL),
        photo_of("bottom", *PAGES[4][3:], total=TOTAL),
    ]

    facts = missing_papers(*photos(5), *parts)

    assert row(facts.papers)[4] == "top"
    assert {paper.tone for paper in facts.papers} == {"good"}


def test_a_page_is_being_read_while_any_photo_of_it_is() -> None:
    again = FileCodes(Path("again.jpg"), 9, photo(5).documents)

    facts = papers_facts(after(*photos(), again, Began(again.file)), None, stage="reading")

    assert [paper.number for paper in facts.papers if paper.state == "reading"] == [5]


@pytest.mark.parametrize(
    ("places", "signed"),
    [((0, 1, 2, 4, 5, 7, 8), False), ((0, 1, 2, 4, 5, 6, 8), True)],
    ids=["both ends", "the first code and the signature"],
)
def test_the_only_page_read_in_part_is_no_missing_page(
    places: tuple[int, ...], signed: bool
) -> None:
    facts = missing_papers(photo_of("page", *places, total=9, signed=signed))

    (page,) = facts.papers
    # Ten codes can also be on two pages, so it has no number.
    assert (page.number, page.tone, page.words[0]) == (None, "asks", "7 codes")
    assert facts.fact == "7 of 9 codes"
    assert facts.asked == Asked("Some codes could not be read", "Add a better scan")


def test_codes_between_those_of_a_photo_are_on_its_page_also_without_a_number() -> None:
    facts = missing_papers(
        photo_of("a", 0, 1, 3, total=8), photo_of("b", 4, 5, 6, 7, total=8, signed=True)
    )
    ends = missing_papers(photo_of("a", 0, 1, 3, total=8), photo_of("b", 5, 6, total=8))

    assert facts.asked == Asked("Some codes could not be read", "Add a better scan")
    assert ends.asked == Asked("Some pages are missing", "Add the missing pages")
    assert [paper.tone for paper in ends.papers] == ["asks", "good"]


def test_one_pdf_says_only_how_many_codes_it_has() -> None:
    facts = missing_papers(in_one_pdf(*range(61)))

    # The code with the signature is not counted, so both numbers are the same.
    assert facts.fact == "61 of 70 codes"
    assert [paper.words[0] for paper in facts.papers] == ["61 codes"]


def test_nothing_is_asked_for_when_no_code_of_these_pages_is_missing() -> None:
    assert missing_papers(*photos()).asked is None


def test_a_photo_without_codes_says_so() -> None:
    (page, holiday) = missing_papers(photo(1), FileCodes(Path("holiday.jpg"))).papers

    assert page.kind == "page"
    assert (holiday.kind, holiday.words) == ("empty", ("no codes",))


# While the pages are read


def test_the_photos_lie_in_a_row_and_fill_in_one_by_one() -> None:
    files = [photo_name(number) for number in (1, 2, 3)]
    read = after(Expected(tuple(files)), photo(1), Began(photo_name(2)))

    facts = papers_facts(read, None, stage="reading")

    assert [(paper.state, paper.tone) for paper in facts.papers] == [
        ("read", "good"),
        ("reading", "busy"),
        ("waiting", "quiet"),
    ]
    assert [paper.words[0] for paper in facts.papers] == ["4 codes", "IMG_2", "IMG_3"]
    assert (facts.title, facts.fact) == ("Reading", "4 of 70 codes")
    assert not facts.gathered
    assert facts.places == ()


def test_nothing_is_counted_before_the_first_code() -> None:
    facts = papers_facts(after(Expected((photo_name(1),))), None, stage="reading")

    assert (facts.title, facts.fact) == ("Reading", "")


def test_pages_that_are_still_to_come_are_not_called_missing() -> None:
    facts = papers_facts(after(*photos(4)), None, stage="reading")

    assert of_kind(facts, "gap") == []
    assert facts.asked is None
    assert not facts.wrong


def test_the_gap_stays_while_the_missing_page_is_read() -> None:
    read = after(*photos(4), Began(photo_name(4)))

    before = papers_facts(read, None, stage="reading", pages_were_missing=True)
    filled = papers_facts(read.after(photo(4)), None, stage="reading", pages_were_missing=True)

    assert row(of_kind(before, "gap")) == ["page 4"]
    assert before.papers[-1].state == "reading"
    assert of_kind(filled, "gap") == []
    assert {paper.number for paper in filled.papers} == set(range(1, 10))


def test_a_page_that_can_not_be_read_says_so() -> None:
    read = after(Expected((photo_name(1),)), FileCodes(photo_name(1), fault="not_read"))

    (paper,) = papers_facts(read, None, stage="reading").papers

    assert (paper.tone, paper.words, paper.fault[0]) == ("wrong", ("IMG_1",), "Can't be read")


def test_a_page_that_is_read_again_keeps_what_was_found_in_it() -> None:
    first = papers_facts(after(*photos(), Began(photo_name(1))), None, stage="reading").papers[0]

    assert (first.state, first.tone, first.words[0]) == ("reading", "good", "4 codes")


# The shards


def test_without_a_shard_one_place_waits_for_any() -> None:
    facts = locked_papers()

    assert (facts.title, facts.fact) == ("Unlock", "No shards yet")
    assert facts.places == ("any shard",)
    assert facts.note == "The first one shows how many you need"
    assert (facts.gathered, facts.pages) == (True, 9)


@pytest.mark.parametrize(
    ("needed", "total", "loaded", "fact", "places", "note"),
    [
        (3, 5, [1], "1 of 3 shards", ("any shard",) * 2, "Any 2 of shards 2, 3, 4 and 5"),
        (3, 5, [1, 4], "2 of 3 shards", ("any shard",), "Shard 2, 3 or 5"),
        (2, 3, [2], "1 of 2 shards", ("shard 1 or 3",), ""),
        (3, 3, [2], "1 of 3 shards", ("shard 1", "shard 3"), ""),
        (2, 9, [4], "1 of 2 shards", ("any shard",), "Any 1 of shards 1-3 and 5-9"),
        (12, 20, [1, 8], "2 of 12 shards", ("any shard",) * 10, "Any 10 of shards 2-7 and 9-20"),
    ],
)
def test_there_is_a_place_for_every_shard_that_is_still_needed(
    needed: int, total: int, loaded: list[int], fact: str, places: tuple[str, ...], note: str
) -> None:
    facts = locked_papers(*(shard(number, needed=needed, total=total) for number in loaded))

    assert facts.fact == fact
    assert facts.places == places
    assert facts.note == note
    assert [paper.words for paper in of_kind(facts, "shard")] == [
        (f"Shard {number}",) for number in loaded
    ]
    assert not facts.unlocking


@pytest.mark.parametrize(
    ("fault", "words", "short"),
    [
        ("another_backup", "From another backup", "Another backup"),
        ("another_set", "From another set", "Another set"),
        ("not_verified", "Can't be verified", "Not verified"),
    ],
)
def test_a_wrong_shard_keeps_its_place_open(fault: SheetFault, words: str, short: str) -> None:
    facts = locked_papers(shard(1), shard(2, fault=fault))

    good, wrong = of_kind(facts, "shard")
    assert (good.tone, good.fault) == ("good", ())
    assert (wrong.tone, wrong.words, wrong.fault) == (
        "wrong",
        ("Shard 2",),
        (words, short, "Not used"),
    )
    assert facts.fact == "1 of 3 shards"
    assert len(facts.places) == 2
    assert facts.note == "Any 2 of shards 2, 3, 4 and 5"


def test_a_wrong_shard_alone_does_not_say_how_many_are_needed() -> None:
    facts = locked_papers(shard(1, fault="another_backup"))

    assert facts.fact == "No shards yet"
    assert facts.places == ("any shard",)


def test_enough_shards_with_a_wrong_one_among_them_are_not_enough() -> None:
    sheets = [shard(1), shard(2), shard(3, fault="another_set")]
    read = after(*photos(), loading(*map(shard_name, (1, 2, 3))), *map(shard_file, sheets))

    facts = papers_facts(
        read, locked(*sheets), stage="reading", sheet_files=[shard_name(n) for n in (1, 2, 3)]
    )

    assert facts.fact == "2 of 3 shards"
    assert not facts.unlocking


@pytest.mark.parametrize(
    ("fault", "words"),
    [
        ("not_opened", "Can't be opened"),
        ("no_sheet", "No shard in it"),
        ("not_read", "Can't be read"),
    ],
)
@pytest.mark.parametrize("checked", [False, True], ids=["just read", "checked"])
def test_a_file_that_shows_no_shard_says_why(fault: SheetFault, words: str, checked: bool) -> None:
    file = Path("holiday.jpg")
    read = after(*photos(), loading(file), FileCodes(file, fault=fault))
    sheets = [CheckedSheet(file=file, words="", fault=fault)] if checked else []

    facts = papers_facts(read, locked(*sheets), stage="locked", sheet_files=[file])

    (paper,) = [paper for paper in facts.papers if paper.file == file]
    assert (paper.kind, paper.tone, paper.words) == ("shard", "wrong", ("holiday",))
    assert paper.fault[0] == words
    assert paper.fault[-1] == "Not used"
    assert facts.places == ("any shard",)


def test_the_same_shard_twice_is_one_paper() -> None:
    facts = locked_papers(shard(1), shard(1, file=Path("again.jpg")))

    assert row(of_kind(facts, "shard")) == ["shard-1"]
    assert facts.fact == "1 of 3 shards"


def test_a_shard_among_the_pages_lies_with_the_shards() -> None:
    among_pages = CheckedSheet(
        file=None,
        kind="passphrase",
        number=2,
        needed=3,
        total=5,
        fits=True,
        words="Shard 2",
        belongs_to="document",
    )
    read = after(shard_file(shard(2)), *photos())

    facts = papers_facts(read, locked(among_pages), stage="locked")

    assert row(facts.papers) == [*(f"IMG_{number}" for number in range(1, 10)), "shard-2"]
    assert facts.pages == 9
    assert facts.fact == "1 of 3 shards"


def test_a_signing_key_shard_has_a_name_of_its_own_and_unlocks_nothing() -> None:
    facts = locked_papers(shard(2, kind="signing_key"))

    (key,) = of_kind(facts, "signing_shard")
    assert (key.number, key.words, key.tone) == (2, ("Key shard 2",), "good")
    assert facts.fact == "No shards yet"
    assert facts.places == ("any shard",)


def test_a_shard_that_is_no_longer_loaded_is_not_shown() -> None:
    one, two = shard(1), shard(2, fault="another_backup")
    files = [shard_name(1), shard_name(2)]
    read = after(*photos(), loading(*files), shard_file(one), shard_file(two))

    facts = papers_facts(
        read.with_shards(files[:1]), locked(one, two), stage="locked", sheet_files=files[:1]
    )

    assert row(of_kind(facts, "shard")) == ["shard-1"]


def test_a_shard_that_is_still_to_be_read_has_one_of_the_places() -> None:
    one, two = shard(1), shard_name(2)
    files = [shard_name(1), two]
    read = after(*photos(), loading(files[0]), shard_file(one))

    for step in (loading(two), Began(two)):
        read = read.after(step)
        facts = papers_facts(read, locked(one), stage="reading", sheet_files=files)

        assert row(of_kind(facts, "shard")) == ["shard-1", "shard-2"]
        assert facts.fact == "1 of 3 shards"
        assert facts.places == ("any shard",)
        assert facts.title == "Reading"


def test_the_first_shard_takes_the_place_that_waited_for_any() -> None:
    file = shard_name(1)
    read = after(*photos(), loading(file), Began(file))

    facts = papers_facts(read, locked(), stage="reading", sheet_files=[file])

    assert (facts.places, facts.note) == ((), "")


def test_a_shard_counts_only_once_the_backup_has_checked_it() -> None:
    one, two = shard(1, needed=2, total=3), shard(2, needed=2, total=3)
    files = [shard_name(1), shard_name(2)]
    read = after(*photos(), loading(*files), shard_file(one), shard_file(two))

    just_read = papers_facts(read, locked(one), stage="reading", sheet_files=files)
    checked = papers_facts(
        read, locked(one, two), stage="reading", sheet_files=files, unlocking=True
    )

    assert [paper.tone for paper in of_kind(just_read, "shard")] == ["good", "quiet"]
    assert (just_read.title, just_read.fact) == ("Reading", "1 of 2 shards")
    assert (just_read.unlocking, just_read.places) == (False, ())
    assert [paper.tone for paper in of_kind(checked, "shard")] == ["good", "good"]
    assert (checked.title, checked.fact) == ("Unlocking", "slow on purpose")
    assert (checked.unlocking, checked.places) == (True, ())


def named(number: int, document: bytes, *, file: Path | None = None) -> CheckedSheet:
    """A shard as it names itself, for the backup with this id."""

    return replace(shard(number, file=file), backup_id=document.hex(), fits=False)


@pytest.mark.parametrize("known", ["the pages were read", "the backup is locked"])
def test_a_shard_that_names_another_backup_is_wrong_as_soon_as_the_pages_are_known(
    known: str,
) -> None:
    right, wrong = named(1, DOCUMENT), named(2, STRANGER)
    files = [shard_name(1), shard_name(2)]
    read = after(*photos(), loading(*files), shard_file(right), shard_file(wrong))
    found = locked() if known == "the backup is locked" else None

    before = papers_facts(read, None, stage="reading", sheet_files=files)
    then = papers_facts(
        read if found else read.after(PagesRead()), found, stage="reading", sheet_files=files
    )

    assert [paper.tone for paper in of_kind(before, "shard")] == ["quiet", "quiet"]
    quiet, red = of_kind(then, "shard")
    assert (quiet.tone, quiet.fault) == ("quiet", ())
    assert (red.tone, red.fault[0]) == ("wrong", "From another backup")


def test_a_shard_is_compared_with_a_backup_that_was_typed() -> None:
    files = [shard_name(1), shard_name(2)]
    read = after(loading(*files), shard_file(named(1, STRANGER)), shard_file(named(2, DOCUMENT)))
    found = replace(locked(), form="text", backup_id=DOCUMENT.hex())

    facts = papers_facts(read, found, stage="reading", sheet_files=files)

    assert [paper.tone for paper in facts.papers] == ["wrong", "quiet"]


def test_every_shard_in_a_file_is_shown() -> None:
    file = Path("shards.pdf")
    sheets = tuple(named(number, DOCUMENT, file=file) for number in (1, 2))
    read = after(*photos(), loading(file), FileCodes(file, 2, sheets=sheets, one_page=False))

    facts = papers_facts(read, locked(), stage="reading", sheet_files=[file])

    assert [paper.words[0] for paper in of_kind(facts, "shard")] == ["Shard 1", "Shard 2"]


def test_a_shard_that_can_not_be_decoded_says_so() -> None:
    file = Path("shard.jpg")
    junk = CheckedSheet(file=file, words="", fault="not_read", backup_id=DOCUMENT.hex())
    read = after(*photos(), loading(file), FileCodes(file, 1, sheets=(junk,)))

    facts = papers_facts(read, locked(), stage="reading", sheet_files=[file])

    (paper,) = of_kind(facts, "shard")
    assert (paper.tone, paper.words, paper.fault[0]) == ("wrong", ("shard",), "Can't be read")
    assert facts.places == ("any shard",)


def test_a_page_that_was_loaded_as_a_shard_is_a_wrong_shard_and_no_page() -> None:
    file = Path("page.jpg")
    read = after(*photos(), loading(file), replace(photo(3), file=file))

    facts = papers_facts(read, locked(), stage="reading", sheet_files=[file])

    (paper,) = of_kind(facts, "shard")
    assert (paper.file, paper.tone, paper.fault[0]) == (file, "wrong", "No shard in it")
    assert facts.pages == 9


def test_a_wrong_shard_among_the_pages_is_shown_once_as_wrong() -> None:
    photographed = shard_file(named(2, STRANGER))
    checked = replace(named(2, STRANGER), file=None, fault="another_backup")

    facts = papers_facts(after(photographed, *photos()), locked(checked), stage="locked")

    (paper,) = of_kind(facts, "shard")
    assert (paper.tone, paper.file, paper.fault[0]) == (
        "wrong",
        shard_name(2),
        "From another backup",
    )
    assert facts.places == ("any shard",)


def test_the_shards_of_another_document_of_the_backup_do_not_count_with_the_first() -> None:
    twin = replace(shard(1, needed=2, total=3), belongs_to="update", backup_id="update")
    facts = locked_papers(shard(1, needed=2, total=3), replace(twin, file=shard_name(3)))

    assert facts.fact == "1 of 2 shards"
    assert row(of_kind(facts, "shard")) == ["shard-1", "shard-3"]


def test_a_shard_of_another_document_is_not_shown_like_those_that_are_counted() -> None:
    other = replace(shard(2, needed=2, total=3), belongs_to="original", backup_id="original")

    facts = locked_papers(shard(1, needed=2, total=3), other)

    counted, beside = of_kind(facts, "shard")
    assert (counted.tone, counted.fault) == ("good", ())
    assert (beside.tone, beside.words, beside.fault[0]) == (
        "quiet",
        ("Shard 2",),
        "From another set",
    )
    # It takes the place of no other shard.
    assert (facts.fact, facts.places) == ("1 of 2 shards", ("shard 2 or 3",))


def test_shards_among_the_pages_that_can_not_be_read_have_the_names_of_their_files() -> None:
    files = [Path("j.jpg"), Path("k.jpg")]
    junk = [
        CheckedSheet(file=file, words="", fault="not_read", backup_id=DOCUMENT.hex())
        for file in files
    ]
    read = after(*photos(), *map(shard_file, junk))

    facts = papers_facts(
        read, locked(*(replace(sheet, file=None) for sheet in junk)), stage="locked"
    )

    assert [(paper.file, paper.words) for paper in of_kind(facts, "shard")] == [
        (files[0], ("j",)),
        (files[1], ("k",)),
    ]


def test_the_bar_says_what_goes_on() -> None:
    read = after(*photos())

    reading = papers_facts(read, None, stage="reading")
    again = papers_facts(read, locked(), stage="reading")
    unlocking = papers_facts(read, locked(), stage="reading", unlocking=True)

    assert [facts.doing for facts in (reading, again, unlocking)] == [
        "Still reading it",
        "Still reading it",
        "Unlocking it",
    ]
    assert locked_papers().doing == ""
    assert missing_papers(*photos(4)).doing == ""


def test_while_new_pages_are_looked_at_nothing_is_said_about_shards_or_unlocking() -> None:
    facts = papers_facts(
        after(*photos()), locked(), stage="reading", unlocking=True, looks_at_pages=True
    )

    assert facts.gathered and not facts.unlocking
    assert (facts.title, facts.fact, facts.doing) == ("Reading", "", "Still reading it")


def test_a_shard_that_is_read_beside_a_passphrase_does_not_ask_for_others() -> None:
    key = shard(1, kind="signing_key")
    read = after(*photos(), loading(shard_name(1)), shard_file(key))

    facts = papers_facts(
        read, locked(), stage="reading", sheet_files=[shard_name(1)], by_passphrase=True
    )

    assert (facts.title, facts.fact, facts.places) == ("Reading", "", ())


def test_a_passphrase_needs_no_shards() -> None:
    read = after(*photos())

    unlocking = papers_facts(read, locked(), stage="reading", by_passphrase=True, unlocking=True)

    assert unlocking.unlocking
    assert unlocking.title == "Unlocking"
    assert (unlocking.places, unlocking.note) == ((), "")
    assert not locked_papers(by_passphrase=True).unlocking


def test_a_single_pdf_does_not_say_how_many_pages_the_backup_has() -> None:
    facts = papers_facts(after(in_one_pdf(*range(TOTAL))), locked(), stage="locked")

    assert facts.gathered
    assert facts.pages == 0


@pytest.mark.parametrize(
    ("numbers", "joined", "words"),
    [
        ([7], "or", "7"),
        ([2, 3], "or", "2 or 3"),
        ([2, 3, 4, 5], "and", "2, 3, 4 and 5"),
        ([1, 2, 3, 4, 5, 6], "and", "1-6"),
        ([1, 2, 3, 5, 7, 8, 9, 20], "and", "1-3, 5, 7-9 and 20"),
        ([1, 2, 4, 5, 7, 8], "or", "1, 2, 4, 5, 7 or 8"),
    ],
)
def test_many_numbers_are_written_shorter(numbers: list[int], joined: str, words: str) -> None:
    assert listed(numbers, joined) == words
