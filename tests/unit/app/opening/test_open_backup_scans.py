"""A file of the opened backup is scanned once, and again only when it changed.

The files are real, with real codes. ``CountedScans`` counts every scan of one.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from shutil import copyfile
from threading import Event, Thread

import pytest

from ethernity.app.desk.opening import scanned_files
from ethernity.app.desk.opening.backup_files import PagesToAdd, check_pages
from ethernity.app.desk.opening.backup_reader import read_backup
from ethernity.app.desk.opening.backup_snapshot import BackupSource, OpenBackupSnapshot, OpenStep
from ethernity.app.desk.opening.open_backup import OpenBackup
from ethernity.app.desk.opening.read_files import Began, FileCodes
from ethernity.app.desk.panels.add_facts import UpdateFolderCheck, check_update_folder
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.encoding.framing import Frame, encode_frame
from ethernity.jobs.restore.service import RestoreRequest
from ethernity.jobs.shared.events import Event as JobEvent, Scanned, event_session
from ethernity.jobs.shared.source_files import source_files_version
from tests.support.backups import PASSPHRASE, SmallBackup, small_backup, write_codes, write_scans
from tests.support.counting import CountedScans, write_pdf, write_picture

pytestmark = pytest.mark.slow

PATIENCE = 30
PAGES = ("page-1.png", "page-2.png", "page-3.png", "page-4.png")


@dataclass
class Opened:
    """A backup that is loaded and read as the desk does it, and what its readings told."""

    backup: OpenBackup = field(default_factory=OpenBackup)
    steps: list[OpenStep] = field(default_factory=list)
    words: list[str] = field(default_factory=list)

    def read(self) -> OpenBackupSnapshot:
        """Read until nothing is left to read, as a refused addition needs another reading."""

        while self.backup.needs_reading:
            self.read_again()
            words = self.backup.end_trial()
            if words is not None:
                self.words.append(words)
        assert self.backup.snapshot is not None
        return self.backup.snapshot

    def read_again(self) -> OpenBackupSnapshot:
        """Read once, whether or not that is necessary."""

        self.steps = []
        reading = self.backup.reading()
        found = read_backup(replace(reading, tell=self._hear))
        self.backup.forget_lost_scans()
        assert self.backup.store(reading, found)
        return found

    def _hear(self, step: OpenStep) -> None:
        self.steps.append(step)
        self.backup.note(step)


def opened(source: BackupSource, passphrase: str | None = None) -> Opened:
    desk = Opened()
    desk.backup.load(source)
    desk.backup.use_passphrase(passphrase)
    desk.read()
    return desk


def files_in(folder: Path) -> BackupSource:
    return BackupSource("files", tuple(sorted(folder.iterdir())))


def once(*names: str) -> dict[str, int]:
    return dict.fromkeys(names, 1)


def rewrite(path: Path, *frames: Frame) -> None:
    """Put another picture in the place of this one, with these codes or none."""

    write_picture(path.with_name("new.png"), *map(encode_frame, frames)).replace(path)


@pytest.fixture(scope="module")
def small() -> SmallBackup:
    return small_backup(updates=1)


@pytest.fixture(scope="module")
def update_pdf(small: SmallBackup, tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = tmp_path_factory.mktemp("later")
    return write_pdf(folder / "later.pdf", map(encode_frame, small.updates[0].signed))


@pytest.fixture
def later(update_pdf: Path, tmp_path: Path) -> Path:
    return copyfile(update_pdf, tmp_path / update_pdf.name)


def test_only_the_new_page_is_scanned_when_one_is_added_to_a_folder(
    pages: Path, later: Path, scans: CountedScans
) -> None:
    desk = opened(BackupSource("folder", (pages,)))
    assert scans.counts == once(*PAGES)

    desk.backup.add_pages([later])

    assert desk.read().documents == 2
    assert scans.counts == once(*PAGES, "later.pdf")


def test_only_the_page_that_changed_is_scanned_again_with_the_new_one(
    small: SmallBackup, pages: Path, later: Path, scans: CountedScans
) -> None:
    desk = opened(files_in(pages))
    rewrite(pages / "page-2.png", small.original.pages[1])

    desk.backup.add_pages([later])

    assert desk.read().documents == 2
    assert scans.counts == once(*PAGES, "later.pdf") | {"page-2.png": 2}


def test_shards_that_are_loaded_one_by_one_are_scanned_once_each(
    small: SmallBackup, pages: Path, tmp_path: Path, scans: CountedScans
) -> None:
    folder = write_scans(tmp_path / "shards", shard=small.sheets(needed=2, total=3))
    desk = opened(files_in(pages))

    phases = []
    for shard in sorted(folder.iterdir()):
        desk.backup.load_sheets([shard])
        phases.append(desk.read().phase)

    assert phases == ["locked", "open", "open"]
    assert scans.counts == once(*PAGES, "shard-1.png", "shard-2.png", "shard-3.png")


def test_allowing_unsigned_pages_scans_nothing_again(
    small: SmallBackup, tmp_path: Path, scans: CountedScans
) -> None:
    folder = write_scans(tmp_path / "unsigned", page=small.original.pages)
    desk = opened(files_in(folder), PASSPHRASE)
    assert desk.read().phase == "locked"

    desk.backup.allow_unsigned_pages(True)

    found = desk.read()
    assert (found.phase, found.unsigned) == ("open", True)
    assert scans.counts == once(*PAGES[:3])


def test_a_refused_file_without_codes_does_not_cost_another_scan_of_the_open_pages(
    pages: Path, later: Path, blank: Path, scans: CountedScans
) -> None:
    desk = opened(files_in(pages), PASSPHRASE)

    desk.backup.add_pages([later, blank])

    assert desk.read().phase == "open"
    assert desk.words == ["One of these files has no codes. Nothing is added."]
    assert scans.counts == once(*PAGES, "later.pdf", "blank.png")


def test_an_update_that_is_found_in_its_folder_and_loaded_is_scanned_once(
    small: SmallBackup, pages: Path, tmp_path: Path, scans: CountedScans
) -> None:
    folder = write_scans(tmp_path / "update-01", new=small.updates[0].signed)
    desk = opened(files_in(pages), PASSPHRASE)

    found = desk.backup.keeping_scans(partial(check_update_folder, folder))()
    desk.backup.add_pages(found.pages)

    assert found.pages == (folder,)
    assert desk.read().documents == 2
    assert scans.counts == once(*PAGES, *(path.name for path in folder.iterdir()))


def test_a_copy_of_a_task_shares_what_was_scanned(
    pages: Path, later: Path, scans: CountedScans
) -> None:
    """A run works on a deep copy of the task, and a second try on another one."""

    desk = opened(files_in(pages))
    state = restoring(desk)
    copies = [state.model_copy(deep=True), state.model_copy(deep=True)]

    for copy in copies:
        copy.inputs.source_paths = [*copy.inputs.source_paths, later]
        assert copy.assess_source() is not None

    assert scans.counts == once(*PAGES, "later.pdf")


def restoring(desk: Opened) -> RestoreRequest:
    state = RestoreRequest(config_path=DEFAULT_CONFIG_PATH)
    desk.backup.activate("restore", state)
    return state


# What must be scanned again


def test_a_page_that_was_rewritten_is_read_as_it_is_now(pages: Path, scans: CountedScans) -> None:
    desk = opened(files_in(pages))
    rewrite(pages / "page-2.png")

    problem = desk.read_again().problem

    assert problem is not None
    assert problem.detail.startswith("No codes were found in page-2.png.")
    assert scans.counts["page-2.png"] == 2


def test_a_shard_that_was_rewritten_is_read_as_it_is_now(
    small: SmallBackup, pages: Path, tmp_path: Path, scans: CountedScans
) -> None:
    sheets = small.sheets()
    shard = write_scans(tmp_path / "shards", shard=sheets[:1]) / "shard-1.png"
    desk = opened(files_in(pages))
    desk.backup.load_sheets([shard])
    assert [sheet.number for sheet in desk.read().sheets] == [1]
    rewrite(shard, sheets[2])

    found = desk.read_again()

    assert [sheet.number for sheet in found.sheets] == [3]
    assert scans.counts["shard-1.png"] == 2


def test_a_file_that_could_not_be_scanned_is_tried_again_and_has_the_same_problem(
    small: SmallBackup, pages: Path, scans: CountedScans
) -> None:
    bad = pages / "page-2.png"
    bad.write_bytes(b"no picture")
    desk = opened(files_in(pages))
    before = desk.read()

    after = desk.read_again()

    assert before.problem is not None and after == before
    assert before.problem.detail.startswith("page-2.png can't be read.")
    assert scans.counts["page-2.png"] == 2
    rewrite(bad, small.original.pages[1])
    assert desk.read_again().phase == "locked"


def test_a_file_without_codes_is_refused_each_time(
    pages: Path, blank: Path, scans: CountedScans
) -> None:
    """Whether it is scanned again is left open. It was read, but there was nothing in it."""

    desk = opened(BackupSource("files", (*files_in(pages).paths, blank)))
    before = desk.read()

    assert before.problem is not None
    assert before.problem.detail.startswith("No codes were found in blank.png.")
    assert desk.read_again() == before


def test_a_page_that_changes_while_it_is_scanned_is_scanned_again(
    pages: Path, scans: CountedScans
) -> None:
    changing = pages / "page-2.png"
    scans.after_the_next(changing, lambda: rewrite(changing))
    desk = opened(files_in(pages))
    assert desk.read().phase == "failed"

    problem = desk.read_again().problem

    assert problem is not None
    assert problem.detail.startswith("No codes were found in page-2.png.")
    # The first reading looks again too, as it sees the change before it assembles the pages.
    assert scans.counts["page-2.png"] >= 2


def test_a_shard_that_changes_while_it_is_scanned_is_scanned_again(
    small: SmallBackup, pages: Path, tmp_path: Path, scans: CountedScans
) -> None:
    sheets = small.sheets()
    shard = write_scans(tmp_path / "shards", shard=sheets[:1]) / "shard-1.png"
    scans.after_the_next(shard, lambda: rewrite(shard, sheets[2]))
    desk = opened(files_in(pages))
    desk.backup.load_sheets([shard])
    desk.read()

    found = desk.read_again()

    assert [sheet.number for sheet in found.sheets] == [3]
    assert scans.counts["shard-1.png"] == 2


def test_a_shard_that_is_no_longer_loaded_is_forgotten(
    small: SmallBackup, pages: Path, tmp_path: Path, scans: CountedScans
) -> None:
    """Nothing that a shard holds stays in memory longer than the shard is loaded."""

    stray = small_backup(seed=b"o" * 32).sheets()[:1]
    folder = write_scans(tmp_path / "shards", right=small.sheets()[:1], stray=stray)
    desk = opened(files_in(pages))

    loaded = []
    for name in ("stray-1.png", "right-1.png", "stray-1.png"):
        desk.backup.load_sheets([folder / name])
        desk.read()
        loaded.append([path.name for path in desk.backup.sheet_files])

    assert loaded == [["stray-1.png"], ["right-1.png"], ["right-1.png", "stray-1.png"]]
    assert scans.counts["stray-1.png"] == 2


def test_a_shard_that_is_gone_is_forgotten_with_the_next_reading(
    small: SmallBackup, pages: Path, tmp_path: Path, scans: CountedScans
) -> None:
    """It comes back with the same version when its folder does. So only a new scan shows it."""

    shards = write_scans(tmp_path / "shards", shard=small.sheets()[:1])
    desk = opened(files_in(pages))
    desk.backup.load_sheets([shards / "shard-1.png"])
    assert [sheet.number for sheet in desk.read().sheets] == [1]

    away = shards.rename(tmp_path / "away")
    desk.read_again()
    away.rename(shards)

    assert [sheet.number for sheet in desk.read_again().sheets] == [1]
    assert scans.counts["shard-1.png"] == 2


def test_an_exported_shard_that_is_no_longer_loaded_is_forgotten_too(
    small: SmallBackup, pages: Path, tmp_path: Path
) -> None:
    stray = write_codes(tmp_path / "stray.txt", small_backup(seed=b"o" * 32).sheets()[:1])
    right = write_codes(tmp_path / "right.txt", small.sheets()[:1])
    desk = opened(files_in(pages))

    for shard in (stray, right, stray):
        desk.backup.load_sheets([shard])
        desk.read()

    assert [step.file for step in desk.steps if isinstance(step, Began)] == [stray]


def test_a_shard_that_was_refused_among_new_pages_is_forgotten(
    pages: Path, later: Path, tmp_path: Path, scans: CountedScans
) -> None:
    """The backup goes back to what was known, without another reading."""

    stray = small_backup(seed=b"o" * 32).sheets()[:1]
    others = write_scans(tmp_path / "others", stray=stray)
    desk = opened(files_in(pages), PASSPHRASE)

    stray_page = others / "stray-1.png"
    desk.backup.add_pages([stray_page])
    assert desk.read().phase == "open"
    assert desk.words == ["Shard 1 of another backup. Nothing is added."]
    assert restoring(desk).assess_source() is not None
    assert scans.counts == once(*PAGES, "stray-1.png")

    desk.backup.add_pages([stray_page, later])
    assert desk.read().phase == "open"

    assert scans.counts == once(*PAGES, "later.pdf") | {"stray-1.png": 2}


def test_a_folder_that_was_refused_before_it_was_added_is_forgotten(
    small: SmallBackup, pages: Path, tmp_path: Path, scans: CountedScans
) -> None:
    """One bad file refuses the folder. The shards in it that were scanned before go too."""

    folder = write_scans(tmp_path / "shards", shard=small.sheets(needed=2, total=3))
    (folder / "torn.png").write_bytes(b"no picture")
    desk = opened(files_in(pages))

    assert desk.backup.keeping_scans(partial(check_pages, [folder]))().usable == ()
    desk.backup.load_sheets([folder / "shard-1.png"])
    desk.read()

    assert scans.counts == once(*PAGES, "shard-1.png", "shard-2.png", "shard-3.png", "torn.png") | {
        "shard-1.png": 2
    }


def stop_after_scan(desk: Opened, page: Path) -> None:
    def stopped() -> PagesToAdd:
        check_pages([page])
        raise InterruptedError

    with pytest.raises(InterruptedError):
        desk.backup.keeping_scans(stopped)()


def test_a_look_that_was_stopped_leaves_nothing(
    pages: Path, later: Path, scans: CountedScans
) -> None:
    desk = opened(files_in(pages))
    stop_after_scan(desk, later)

    desk.backup.add_pages([later])
    desk.read()

    assert scans.counts == once(*PAGES) | {"later.pdf": 2}


def test_a_refused_look_takes_nothing_from_the_open_backup_or_from_another_look(
    pages: Path, later: Path, scans: CountedScans
) -> None:
    """The dialog for new pages and the folder of the update can be looked at together."""

    (pages / "torn.png").write_bytes(b"no picture")
    intact = tuple(pages / name for name in PAGES)
    desk = opened(BackupSource("files", intact))

    def look() -> PagesToAdd:
        found = check_pages([later])
        assert desk.backup.keeping_scans(partial(check_pages, [pages]))().usable == ()
        return found

    desk.backup.keeping_scans(look)()
    desk.backup.add_pages([later])
    desk.read()

    assert scans.counts == once(*PAGES, "torn.png", "later.pdf")


def test_a_look_that_was_stopped_leaves_nothing_while_another_goes_on(
    small: SmallBackup, pages: Path, tmp_path: Path, scans: CountedScans
) -> None:
    """Each look takes back what it scanned itself, and leaves the other its pages."""

    folder = write_scans(tmp_path / "shards", shard=small.sheets(needed=2, total=3))
    stopped, other = (folder / f"shard-{number}.png" for number in (1, 2))
    desk = opened(files_in(pages))

    def look() -> PagesToAdd:
        found = check_pages([other])
        stop_after_scan(desk, stopped)
        return found

    assert desk.backup.keeping_scans(look)().usable == (other,)
    desk.backup.load_sheets([stopped, other])
    desk.read()

    assert scans.counts == once(*PAGES, "shard-2.png") | {"shard-1.png": 2}


def test_a_look_that_was_stopped_leaves_another_one_the_same_pages(
    pages: Path, later: Path, scans: CountedScans
) -> None:
    desk = opened(files_in(pages))

    def look() -> PagesToAdd:
        found = check_pages([later])
        stop_after_scan(desk, later)
        return found

    assert desk.backup.keeping_scans(look)().usable == (later,)
    desk.backup.add_pages([later])

    assert desk.read().documents == 2
    assert scans.counts == once(*PAGES, "later.pdf")


@pytest.mark.parametrize(("timing", "expected"), [("during", 1), ("after", 2)])
def test_a_reading_keeps_only_the_pages_still_being_checked(
    small: SmallBackup,
    pages: Path,
    later: Path,
    tmp_path: Path,
    scans: CountedScans,
    timing: str,
    expected: int,
) -> None:
    """A shard loads either during a page check or after the check has finished."""
    shard = write_scans(tmp_path / "shards", shard=small.sheets()[:1]) / "shard-1.png"
    desk = opened(files_in(pages))

    def load_shard() -> None:
        desk.backup.load_sheets([shard])
        desk.read()

    def look() -> PagesToAdd:
        found = check_pages([later])
        if timing == "during":
            load_shard()
        return found

    assert desk.backup.keeping_scans(look)().usable == (later,)
    if timing == "after":
        load_shard()
    desk.backup.add_pages([later])
    assert desk.read().documents == 2
    assert scans.counts == once(*PAGES, "shard-1.png") | {"later.pdf": expected}


def test_two_looks_at_a_refused_folder_leave_nothing(
    small: SmallBackup, pages: Path, tmp_path: Path, scans: CountedScans
) -> None:
    """A look that ends within another one at the same folder. Both find the bad file."""

    folder = write_scans(tmp_path / "shards", shard=small.sheets(needed=2, total=3))
    (folder / "torn.png").write_bytes(b"no picture")
    desk = opened(files_in(pages))
    look = partial(check_update_folder, folder)

    def look_twice() -> UpdateFolderCheck:
        desk.backup.keeping_scans(look)()
        return look()

    assert desk.backup.keeping_scans(look_twice)().usable == ()
    before = scans.counts["shard-1.png"]
    desk.backup.load_sheets([folder / "shard-1.png"])
    desk.read()

    assert scans.counts["shard-1.png"] == before + 1


def test_a_page_that_changed_after_the_look_is_scanned_again_when_it_is_loaded(
    small: SmallBackup, pages: Path, later: Path, scans: CountedScans
) -> None:
    desk = opened(files_in(pages), PASSPHRASE)
    assert desk.backup.keeping_scans(partial(check_pages, [later]))().usable == (later,)
    other = small_backup(updates=1, seed=b"o" * 32).updates[0].signed
    write_pdf(later.with_name("other.pdf"), map(encode_frame, other)).replace(later)

    desk.backup.add_pages([later])

    assert desk.read().documents == 1
    assert desk.words
    assert scans.counts == once(*PAGES) | {"later.pdf": 2}


def test_taking_over_a_reading_looks_at_no_file(
    pages: Path, scans: CountedScans, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``store`` is called on the thread of the screen, where a slow disk would stop everything."""

    looked_at: list[str] = []

    def noted(paths: Iterable[str | Path | None]) -> str:
        files = tuple(paths)
        looked_at.extend(Path(file).name for file in files if file is not None)
        return source_files_version(files)

    desk = opened(files_in(pages))
    reading = desk.backup.reading()
    found = read_backup(reading)
    monkeypatch.setattr(scanned_files, "source_files_version", noted)

    assert desk.backup.store(reading, found)
    in_store = tuple(looked_at)
    looked_at.clear()
    desk.backup.keeping_scans(partial(check_pages, [pages / "page-1.png"]))()

    assert looked_at, "What asks for a kept scan looks at the file, and that is counted here"
    assert in_store == ()
    assert scans.counts == once(*PAGES)


