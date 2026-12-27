"""A file of the opened backup is scanned once, and again only when it changed.

The files are real, with real codes. ``CountedScans`` counts every scan of one.
"""

from __future__ import annotations

import os
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from threading import Event, Thread
from typing import Any

import pytest

from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.encoding.framing import Frame, encode_frame
from ethernity.tasks.add_files import UpdateFolderCheck, check_update_folder
from ethernity.tasks.backup_files import PagesToAdd, check_pages
from ethernity.tasks.backup_reader import read_backup
from ethernity.tasks.backup_snapshot import BackupSource, OpenBackupSnapshot, OpenStep
from ethernity.tasks.open_backup import OpenBackup
from ethernity.tasks.read_files import Began, FileCodes
from ethernity.tasks.replace_recovery_docs import (
    ReplaceRecoveryDocsTaskState,
    replace_to_run,
    step_replace_choice,
)
from ethernity.tasks.restore import RestoreTaskState
from ethernity.workflows.recovery import scanned_files
from ethernity.workflows.shared.events import event_session
from ethernity.workflows.shared.source_files import source_files_version
from tests.support.counted_scans import CountedScans, count_scans, write_pdf, write_picture
from tests.unit.small_backups import PASSPHRASE, SmallBackup, small_backup, write_codes, write_scans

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


@pytest.fixture
def scans(monkeypatch: pytest.MonkeyPatch) -> CountedScans:
    return count_scans(monkeypatch)


@pytest.fixture(scope="module")
def small() -> SmallBackup:
    return small_backup(updates=1)


@pytest.fixture
def will(small: SmallBackup, tmp_path: Path) -> Path:
    """A folder with a picture for each code of the original, the signature last."""

    return write_scans(tmp_path / "will", page=small.original.signed)


@pytest.fixture
def later(small: SmallBackup, tmp_path: Path) -> Path:
    """One file with all pages of the update."""

    return write_pdf(tmp_path / "later.pdf", map(encode_frame, small.updates[0].signed))


@pytest.fixture
def blank(tmp_path: Path) -> Path:
    return write_picture(tmp_path / "blank.png")


# How often each file is scanned


@pytest.mark.parametrize("form", ["files", "folder"])
def test_only_the_new_page_is_scanned_when_one_is_added(
    will: Path, later: Path, scans: CountedScans, form: str
) -> None:
    desk = opened(files_in(will) if form == "files" else BackupSource("folder", (will,)))
    assert scans.counts == once(*PAGES)

    desk.backup.add_pages([later])

    assert desk.read().documents == 2
    assert scans.counts == once(*PAGES, "later.pdf")


def test_only_the_page_that_changed_is_scanned_again_with_the_new_one(
    small: SmallBackup, will: Path, later: Path, scans: CountedScans
) -> None:
    desk = opened(files_in(will))
    rewrite(will / "page-2.png", small.original.pages[1])

    desk.backup.add_pages([later])

    assert desk.read().documents == 2
    assert scans.counts == once(*PAGES, "later.pdf") | {"page-2.png": 2}


def test_shards_that_are_loaded_one_by_one_are_scanned_once_each(
    small: SmallBackup, will: Path, tmp_path: Path, scans: CountedScans
) -> None:
    folder = write_scans(tmp_path / "shards", shard=small.sheets(needed=2, total=3))
    desk = opened(files_in(will))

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
    will: Path, later: Path, blank: Path, scans: CountedScans
) -> None:
    desk = opened(files_in(will), PASSPHRASE)

    desk.backup.add_pages([later, blank])

    assert desk.read().phase == "open"
    assert desk.words == ["One of these files has no codes. Nothing is added."]
    assert scans.counts == once(*PAGES, "later.pdf", "blank.png")


def test_the_open_pages_are_not_scanned_again_after_a_shard_of_another_backup_was_refused(
    will: Path, tmp_path: Path, scans: CountedScans
) -> None:
    stray = small_backup(seed=b"o" * 32).sheets()[:1]
    others = write_scans(tmp_path / "others", stray=stray)
    desk = opened(files_in(will), PASSPHRASE)

    desk.backup.add_pages([others / "stray-1.png"])
    assert desk.read().phase == "open"
    assert desk.words == ["Shard 1 of another backup. Nothing is added."]
    assert restoring(desk).assess_source() is not None

    assert scans.counts == once(*PAGES, "stray-1.png")


