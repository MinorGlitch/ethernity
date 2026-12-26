"""What the reader tells while it reads a backup, and which files it does not read again."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from unittest.mock import Mock

import pytest
from PIL import Image

from ethernity.encoding.framing import Frame
from ethernity.qr.codec import qr_bytes
from ethernity.tasks.backup_reader import read_backup
from ethernity.tasks.backup_snapshot import BackupSource, OpenBackupSnapshot, OpenStep, Unlocks
from ethernity.tasks.open_backup import OpenBackup
from ethernity.tasks.read_files import Began, Expected, FileCodes, PagesRead
from ethernity.tasks.recovery_inputs import SheetFault
from ethernity.workflows.recovery import frame_inputs
from tests.unit.small_backups import (
    PASSPHRASE,
    SmallBackup,
    small_backup,
    write_codes,
    write_scans,
)


@dataclass
class Told:
    """A backup that is read as a screen does it, and the steps that its last reading told."""

    backup: OpenBackup = field(default_factory=OpenBackup)
    steps: list[OpenStep] = field(default_factory=list)

    def read(self) -> OpenBackupSnapshot:
        self.steps = []
        reading = self.backup.reading()
        found = read_backup(replace(reading, tell=self._hear))
        assert self.backup.store(reading, found)
        return found

    def _hear(self, step: OpenStep) -> None:
        self.steps.append(step)
        self.backup.note(step)

    @property
    def order(self) -> list[str]:
        """The steps in a few words each."""

        return [_words_of(step) for step in self.steps]

    @property
    def read_files(self) -> dict[Path, FileCodes]:
        return {step.file: step for step in self.steps if isinstance(step, FileCodes)}


def _words_of(step: OpenStep) -> str:
    if isinstance(step, Expected):
        names = " ".join(file.name for file in step.files) or "nothing"
        return f"expects {names}{' as shards' if step.as_shards else ''}"
    if isinstance(step, PagesRead):
        return "has all pages"
    if isinstance(step, Unlocks):
        return "unlocks"
    return f"{'begins' if isinstance(step, Began) else 'has read'} {step.file.name}"


def told(source: BackupSource, *shards: Path) -> Told:
    opened = Told()
    opened.backup.load(source)
    opened.backup.add_sheets(shards)
    opened.read()
    return opened


@pytest.fixture(scope="module")
def backup() -> SmallBackup:
    return small_backup()


@pytest.fixture(scope="module")
def pictures(backup: SmallBackup, tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, ...]:
    """A picture for each of the three pages, and one of the signature."""

    folder = write_scans(tmp_path_factory.mktemp("pictures"), page=backup.signed)
    return tuple(sorted(folder.iterdir()))


@pytest.fixture
def pages(backup: SmallBackup, tmp_path: Path) -> BackupSource:
    """The whole backup as an export, for tests that are only about its shards."""

    return BackupSource("export", (write_codes(tmp_path / "pages.txt", backup.signed),))


@pytest.fixture
def scans(monkeypatch: pytest.MonkeyPatch) -> Iterator[Mock]:
    """Counts how often pictures are scanned."""

    scan = Mock(wraps=frame_inputs.scan_qr_payloads_with_sources)
    monkeypatch.setattr(frame_inputs, "scan_qr_payloads_with_sources", scan)
    yield scan


def shard_file(folder: Path, name: str, *frames: Frame) -> Path:
    return write_codes(folder / name, frames)


def test_every_photo_is_told_before_and_after_it_is_read(
    backup: SmallBackup, pictures: tuple[Path, ...], scans: Mock
) -> None:
    opened = told(BackupSource("files", pictures))

    assert opened.order == [
        "expects page-1.png page-2.png page-3.png page-4.png",
        *(f"{step} page-{n}.png" for n in (1, 2, 3, 4) for step in ("begins", "has read")),
        "has all pages",
        "expects nothing as shards",
    ]
    found = [opened.read_files[picture] for picture in pictures]
    assert [item.frames for item in found] == [(frame,) for frame in backup.signed]
    assert [sorted(places.places) for item in found for places in item.documents] == [[0], [1], [2]]
    assert scans.call_count == 1


def test_the_files_of_a_folder_are_told_as_they_come(pictures: tuple[Path, ...]) -> None:
    opened = told(BackupSource("folder", (pictures[0].parent,)))

    assert opened.order[:3] == ["expects nothing", "begins page-1.png", "has read page-1.png"]
    assert tuple(opened.read_files) == pictures


@pytest.mark.parametrize("in_folder", [False, True], ids=["files", "a folder"])
def test_no_file_waits_or_lies_there_twice_at_the_end(
    pictures: tuple[Path, ...], in_folder: bool
) -> None:
    folder = pictures[0].parent
    opened = told(
        BackupSource("folder", (folder,)) if in_folder else BackupSource("files", pictures)
    )

    read = opened.backup.reading().read_before

    assert [(item.file, item.state) for item in read.files] == [
        (picture, "read") for picture in pictures
    ]


def test_a_backup_is_read_the_same_when_nobody_listens(pages: BackupSource) -> None:
    opened = OpenBackup()
    opened.load(pages)

    assert read_backup(opened.reading()) == told(pages).backup.snapshot


def test_a_missing_page_is_counted_without_a_second_scan(
    pictures: tuple[Path, ...], scans: Mock
) -> None:
    opened = told(BackupSource("files", pictures[1:]))

    problem = opened.backup.papers("problem").asked
    snapshot = opened.backup.snapshot
    assert snapshot is not None and snapshot.problem is not None
    assert snapshot.problem.words == "Some pages are missing"
    assert snapshot.problem.detail == "2 of 3 codes found. The backup needs every page."
    # No design prints one code on each page, so nobody knows which page it is.
    assert problem is not None and problem.button == "Add the missing pages"
    assert scans.call_count == 1


def test_a_missing_page_can_be_added(pictures: tuple[Path, ...]) -> None:
    opened = told(BackupSource("files", pictures[1:]))

    opened.backup.add_pages(pictures[:1])

    assert opened.read().phase == "locked"
    papers = opened.backup.papers("locked").papers
    # The signature has a page of its own here.
    assert [paper.words[0] for paper in papers] == [*["1 code"] * 3, "signature"]
    assert all(paper.kind != "gap" for paper in papers)


def test_shards_are_told_as_shards(
    backup: SmallBackup, pages: BackupSource, tmp_path: Path
) -> None:
    one = shard_file(tmp_path, "one.txt", backup.sheets()[0])

    opened = told(pages, one)

    assert opened.order == ["expects one.txt as shards", "begins one.txt", "has read one.txt"]
    (sheet,) = opened.read_files[one].sheets
    assert (sheet.kind, sheet.number, sheet.needed, sheet.total) == ("passphrase", 1, 2, 3)


def test_a_shard_that_was_read_before_is_not_read_again(
    backup: SmallBackup, pages: BackupSource, tmp_path: Path
) -> None:
    sheets = backup.sheets(needed=3, total=3)
    one, two = (shard_file(tmp_path, f"{n}.txt", sheets[n - 1]) for n in (1, 2))
    opened = told(pages, one)

    opened.backup.add_sheets([two])
    found = opened.read()

    assert opened.order == ["expects 1.txt 2.txt as shards", "begins 2.txt", "has read 2.txt"]
    assert [(sheet.file, sheet.fits) for sheet in found.sheets] == [(one, True), (two, True)]
    assert found.needs == "1 more shard needed: 3"


def test_a_shard_that_changed_or_is_gone_is_read_again(
    backup: SmallBackup, pages: BackupSource, tmp_path: Path
) -> None:
    sheets = backup.sheets(needed=3, total=3)
    changed, gone = (shard_file(tmp_path, f"{n}.txt", sheets[n - 1]) for n in (1, 2))
    opened = told(pages, changed, gone)
    shard_file(tmp_path, changed.name, sheets[2])
    gone.unlink()

    opened.backup.use_passphrase("not the right one")
    opened.backup.add_sheets([changed, gone])
    found = opened.read()

    assert "begins 1.txt" in opened.order and "begins 2.txt" in opened.order
    assert [(sheet.file, sheet.number, sheet.fault) for sheet in found.sheets] == [
        (changed, 3, None),
        (gone, None, "not_opened"),
    ]


def test_a_shard_that_could_not_be_read_is_tried_again(
    backup: SmallBackup, pages: BackupSource, tmp_path: Path
) -> None:
    file, two = tmp_path / "one.txt", shard_file(tmp_path, "two.txt", backup.sheets()[1])
    file.write_text("to be or not to be\n", encoding="utf-8")
    opened = told(pages, file)

    opened.backup.add_sheets([two])
    opened.read()

    assert "begins one.txt" in opened.order


def test_the_shards_of_another_backup_are_read_anew(
    backup: SmallBackup, pages: BackupSource, tmp_path: Path
) -> None:
    one = shard_file(tmp_path, "one.txt", backup.sheets()[0])
    opened = told(pages, one)

    opened.backup.load(pages)
    opened.backup.add_sheets([one])
    opened.read()

    assert "begins one.txt" in opened.order


@pytest.fixture
def unusable(backup: SmallBackup, tmp_path: Path) -> dict[str, Path]:
    """Files that were loaded as shards by mistake."""

    blank, broken = tmp_path / "blank.png", tmp_path / "broken.png"
    Image.new("L", (200, 200), 255).save(blank)
    broken.write_bytes(b"not a picture")
    text = tmp_path / "text.txt"
    text.write_text("to be or not to be\n", encoding="utf-8")
    return {
        "blank": blank,
        "broken": broken,
        "gone": tmp_path / "gone.png",
        "page": shard_file(tmp_path, "page.txt", backup.original.pages[0]),
        "text": text,
    }


@pytest.mark.parametrize(
    ("name", "fault", "words"),
    [
        ("gone", "not_opened", "This file can't be opened"),
        ("blank", "no_sheet", "No shard in it"),
        ("page", "no_sheet", "No shard in it"),
        ("broken", "not_read", "This shard can't be read"),
        ("text", "not_read", "This shard can't be read"),
    ],
)
def test_a_file_that_is_no_shard_says_why(
    pages: BackupSource, unusable: dict[str, Path], name: str, fault: SheetFault, words: str
) -> None:
    file = unusable[name]

    opened = told(pages, file)

    assert opened.order[1:] == [f"begins {file.name}", f"has read {file.name}"]
    assert opened.read_files[file].sheets == ()
    snapshot = opened.backup.snapshot
    assert snapshot is not None and snapshot.phase == "locked"
    assert [(sheet.file, sheet.fault, sheet.words, sheet.fits) for sheet in snapshot.sheets] == [
        (file, fault, words, False)
    ]


def test_a_shard_of_another_backup_has_that_fault(pages: BackupSource, tmp_path: Path) -> None:
    wrong = shard_file(tmp_path, "wrong.txt", small_backup(seed=b"o" * 32).sheets()[0])

    snapshot = told(pages, wrong).backup.snapshot

    assert snapshot is not None
    assert [sheet.fault for sheet in snapshot.sheets] == ["another_backup"]


def test_a_shard_that_was_changed_has_that_fault(
    backup: SmallBackup, pages: BackupSource, tmp_path: Path
) -> None:
    changed = shard_file(tmp_path, "changed.txt", backup.changed_sheet())

    snapshot = told(pages, changed).backup.snapshot

    assert snapshot is not None
    assert [sheet.fault for sheet in snapshot.sheets] == ["not_verified"]


def test_a_shard_of_another_set_has_that_fault(
    backup: SmallBackup, pages: BackupSource, tmp_path: Path
) -> None:
    right = shard_file(tmp_path, "right.txt", *backup.sheets(needed=3, total=5)[:2])
    old = shard_file(tmp_path, "old.txt", backup.sheets()[0])

    snapshot = told(pages, right, old).backup.snapshot

    assert snapshot is not None
    assert [(sheet.file, sheet.fault) for sheet in snapshot.sheets] == [
        (right, None),
        (right, None),
        (old, "another_set"),
    ]


@pytest.mark.parametrize("way", ["shards", "the passphrase"])
def test_the_unlocking_is_told_with_the_shards_that_were_checked(
    backup: SmallBackup, pages: BackupSource, tmp_path: Path, way: str
) -> None:
    opened = Told()
    opened.backup.load(pages)
    if way == "shards":
        opened.backup.add_sheets([shard_file(tmp_path, "both.txt", *backup.sheets()[:2])])
    else:
        opened.backup.use_passphrase(PASSPHRASE)

    assert opened.read().phase == "open"

    (step,) = [step for step in opened.steps if isinstance(step, Unlocks)]
    assert opened.steps[-1] is step
    assert (step.found.phase, step.found.problem) == ("locked", None)
    assert [sheet.fits for sheet in step.found.sheets] == [True] * (2 if way == "shards" else 0)


def test_a_backup_that_stays_locked_is_never_told_to_unlock(pages: BackupSource) -> None:
    assert "unlocks" not in told(pages).order


# Files that are no pages. What is wrong is told from what the core read.


@pytest.fixture
def cut_off(pictures: tuple[Path, ...], tmp_path: Path) -> Path:
    """A photo whose copy was not finished."""

    file = tmp_path / "cut-off.png"
    file.write_bytes(pictures[0].read_bytes()[:60])
    return file


def problem_of(opened: Told) -> tuple[str, str]:
    snapshot = opened.backup.snapshot
    assert snapshot is not None and snapshot.problem is not None
    return snapshot.problem.code, snapshot.problem.detail


def test_a_file_that_was_cut_off_is_named(
    pictures: tuple[Path, ...], cut_off: Path, scans: Mock
) -> None:
    opened = told(BackupSource("files", (pictures[1], cut_off, pictures[2])))

    assert problem_of(opened) == (
        "SOURCE_UNREADABLE",
        "cut-off.png can't be read. It may be damaged, or not be a scan at all.",
    )
    assert opened.read_files[cut_off].fault == "not_read"
    assert opened.order[-2:] == ["begins cut-off.png", "has read cut-off.png"]
    assert scans.call_count == 1


def test_a_photo_without_codes_is_no_page_of_a_backup(
    pictures: tuple[Path, ...], tmp_path: Path, scans: Mock
) -> None:
    blank = tmp_path / "blank.png"
    Image.new("L", (200, 200), 255).save(blank)

    opened = told(BackupSource("files", (*pictures[1:], blank)))

    assert problem_of(opened) == (
        "SOURCE_WITHOUT_CODES",
        "No codes were found in blank.png. "
        "Open the pages without it, or with a sharper photo of it.",
    )
    assert opened.read_files[blank].fault is None
    assert scans.call_count == 1


def test_a_broken_file_in_a_folder_is_named_without_the_folder(
    backup: SmallBackup, tmp_path: Path, scans: Mock
) -> None:
    folder = write_scans(tmp_path / "will", page=backup.signed[1:])
    (folder / "zz-notes.pdf").write_bytes(b"%PDF-1.4 and nothing else")

    opened = told(BackupSource("folder", (folder,)))

    code, detail = problem_of(opened)
    assert code == "SOURCE_UNREADABLE"
    assert detail.startswith("zz-notes.pdf can't be read.")
    assert str(folder) not in detail
    assert scans.call_count == 1


def test_a_code_of_something_else_is_not_told_as_a_missing_page(
    pictures: tuple[Path, ...], tmp_path: Path, scans: Mock
) -> None:
    ticket = tmp_path / "ticket.png"
    ticket.write_bytes(qr_bytes("https://example.org", scale=4))

    opened = told(BackupSource("files", (*pictures[1:], ticket)))

    assert problem_of(opened) == (
        "SOURCE_UNREADABLE",
        "ticket.png has a code that is not from a backup. Open the pages without it.",
    )
    assert scans.call_count == 1


def test_a_single_photo_without_codes_can_be_a_recovery_guide(tmp_path: Path) -> None:
    blank = tmp_path / "blank.png"
    Image.new("L", (200, 200), 255).save(blank)

    code, detail = problem_of(told(BackupSource("files", (blank,))))

    assert code == "SOURCE_WITHOUT_CODES"
    assert detail.startswith("A recovery guide has no codes to scan.")


def test_missing_pages_with_the_signature_apart_are_scanned_once(
    backup: SmallBackup, pictures: tuple[Path, ...], tmp_path: Path, scans: Mock
) -> None:
    signature = tmp_path / "signature.txt"
    signature.write_text("no signature\n", encoding="utf-8")
    source = BackupSource("files", pictures[1:3], signature_text=signature)

    assert problem_of(told(source))[0] == "SOURCE_PAGES_MISSING"
    assert scans.call_count == 1


def test_a_photo_that_left_the_folder_is_forgotten(backup: SmallBackup, tmp_path: Path) -> None:
    folder = write_scans(tmp_path / "will", page=backup.signed)
    opened = told(BackupSource("folder", (folder,)))
    stray = folder / "page-4.png"
    stray.rename(tmp_path / "elsewhere.png")

    opened.read()

    assert stray not in [item.file for item in opened.backup.reading().read_before.files]