@pytest.mark.usefixtures("scans")
def test_only_the_codes_of_an_exported_shard_are_kept_with_what_the_screen_is_told(
    small: SmallBackup, pages: Path, tmp_path: Path
) -> None:
    """Those of a scan are in the store already, and nobody would read a second copy."""

    sheets = small.sheets(needed=3, total=3)
    scanned = write_scans(tmp_path / "shards", shard=sheets[:1]) / "shard-1.png"
    exported = write_codes(tmp_path / "shard.txt", sheets[1:2])
    desk = opened(files_in(pages))
    desk.backup.load_sheets([scanned, exported])
    assert [sheet.fits for sheet in desk.read().sheets] == [True, True]

    kept = {item.file: item.found for item in desk.backup.reading().read_before.files}

    assert {file.name: len(found.frames) for file, found in kept.items() if found is not None} == {
        **dict.fromkeys((*PAGES, "shard-1.png"), 0),
        "shard.txt": 1,
    }


@pytest.mark.skipif(os.name == "nt", reason="links need a right of their own there")
def test_a_page_that_became_a_link_is_refused_each_time(
    pages: Path, later: Path, tmp_path: Path, scans: CountedScans
) -> None:
    """The link leads to the page that was read before, and is refused all the same."""

    desk = opened(files_in(pages))
    page, moved = pages / "page-2.png", tmp_path / "moved.png"
    page.rename(moved)
    page.symlink_to(moved)
    desk.backup.add_pages([later])

    before = desk.read()
    after = desk.read_again()

    assert (before.phase, after.phase) == ("failed", "failed")
    assert before.problem is not None and after.problem == before.problem
    assert before.problem.words == "These pages can't be read"
    assert scans.counts["page-2.png"] == 1