def test_new_shards_made_with_signing_key_shards_scan_no_page_again(
    tmp_path: Path, scans: CountedScans
) -> None:
    desk = with_signing_key_shards(tmp_path)
    state = replacing(desk)
    assert {path.name for path in state.source_paths} == {*PAGES, "key-1.png", "key-2.png"}

    result = replace_to_run(state, desk.read(), tmp_path / "made").execute()

    assert [document.kind for document in result.documents] == ["sheet"] * 3
    assert scans.counts == once(*PAGES, "key-1.png", "key-2.png")


def test_printing_a_missing_signing_key_shard_scans_the_others_no_second_time(
    tmp_path: Path, scans: CountedScans
) -> None:
    desk = with_signing_key_shards(tmp_path)
    state = replacing(desk)
    for row, steps in (("signing_key", (1, 1)), ("print", (-1,))):
        for step in steps:
            assert step_replace_choice(state, desk.backup, row, step) is None

    result = replace_to_run(state, desk.read(), tmp_path / "made").execute()

    assert [document.kind for document in result.documents] == ["signing_sheet"]
    assert scans.counts == once(*PAGES, "key-1.png", "key-2.png")


def test_an_update_that_is_found_in_its_folder_and_loaded_is_scanned_once(
    small: SmallBackup, will: Path, tmp_path: Path, scans: CountedScans
) -> None:
    folder = write_scans(tmp_path / "update-01", new=small.updates[0].signed)
    desk = opened(files_in(will), PASSPHRASE)

    found = desk.backup.keeping_scans(partial(check_update_folder, folder))()
    desk.backup.add_pages(found.pages)

    assert found.pages == (folder,)
    assert desk.read().documents == 2
    assert scans.counts == once(*PAGES, *(path.name for path in folder.iterdir()))


def test_a_copy_of_a_task_shares_what_was_scanned(
    will: Path, later: Path, scans: CountedScans
) -> None:
    """A run works on a deep copy of the task, and a second try on another one."""

    desk = opened(files_in(will))
    state = restoring(desk)
    copies = [state.model_copy(deep=True), state.model_copy(deep=True)]

    for copy in copies:
        copy.source_paths = [*copy.source_paths, later]
        assert copy.assess_source() is not None

    assert scans.counts == once(*PAGES, "later.pdf")


def with_signing_key_shards(folder: Path) -> Opened:
    """A sealed backup that is open, with 2 of the 3 shards of its signing key loaded after."""

    sealed = small_backup(sealed=True)
    pages = write_scans(folder / "sealed", page=sealed.signed)
    keys = write_scans(folder / "keys", key=sealed.signing_sheets(total=3)[:2])
    desk = opened(files_in(pages), PASSPHRASE)
    desk.backup.load_sheets(sorted(keys.iterdir()), signing_key=True)
    assert desk.read().phase == "open"
    return desk


def replacing(desk: Opened) -> ReplaceRecoveryDocsTaskState:
    state = ReplaceRecoveryDocsTaskState(config_path=DEFAULT_CONFIG_PATH)
    desk.backup.fill("replace_recovery_docs", state)
    return state


def restoring(desk: Opened) -> RestoreTaskState:
    state = RestoreTaskState(config_path=DEFAULT_CONFIG_PATH)
    desk.backup.fill("restore", state)
    return state


# What must be scanned again


def test_a_page_that_was_rewritten_is_read_as_it_is_now(will: Path, scans: CountedScans) -> None:
    desk = opened(files_in(will))
    rewrite(will / "page-2.png")

    problem = desk.read_again().problem

    assert problem is not None
    assert problem.detail.startswith("No codes were found in page-2.png.")
    assert scans.counts["page-2.png"] == 2


def test_a_shard_that_was_rewritten_is_read_as_it_is_now(
    small: SmallBackup, will: Path, tmp_path: Path, scans: CountedScans
) -> None:
    sheets = small.sheets()
    shard = write_scans(tmp_path / "shards", shard=sheets[:1]) / "shard-1.png"
    desk = opened(files_in(will))
    desk.backup.load_sheets([shard])
    assert [sheet.number for sheet in desk.read().sheets] == [1]
    rewrite(shard, sheets[2])

    found = desk.read_again()

    assert [sheet.number for sheet in found.sheets] == [3]
    assert scans.counts["shard-1.png"] == 2


