"""The papers of a backup while it is opened: what lies there, what is missing, what is said."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import replace
from pathlib import Path

import pytest

from ethernity.app.desk.opening.backup_snapshot import OpenBackupSnapshot
from ethernity.app.desk.opening.page_layouts import printed_layouts
from ethernity.app.desk.opening.papers import Asked, Paper, PapersFacts, papers_facts
from ethernity.app.desk.opening.read_files import (
    Began,
    DocumentCodes,
    Expected,
    FileCodes,
    PagesRead,
    ReadFiles,
    ReadStep,
)
from ethernity.app.desk.opening.sheets import CheckedSheet, SheetFault
from ethernity.jobs.shared.backup_facts import SheetKind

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


def test_the_first_and_last_page_are_missing_beside_a_shard() -> None:
    facts = missing_papers(*photos(1, 9), shard_file(shard(1)))

    assert facts.fact == "63 of 70 codes"
    assert facts.asked == Asked("Pages 1 and 9 are missing", "Add pages 1 and 9")
    assert [gap.number for gap in of_kind(facts, "gap")] == [1, 9]
    assert [paper.number for paper in of_kind(facts, "page")] == list(range(2, 9))


def test_many_missing_pages_are_counted() -> None:
    facts = missing_papers(*photos(2, 3, 4, 6))

    assert facts.asked == Asked("4 pages are missing", "Add the missing pages")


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


def test_rescanning_one_page_keeps_its_number_and_counts_its_codes_once() -> None:
    again = FileCodes(Path("again.jpg"), 9, photo(5).documents)
    read = after(*photos(), again)
    facts = papers_facts(read, locked(), stage="locked")
    assert facts.pages == 9
    assert row(facts.papers) == [f"IMG_{number}" for number in range(1, 10)]

    busy = papers_facts(read.after(Began(again.file)), None, stage="reading")
    assert [paper.number for paper in busy.papers if paper.state == "reading"] == [5]

    repaired = missing_papers(*photos(5), photo(5, codes=7), again)
    assert [paper.number for paper in repaired.papers] == list(range(1, 10))
    assert repaired.fact == "70 of 70 codes"
    assert {paper.tone for paper in repaired.papers} == {"good"}
    assert repaired.asked is None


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


def test_two_photos_that_each_have_a_part_make_a_page_whole() -> None:
    parts = [
        photo_of("top", *PAGES[4][:6], total=TOTAL),
        photo_of("bottom", *PAGES[4][3:], total=TOTAL),
    ]

    facts = missing_papers(*photos(5), *parts)

    assert row(facts.papers)[4] == "top"
    assert {paper.tone for paper in facts.papers} == {"good"}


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


# The shards


def test_a_quorum_requiring_every_shard_names_only_the_missing_ones() -> None:
    facts = locked_papers(shard(2, needed=3, total=3))

    assert facts.places == ("shard 1", "shard 3")
    assert not facts.unlocking


def test_a_large_quorum_skips_the_shards_already_supplied() -> None:
    facts = locked_papers(shard(1, needed=12, total=20), shard(8, needed=12, total=20))

    assert len(facts.places) == 10
    assert facts.note == "Any 10 of shards 2-7 and 9-20"


def test_an_unverified_shard_does_not_count_towards_unlocking() -> None:
    facts = locked_papers(shard(1), shard(2, fault="not_verified"))

    good, wrong = of_kind(facts, "shard")
    assert good.tone == "good"
    assert wrong.tone == "wrong" and wrong.fault[0] == "Can't be verified"
    assert facts.fact == "1 of 3 shards"
    assert len(facts.places) == 2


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


def test_a_shard_that_is_read_beside_a_passphrase_does_not_ask_for_others() -> None:
    key = shard(1, kind="signing_key")
    read = after(*photos(), loading(shard_name(1)), shard_file(key))

    facts = papers_facts(
        read, locked(), stage="reading", sheet_files=[shard_name(1)], by_passphrase=True
    )

    assert (facts.title, facts.fact, facts.places) == ("Reading", "", ())


def test_a_single_pdf_does_not_say_how_many_pages_the_backup_has() -> None:
    facts = papers_facts(after(in_one_pdf(*range(TOTAL))), locked(), stage="locked")

    assert facts.gathered
    assert facts.pages == 0