def test_a_backup_that_is_opened_again_is_scanned_again(pages: Path, scans: CountedScans) -> None:
    desk = opened(files_in(pages))

    desk.backup.close()
    desk.backup.load(files_in(pages))

    assert desk.read().phase == "locked"
    assert scans.counts == dict.fromkeys(PAGES, 2)


def test_a_copy_of_a_task_finds_nothing_of_a_backup_that_was_closed(
    pages: Path, later: Path, scans: CountedScans
) -> None:
    desk = opened(files_in(pages))
    copy = restoring(desk).model_copy(deep=True)

    desk.backup.close()
    copy.inputs.source_paths = [*copy.inputs.source_paths, later]

    assert copy.assess_source() is not None
    assert scans.counts == dict.fromkeys(PAGES, 2) | once("later.pdf")


def test_a_backup_can_be_copied_and_closed_while_its_files_are_scanned(
    pages: Path, scans: CountedScans
) -> None:
    """The scan goes on in its thread, and leaves nothing for the backup that is opened next."""

    begun, end = Event(), Event()

    def wait() -> None:
        begun.set()
        assert end.wait(PATIENCE)

    scans.after_the_next(pages / "page-2.png", wait)
    desk = Opened()
    desk.backup.load(files_in(pages))
    reading, late = desk.backup.reading(), []
    worker = Thread(target=lambda: late.append(read_backup(reading)), daemon=True)
    worker.start()
    try:
        assert begun.wait(PATIENCE)
        restoring(desk).model_copy(deep=True)
        desk.backup.load(files_in(pages))
    finally:
        end.set()
    worker.join(PATIENCE)

    assert [found.phase for found in late] == ["locked"]
    assert not desk.backup.store(reading, late[0])
    assert desk.read().phase == "locked"
    assert scans.counts == dict.fromkeys(PAGES, 2)