def test_a_file_that_could_not_be_scanned_is_tried_again_and_has_the_same_problem(
    small: SmallBackup, will: Path, scans: CountedScans
) -> None:
    bad = will / "page-2.png"
    bad.write_bytes(b"no picture")
    desk = opened(files_in(will))
    before = desk.read()

    after = desk.read_again()

    assert before.problem is not None and after == before
    assert before.problem.detail.startswith("page-2.png can't be read.")
    assert scans.counts["page-2.png"] == 2
    rewrite(bad, small.original.pages[1])
    assert desk.read_again().phase == "locked"


def test_a_file_without_codes_is_refused_each_time(
    will: Path, blank: Path, scans: CountedScans
) -> None:
    """Whether it is scanned again is left open. It was read, but there was nothing in it."""

    desk = opened(BackupSource("files", (*files_in(will).paths, blank)))
    before = desk.read()

    assert before.problem is not None
    assert before.problem.detail.startswith("No codes were found in blank.png.")
    assert desk.read_again() == before


def test_a_page_that_changes_while_it_is_scanned_is_scanned_again(
    will: Path, scans: CountedScans
) -> None:
    changing = will / "page-2.png"
    scans.after_the_next(changing, lambda: rewrite(changing))
    desk = opened(files_in(will))
    assert desk.read().phase == "failed"

    problem = desk.read_again().problem

    assert problem is not None
    assert problem.detail.startswith("No codes were found in page-2.png.")
    # The first reading looks again too, as it sees the change before it assembles the pages.
    assert scans.counts["page-2.png"] >= 2


def test_a_shard_that_changes_while_it_is_scanned_is_scanned_again(
    small: SmallBackup, will: Path, tmp_path: Path, scans: CountedScans
) -> None:
    sheets = small.sheets()
    shard = write_scans(tmp_path / "shards", shard=sheets[:1]) / "shard-1.png"
    scans.after_the_next(shard, lambda: rewrite(shard, sheets[2]))
    desk = opened(files_in(will))
    desk.backup.load_sheets([shard])
    desk.read()

    found = desk.read_again()

    assert [sheet.number for sheet in found.sheets] == [3]
    assert scans.counts["shard-1.png"] == 2


def test_a_shard_that_is_no_longer_loaded_is_forgotten(
    small: SmallBackup, will: Path, tmp_path: Path, scans: CountedScans
) -> None:
    """Nothing that a shard holds stays in memory longer than the shard is loaded."""

    stray = small_backup(seed=b"o" * 32).sheets()[:1]
    folder = write_scans(tmp_path / "shards", right=small.sheets()[:1], stray=stray)
    desk = opened(files_in(will))

    loaded = []
    for name in ("stray-1.png", "right-1.png", "stray-1.png"):
        desk.backup.load_sheets([folder / name])
        desk.read()
        loaded.append([path.name for path in desk.backup.sheet_files])

    assert loaded == [["stray-1.png"], ["right-1.png"], ["right-1.png", "stray-1.png"]]
    assert scans.counts["stray-1.png"] == 2


def test_a_shard_that_is_gone_is_forgotten_with_the_next_reading(
    small: SmallBackup, will: Path, tmp_path: Path, scans: CountedScans
) -> None:
    """It comes back with the same version when its folder does. So only a new scan shows it."""

    shards = write_scans(tmp_path / "shards", shard=small.sheets()[:1])
    desk = opened(files_in(will))
    desk.backup.load_sheets([shards / "shard-1.png"])
    assert [sheet.number for sheet in desk.read().sheets] == [1]

    away = shards.rename(tmp_path / "away")
    desk.read_again()
    away.rename(shards)

    assert [sheet.number for sheet in desk.read_again().sheets] == [1]
    assert scans.counts["shard-1.png"] == 2


def test_an_exported_shard_that_is_no_longer_loaded_is_forgotten_too(
    small: SmallBackup, will: Path, tmp_path: Path
) -> None:
    stray = write_codes(tmp_path / "stray.txt", small_backup(seed=b"o" * 32).sheets()[:1])
    right = write_codes(tmp_path / "right.txt", small.sheets()[:1])
    desk = opened(files_in(will))

    for shard in (stray, right, stray):
        desk.backup.load_sheets([shard])
        desk.read()

    assert [step.file for step in desk.steps if isinstance(step, Began)] == [stray]


