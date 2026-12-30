"""The papers of the opened backup, from what its reader told. Nothing is read here."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from ethernity.app.desk.opening.backup_snapshot import (
    BackupSource,
    OpenBackupSnapshot,
    OpenProblem,
    Unlocks,
)
from ethernity.app.desk.opening.open_backup import OpenBackup
from ethernity.app.desk.opening.page_layouts import PageLayout
from ethernity.app.desk.opening.papers import TO_OPEN, Asked, PapersFacts
from ethernity.app.desk.opening.read_files import (
    Began,
    DocumentCodes,
    Expected,
    FileCodes,
    PagesRead,
    ReadFiles,
)
from ethernity.jobs.shared.recovery.recovery_inputs import CheckedSheet, SheetFault

PHOTOS = tuple(Path(f"IMG_{number}.jpg") for number in (1, 2, 3))
SHARDS = tuple(Path(f"shard-{number}.jpg") for number in (1, 2, 3))
LOCKED = OpenBackupSnapshot(phase="locked", form="files", documents=1, signatures="verified")
PAGES_MISSING = OpenBackupSnapshot(
    phase="failed",
    form="files",
    problem=OpenProblem("SOURCE_PAGES_MISSING", "Some pages are missing", ""),
)


def photo(number: int, *, pages: int = 3) -> FileCodes:
    """One of the pages, with three codes each. On the last one, the third is the signature."""

    total = 3 * pages - 1
    places = frozenset(range(3 * (number - 1), min(total, 3 * number)))
    document = DocumentCodes(b"document", total, places)
    signatures = frozenset({b"document"} if number == pages else ())
    return FileCodes(Path(f"IMG_{number}.jpg"), 3, (document,), signatures=signatures)


def shard(number: int, fault: SheetFault | None = None) -> CheckedSheet:
    return CheckedSheet(
        file=SHARDS[number - 1],
        kind="passphrase",
        number=number,
        needed=2,
        total=3,
        fits=fault is None,
        words=f"Shard {number}",
        belongs_to="document" if fault is None else None,
        fault=fault,
    )


def opened(*numbers: int) -> OpenBackup:
    """A backup whose reader has told of these photos."""

    return opened_with(*(photo(number) for number in numbers))


def opened_with(*photos: FileCodes) -> OpenBackup:
    backup = OpenBackup()
    files = tuple(found.file for found in photos)
    backup.load(BackupSource("files", files))
    for step in (Expected(files), *photos, PagesRead((PageLayout(3, 3),))):
        backup.note(step)
    return backup


def store(backup: OpenBackup, found: OpenBackupSnapshot) -> None:
    assert backup.store(backup.reading(), found)


def load_shard(backup: OpenBackup, number: int, fault: SheetFault | None = None) -> CheckedSheet:
    """Load a shard in place of the wrong ones, and tell that it was read."""

    sheet = shard(number, fault)
    file = SHARDS[number - 1]
    backup.load_sheets([file])
    backup.note(Expected((file,), as_shards=True))
    backup.note(FileCodes(file, 1, sheets=(sheet,)))
    return sheet


def names(facts: PapersFacts) -> list[str]:
    return [paper.file.stem if paper.file else paper.words[0] for paper in facts.papers]


def test_the_papers_fill_in_with_every_step() -> None:
    backup = OpenBackup()
    backup.load(BackupSource("files", PHOTOS))
    seen = [[paper.state for paper in backup.papers("reading").papers]]

    for step in (Expected(PHOTOS), Began(PHOTOS[0]), photo(1)):
        backup.note(step)
        seen.append([paper.state for paper in backup.papers("reading").papers])

    assert seen == [
        [],
        ["waiting", "waiting", "waiting"],
        ["reading", "waiting", "waiting"],
        ["read", "waiting", "waiting"],
    ]
    assert backup.papers("reading").fact == "3 of 8 codes"


def test_a_locked_backup_is_gathered_and_waits_for_a_shard() -> None:
    backup = opened(1, 2, 3)
    store(backup, LOCKED)

    facts = backup.papers("locked")

    assert (facts.gathered, facts.pages, facts.title) == (True, 3, "Unlock")
    assert facts.places == ("any shard",)


def test_the_pages_stay_gathered_while_a_shard_is_read() -> None:
    backup = opened(1, 2, 3)
    store(backup, LOCKED)

    backup.load_sheets([SHARDS[0]])
    facts = backup.papers("reading")

    assert backup.snapshot is None
    assert facts.gathered
    assert names(facts) == ["IMG_1", "IMG_2", "IMG_3", "shard-1"]
    assert facts.papers[-1].state == "waiting"


@pytest.mark.parametrize(
    "problem", [None, "PASSPHRASE_DID_NOT_OPEN", "SHEETS_DID_NOT_OPEN", "SOURCE_NOT_SIGNED"]
)
def test_a_passphrase_unlocks_only_once_the_worker_says_so(problem: str | None) -> None:
    backup = opened(1, 2, 3)
    failed = OpenProblem(problem, "It didn't open", "") if problem else None
    store(backup, replace(LOCKED, problem=failed))

    backup.use_passphrase("zulu marmalade")
    before = backup.papers("reading")
    # A photo that changed on the disk is scanned again first.
    backup.note(Began(PHOTOS[0]))
    scanned = backup.papers("reading")
    backup.note(Unlocks(backup.reading(), LOCKED))
    then = backup.papers("reading")

    for facts in (before, scanned):
        assert facts.gathered and not facts.unlocking
        assert (facts.title, facts.fact, facts.doing) == ("Reading", "", "Still reading it")
    assert then.gathered and then.unlocking
    assert (then.title, then.fact, then.doing) == ("Unlocking", "slow on purpose", "Unlocking it")


def test_the_first_reading_goes_straight_on_to_unlock() -> None:
    backup = opened(1, 2, 3)
    first, second = load_shard(backup, 1), load_shard(backup, 2)
    before = backup.papers("reading")

    backup.note(Unlocks(backup.reading(), replace(LOCKED, sheets=(first, second))))
    facts = backup.papers("reading")

    assert (before.title, before.unlocking) == ("Reading", False)
    assert [paper.tone for paper in before.papers[-2:]] == ["quiet", "quiet"]
    assert facts.gathered and facts.unlocking
    assert (facts.title, facts.fact) == ("Unlocking", "slow on purpose")
    assert [paper.tone for paper in facts.papers[-2:]] == ["good", "good"]


def test_what_was_told_of_another_try_is_not_shown() -> None:
    backup = opened(1, 2, 3)
    backup.note(Unlocks(backup.reading(), LOCKED))
    assert backup.papers("reading").unlocking

    backup.load_sheets([SHARDS[0]])
    assert not backup.papers("reading").unlocking

    late = Unlocks(replace(backup.reading(), passphrase="zulu"), LOCKED)
    backup.note(late)
    assert not backup.papers("reading").unlocking


def test_nothing_unlocks_while_more_pages_are_only_looked_at() -> None:
    backup = opened(1, 2, 3)
    backup.use_passphrase("zulu marmalade")
    wrong = OpenProblem("PASSPHRASE_DID_NOT_OPEN", "This didn't open the backup", "")
    store(backup, replace(LOCKED, by_passphrase=True, problem=wrong))

    # The desk says "reading" while it looks at files that were chosen, before it adds them.
    backup.note(Unlocks(backup.reading(), LOCKED))
    facts = backup.papers("reading", looks_at_pages=True)
    assert facts.gathered and not facts.unlocking
    assert (facts.title, facts.fact, facts.doing) == ("Reading", "", "Still reading it")


def test_pages_that_are_taken_back_leave_nothing_behind() -> None:
    backup = opened(1, 2, 3)
    backup.use_passphrase("zulu marmalade")
    store(backup, replace(LOCKED, phase="open", by_passphrase=True))
    before = backup.reading().read_before
    other = FileCodes(Path("other.jpg"), 1, (DocumentCodes(b"other", 4, frozenset({0})),))

    backup.add_pages([other.file])
    backup.note(Expected((*PHOTOS, other.file)))
    backup.note(other)
    problem = OpenProblem("SOURCE_PAGES_MISSING", "Some pages are missing", "")
    store(backup, replace(PAGES_MISSING, problem=problem))
    backup.end_trial()

    assert backup.source == BackupSource("files", PHOTOS)
    assert backup.reading().read_before == before
    assert names(backup.papers("reading")) == ["IMG_1", "IMG_2", "IMG_3"]


@pytest.mark.parametrize("as_folder", [False, True], ids=["the file", "its folder"])
def test_a_page_that_was_loaded_as_a_shard_first_is_a_page_once_it_is_added(
    as_folder: bool,
) -> None:
    backup = opened(1, 2, 3)
    store(backup, LOCKED)
    update = [
        replace(photo(number), file=Path(f"update/u-{number}.jpg"), documents=(codes,))
        for number, codes in enumerate(
            (DocumentCodes(b"update", 5, places) for places in map(frozenset, ((0, 1, 2), (3, 4)))),
            start=1,
        )
    ]
    update[1] = replace(update[1], signatures=frozenset({b"update"}))
    mistake = update[0].file
    backup.load_sheets([mistake])
    backup.note(Expected((mistake,), as_shards=True))
    backup.note(update[0])
    wrong = CheckedSheet(file=mistake, words="No shard in it", fault="no_sheet")
    store(backup, replace(LOCKED, sheets=(wrong,)))
    assert backup.papers("locked").papers[-1].tone == "wrong"

    files = tuple(found.file for found in update)
    backup.add_pages([Path("update")] if as_folder else files)
    backup.note(Expected((*PHOTOS, *(() if as_folder else files))))
    for found in (*map(photo, (1, 2, 3)), *update):
        backup.note(Began(found.file))
        backup.note(found)
    backup.note(PagesRead((PageLayout(3, 3),)))
    assert backup.sheet_files == ()
    store(backup, replace(LOCKED, documents=2))

    facts = backup.papers("locked")
    assert names(facts) == ["IMG_1", "IMG_2", "IMG_3", "u-1", "u-2"]
    assert {paper.kind for paper in facts.papers} == {"page"}
    assert facts.pages == 5
    # It stays one when another shard is loaded.
    load_shard(backup, 1)
    assert names(backup.papers("reading"))[:5] == names(facts)


def test_a_wrong_shard_gives_way_to_the_next_one() -> None:
    backup = opened(1, 2, 3)
    store(backup, LOCKED)
    wrong = load_shard(backup, 1, "another_backup")
    store(backup, OpenBackupSnapshot(phase="locked", form="files", sheets=(wrong,)))

    refused = backup.papers("locked")
    load_shard(backup, 2)
    then = backup.papers("reading")

    assert (names(refused)[-1], refused.papers[-1].tone) == ("shard-1", "wrong")
    assert refused.places == ("any shard",)
    assert names(then) == ["IMG_1", "IMG_2", "IMG_3", "shard-2"]
    # It is good only once the backup has checked it.
    assert then.papers[-1].tone == "quiet"


def test_more_pages_begin_in_a_row_again() -> None:
    backup = opened(1, 2)
    store(backup, LOCKED)

    backup.add_pages(PHOTOS[2:])

    assert not backup.papers("reading").gathered


def test_missing_pages_are_shown_as_a_problem_and_stay_open_while_more_are_read() -> None:
    there, late = [photo(number, pages=5) for number in (1, 3, 4, 5)], photo(2, pages=5)
    backup = opened_with(*there)
    store(backup, PAGES_MISSING)

    problem = backup.papers("problem")
    backup.add_pages([PHOTOS[1]])
    backup.note(Expected((PHOTOS[1],)))
    reading = backup.papers("reading")
    backup.note(late)
    filled = backup.papers("reading")

    assert problem.asked == Asked("Page 2 is missing", "Add page 2")
    assert names(problem) == ["IMG_1", "page 2", "IMG_3", "IMG_4", "IMG_5"]
    assert names(reading) == ["IMG_1", "page 2", "IMG_3", "IMG_4", "IMG_5", "IMG_2"]
    assert not reading.wrong
    assert names(filled) == [f"IMG_{number}" for number in range(1, 6)]


@pytest.mark.parametrize(
    "code", ["SOURCE_UNREADABLE", "SOURCE_NOT_SIGNED", "PASSPHRASE_DID_NOT_OPEN"]
)
def test_no_other_problem_shows_papers(code: str) -> None:
    backup = opened(1, 3)
    problem = OpenProblem(code, "Something else", "")
    store(backup, OpenBackupSnapshot(phase="failed", form="files", problem=problem))

    assert backup.papers("problem") == PapersFacts()


def test_the_reader_gets_what_was_read_of_the_files_that_are_still_loaded() -> None:
    backup = opened(1, 2, 3)
    store(backup, LOCKED)
    wrong = load_shard(backup, 1, "another_backup")
    store(backup, OpenBackupSnapshot(phase="locked", form="files", sheets=(wrong,)))
    assert backup.reading().read_before.found_in(SHARDS[0]) is not None

    backup.load_sheets([SHARDS[1]])
    before = backup.reading().read_before

    assert before.found_in(SHARDS[0]) is None
    assert before.found_in(PHOTOS[0]) == photo(1)


def test_a_step_does_not_make_a_new_reading_necessary() -> None:
    backup = opened(1, 2, 3)
    store(backup, LOCKED)

    backup.note(Began(PHOTOS[0]))

    assert not backup.needs_reading
    assert backup.snapshot is LOCKED


def test_a_closed_backup_leaves_no_papers_behind() -> None:
    backup = opened(1, 2, 3)
    store(backup, LOCKED)

    backup.close()

    assert backup.papers("nothing") == TO_OPEN


def test_nothing_open_shows_what_a_backup_needs() -> None:
    facts = OpenBackup().papers("nothing")

    assert facts.needed is not None
    assert (facts.needed.pages, facts.needed.shards) == ("Every page", "Shards")
    assert facts.needed.passphrase == "Passphrase"
    assert facts == PapersFacts(title="Open a backup", needed=facts.needed)


def test_what_a_backup_needs_is_not_shown_once_one_is_loaded() -> None:
    backup = OpenBackup()
    backup.load(BackupSource("files", PHOTOS))
    assert backup.papers("reading") == PapersFacts(doing="Still reading it")

    for step in (Expected(PHOTOS), photo(1)):
        backup.note(step)
        assert backup.papers("reading").needed is None
    store(backup, LOCKED)
    assert backup.papers("locked").needed is None


@pytest.mark.parametrize("closed_between", [False, True])
def test_the_next_backup_begins_without_the_papers_of_the_last(closed_between: bool) -> None:
    backup = opened(1, 2, 3)
    store(backup, LOCKED)
    load_shard(backup, 1)
    last = backup.papers("reading")
    assert (last.gathered, last.pages, len(last.papers)) == (True, 3, 4)

    if closed_between:
        backup.close()
    backup.load(BackupSource("files", (Path("other.jpg"),)))

    # No paper, no place, no pile, no word and no count of the last one.
    assert backup.papers("reading") == PapersFacts(doing="Still reading it")
    assert backup.reading().read_before == ReadFiles()
    backup.note(Expected((Path("other.jpg"),)))
    assert names(backup.papers("reading")) == ["other"]