def test_a_look_at_files_leaves_nothing_for_a_backup_that_was_opened_since(
    pages: Path, later: Path, scans: CountedScans
) -> None:
    desk = opened(files_in(pages))
    look = desk.backup.keeping_scans(partial(check_pages, [later]))

    desk.backup.load(files_in(pages))
    assert look().usable == (later,)
    desk.backup.add_pages([later])
    desk.read()

    assert scans.counts == dict.fromkeys((*PAGES, "later.pdf"), 2)


# What the screen is told


@pytest.mark.usefixtures("scans")
def test_cached_pages_report_the_same_events_and_steps_as_fresh_scans(
    small: SmallBackup, pages: Path, later: Path, scans: CountedScans
) -> None:
    desk = opened(files_in(pages))
    desk.backup.add_pages([later])
    again: list[JobEvent] = []
    with event_session(again.append):
        known = desk.read()
    assert scans.counts == once(*PAGES, "later.pdf")

    told = [
        ("begins" if isinstance(step, Began) else "has read", step.file.name)
        for step in desk.steps
        if isinstance(step, Began | FileCodes)
    ]
    assert told == [
        (what, name) for name in (*PAGES, "later.pdf") for what in ("begins", "has read")
    ]
    codes = [step.codes for step in desk.steps if isinstance(step, FileCodes)]
    assert codes == [1, 1, 1, 1, len(small.updates[0].signed)]

    anew: list[JobEvent] = []

    with event_session(anew.append):
        fresh = opened(BackupSource("files", (*files_in(pages).paths, later))).read()

    assert known == fresh
    assert again == anew
    assert [event for event in again if isinstance(event, Scanned)] == [
        Scanned(i) for i in range(len(PAGES) + 2)
    ]