def test_a_shard_that_was_refused_among_new_pages_is_forgotten(
    will: Path, later: Path, tmp_path: Path, scans: CountedScans
) -> None:
    """The backup goes back to what was known, without another reading."""

    stray = small_backup(seed=b"o" * 32).sheets()[:1]
    others = write_scans(tmp_path / "others", stray=stray)
    desk = opened(files_in(will), PASSPHRASE)

    for added in ([others / "stray-1.png"], [others / "stray-1.png", later]):
        desk.backup.add_pages(added)
        assert desk.read().phase == "open"

    assert scans.counts == once(*PAGES, "later.pdf") | {"stray-1.png": 2}


def look_at_pages(folder: Path) -> PagesToAdd:
    return check_pages([folder])


@pytest.mark.parametrize("look", [look_at_pages, check_update_folder])
def test_a_folder_that_was_refused_before_it_was_added_is_forgotten(
    look: Callable[[Path], PagesToAdd | UpdateFolderCheck],
    small: SmallBackup,
    will: Path,
    tmp_path: Path,
    scans: CountedScans,
) -> None:
    """One bad file refuses the folder. The shards in it that were scanned before go too."""

    folder = write_scans(tmp_path / "shards", shard=small.sheets(needed=2, total=3))
    (folder / "torn.png").write_bytes(b"no picture")
    desk = opened(files_in(will))

    assert desk.backup.keeping_scans(partial(look, folder))().usable == ()
    desk.backup.load_sheets([folder / "shard-1.png"])
    desk.read()

    assert scans.counts == once(*PAGES, "shard-1.png", "shard-2.png", "shard-3.png", "torn.png") | {
        "shard-1.png": 2
    }


def test_a_look_that_was_stopped_leaves_nothing(
    will: Path, later: Path, scans: CountedScans
) -> None:
    desk = opened(files_in(will))

    def stopped() -> PagesToAdd:
        check_pages([later])
        raise InterruptedError

    with pytest.raises(InterruptedError):
        desk.backup.keeping_scans(stopped)()
    desk.backup.add_pages([later])
    desk.read()

    assert scans.counts == once(*PAGES) | {"later.pdf": 2}


def test_a_refused_look_takes_nothing_from_the_open_backup_or_from_another_look(
    will: Path, later: Path, scans: CountedScans
) -> None:
    """The dialog for new pages and the folder of the update can be looked at together."""

    (will / "torn.png").write_bytes(b"no picture")
    pages = tuple(will / name for name in PAGES)
    desk = opened(BackupSource("files", pages))

    def look() -> PagesToAdd:
        found = check_pages([later])
        assert desk.backup.keeping_scans(partial(look_at_pages, will))().usable == ()
        return found

    desk.backup.keeping_scans(look)()
    desk.backup.add_pages([later])
    desk.read()

    assert scans.counts == once(*PAGES, "torn.png", "later.pdf")


def test_a_look_that_was_stopped_leaves_nothing_while_another_goes_on(
    small: SmallBackup, will: Path, tmp_path: Path, scans: CountedScans
) -> None:
    """Each look takes back what it scanned itself, and leaves the other its pages."""

    folder = write_scans(tmp_path / "shards", shard=small.sheets(needed=2, total=3))
    stopped, other = (folder / f"shard-{number}.png" for number in (1, 2))
    desk = opened(files_in(will))

    def stop() -> PagesToAdd:
        check_pages([stopped])
        raise InterruptedError

    def look() -> PagesToAdd:
        found = check_pages([other])
        with pytest.raises(InterruptedError):
            desk.backup.keeping_scans(stop)()
        return found

    assert desk.backup.keeping_scans(look)().usable == (other,)
    desk.backup.load_sheets([stopped, other])
    desk.read()

    assert scans.counts == once(*PAGES, "shard-2.png") | {"shard-1.png": 2}


def test_a_look_that_was_stopped_leaves_another_one_the_same_pages(
    will: Path, later: Path, scans: CountedScans
) -> None:
    desk = opened(files_in(will))

    def stop() -> PagesToAdd:
        check_pages([later])
        raise InterruptedError

    def look() -> PagesToAdd:
        found = check_pages([later])
        with pytest.raises(InterruptedError):
            desk.backup.keeping_scans(stop)()
        return found

    assert desk.backup.keeping_scans(look)().usable == (later,)
    desk.backup.add_pages([later])

    assert desk.read().documents == 2
    assert scans.counts == once(*PAGES, "later.pdf")


def test_a_reading_leaves_a_look_that_goes_on_its_pages(
    small: SmallBackup, will: Path, later: Path, tmp_path: Path, scans: CountedScans
) -> None:
    """The user loads a shard while the folder of the update is looked at."""

    shard = write_scans(tmp_path / "shards", shard=small.sheets(needed=2, total=3)) / "shard-1.png"
    desk = opened(files_in(will))

    def look() -> PagesToAdd:
        found = check_pages([later])
        desk.backup.load_sheets([shard])
        desk.read()
        return found

    assert desk.backup.keeping_scans(look)().usable == (later,)
    desk.backup.add_pages([later])

    assert desk.read().documents == 2
    assert scans.counts == once(*PAGES, "shard-1.png", "later.pdf")


def test_a_reading_after_a_look_forgets_what_was_not_loaded(
    small: SmallBackup, will: Path, later: Path, tmp_path: Path, scans: CountedScans
) -> None:
    shard = write_scans(tmp_path / "shards", shard=small.sheets(needed=2, total=3)) / "shard-1.png"
    desk = opened(files_in(will))
    assert desk.backup.keeping_scans(partial(check_pages, [later]))().usable == (later,)
    desk.backup.load_sheets([shard])
    desk.read()

    desk.backup.add_pages([later])
    desk.read()

    assert scans.counts == once(*PAGES, "shard-1.png") | {"later.pdf": 2}


def test_two_looks_at_a_refused_folder_leave_nothing(
    small: SmallBackup, will: Path, tmp_path: Path, scans: CountedScans
) -> None:
    """A look that ends within another one at the same folder. Both find the bad file."""

    folder = write_scans(tmp_path / "shards", shard=small.sheets(needed=2, total=3))
    (folder / "torn.png").write_bytes(b"no picture")
    desk = opened(files_in(will))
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
    small: SmallBackup, will: Path, later: Path, scans: CountedScans
) -> None:
    desk = opened(files_in(will), PASSPHRASE)
    assert desk.backup.keeping_scans(partial(check_pages, [later]))().usable == (later,)
    other = small_backup(updates=1, seed=b"o" * 32).updates[0].signed
    write_pdf(later.with_name("other.pdf"), map(encode_frame, other)).replace(later)

    desk.backup.add_pages([later])

    assert desk.read().documents == 1
    assert desk.words
    assert scans.counts == once(*PAGES) | {"later.pdf": 2}


def test_taking_over_a_reading_looks_at_no_file(
    will: Path, scans: CountedScans, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``store`` is called on the thread of the screen, where a slow disk would stop everything."""

    looked_at: list[str] = []

    def noted(paths: Iterable[str | Path | None]) -> str:
        files = tuple(paths)
        looked_at.extend(Path(file).name for file in files if file is not None)
        return source_files_version(files)

    desk = opened(files_in(will))
    reading = desk.backup.reading()
    found = read_backup(reading)
    monkeypatch.setattr(scanned_files, "source_files_version", noted)

    assert desk.backup.store(reading, found)
    in_store = tuple(looked_at)
    looked_at.clear()
    desk.backup.keeping_scans(partial(check_pages, [will / "page-1.png"]))()

    assert looked_at, "What asks for a kept scan looks at the file, and that is counted here"
    assert in_store == ()
    assert scans.counts == once(*PAGES)


@pytest.mark.usefixtures("scans")
def test_only_the_codes_of_an_exported_shard_are_kept_with_what_the_screen_is_told(
    small: SmallBackup, will: Path, tmp_path: Path
) -> None:
    """Those of a scan are in the store already, and nobody would read a second copy."""

    sheets = small.sheets(needed=3, total=3)
    scanned = write_scans(tmp_path / "shards", shard=sheets[:1]) / "shard-1.png"
    exported = write_codes(tmp_path / "shard.txt", sheets[1:2])
    desk = opened(files_in(will))
    desk.backup.load_sheets([scanned, exported])
    assert [sheet.fits for sheet in desk.read().sheets] == [True, True]

    kept = {item.file: item.found for item in desk.backup.reading().read_before.files}

    assert {file.name: len(found.frames) for file, found in kept.items() if found is not None} == {
        **dict.fromkeys((*PAGES, "shard-1.png"), 0),
        "shard.txt": 1,
    }


@pytest.mark.skipif(os.name == "nt", reason="links need a right of their own there")
def test_a_page_that_became_a_link_is_refused_each_time(
    will: Path, later: Path, tmp_path: Path, scans: CountedScans
) -> None:
    """The link leads to the page that was read before, and is refused all the same."""

    desk = opened(files_in(will))
    page, moved = will / "page-2.png", tmp_path / "moved.png"
    page.rename(moved)
    page.symlink_to(moved)
    desk.backup.add_pages([later])

    before = desk.read()
    after = desk.read_again()

    assert (before.phase, after.phase) == ("failed", "failed")
    assert before.problem is not None and after.problem == before.problem
    assert before.problem.words == "These pages can't be read"
    assert scans.counts["page-2.png"] == 1


def test_a_backup_that_is_opened_again_is_scanned_again(will: Path, scans: CountedScans) -> None:
    desk = opened(files_in(will))

    desk.backup.close()
    desk.backup.load(files_in(will))

    assert desk.read().phase == "locked"
    assert scans.counts == dict.fromkeys(PAGES, 2)


def test_a_copy_of_a_task_finds_nothing_of_a_backup_that_was_closed(
    will: Path, later: Path, scans: CountedScans
) -> None:
    desk = opened(files_in(will))
    copy = restoring(desk).model_copy(deep=True)

    desk.backup.close()
    copy.source_paths = [*copy.source_paths, later]

    assert copy.assess_source() is not None
    assert scans.counts == dict.fromkeys(PAGES, 2) | once("later.pdf")


def test_a_backup_can_be_copied_and_closed_while_its_files_are_scanned(
    will: Path, scans: CountedScans
) -> None:
    """The scan goes on in its thread, and leaves nothing for the backup that is opened next."""

    begun, end = Event(), Event()

    def wait() -> None:
        begun.set()
        assert end.wait(PATIENCE)

    scans.after_the_next(will / "page-2.png", wait)
    desk = Opened()
    desk.backup.load(files_in(will))
    reading, late = desk.backup.reading(), []
    worker = Thread(target=lambda: late.append(read_backup(reading)), daemon=True)
    worker.start()
    try:
        assert begun.wait(PATIENCE)
        restoring(desk).model_copy(deep=True)
        desk.backup.load(files_in(will))
    finally:
        end.set()
    worker.join(PATIENCE)

    assert [found.phase for found in late] == ["locked"]
    assert not desk.backup.store(reading, late[0])
    assert desk.read().phase == "locked"
    assert scans.counts == dict.fromkeys(PAGES, 2)


def test_a_look_at_files_leaves_nothing_for_a_backup_that_was_opened_since(
    will: Path, later: Path, scans: CountedScans
) -> None:
    desk = opened(files_in(will))
    look = desk.backup.keeping_scans(partial(check_pages, [later]))

    desk.backup.load(files_in(will))
    assert look().usable == (later,)
    desk.backup.add_pages([later])
    desk.read()

    assert scans.counts == dict.fromkeys((*PAGES, "later.pdf"), 2)


# What the screen is told


@pytest.mark.usefixtures("scans")
def test_every_page_is_told_again_when_one_is_added(will: Path, later: Path) -> None:
    desk = opened(files_in(will))

    desk.backup.add_pages([later])
    desk.read()

    told = [
        ("begins" if isinstance(step, Began) else "has read", step.file.name)
        for step in desk.steps
        if isinstance(step, Began | FileCodes)
    ]
    assert told == [
        (what, name) for name in (*PAGES, "later.pdf") for what in ("begins", "has read")
    ]
    codes = [step.codes for step in desk.steps if isinstance(step, FileCodes)]
    assert codes == [1, 1, 1, 1, len(small_backup(updates=1).updates[0].signed)]


@pytest.mark.usefixtures("scans")
def test_a_reading_with_known_pages_reports_the_same_as_one_that_scans_all(
    will: Path, later: Path
) -> None:
    desk = opened(files_in(will))
    desk.backup.add_pages([later])
    again, anew = Events(), Events()

    with event_session(again):
        known = desk.read()
    with event_session(anew):
        fresh = opened(BackupSource("files", (*files_in(will).paths, later))).read()

    assert known == fresh
    assert again.seen == anew.seen
    assert Counter(name for name, _ in again.seen)["progress"] == len(PAGES) + 2


class Events:
    def __init__(self) -> None:
        self.seen: list[tuple[str, dict[str, Any]]] = []

    def emit(self, event_type: str, **payload: Any) -> None:
        self.seen.append((event_type, payload))
