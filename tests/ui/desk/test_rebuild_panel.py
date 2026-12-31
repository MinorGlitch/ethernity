"""Rebuild on the desk: what the panel shows and asks, and the way to the last look."""

from __future__ import annotations

import asyncio
from pathlib import Path
from threading import Event

import pytest

from ethernity.app.desk.opening.backup_snapshot import BackupSource, OpenTask
from ethernity.app.desk.panels.rebuild_facts import DOES_NOT_FIT, RebuildCount
from ethernity.app.desk.panels.versions import version_rows
from ethernity.app.desk.pictures.page import PageView
from ethernity.jobs.shared.issues import TaskIssue
from tests.support.commands import needs_folder_rights
from tests.support.desk import on_the_desk
from tests.support.new_place_tasks import BARE, WITH_SHEETS, made_up_rebuild_count, open_rebuild
from tests.support.opened_backup import (
    HeldChecks,
    locked_snapshot,
    open_snapshot,
    sheet,
    with_versions,
)
from tests.support.samples import SMALLEST_WINDOW
from tests.support.waiting import PATIENCE, wait_for_the_test

FOUND_IN_FOLDER = open_snapshot(by_passphrase=True, sheets=(sheet(1), sheet(3)))


@on_the_desk
async def test_the_panel_shows_what_goes_in_and_what_is_printed(tmp_path: Path) -> None:
    async with open_rebuild(tmp_path) as desk:
        await desk.wait_to_see("Files inside", "17.6 KB", "legal/", "will-2026.pdf", "1.4 KB")
        await desk.wait_to_see("one new combined backup", "New shards", "about 9")
        await desk.wait_to_see("1 question left", "backup-‹id›/", "new folder here")
        assert not desk.sees("Your passphrase will be")
        await desk.press("r")
        await desk.desk.settle()
        assert desk.task == "rebuild"
        await desk.say_newest()
        await desk.wait_to_see("About 12 pages and new shards", "Review pages  r")


@on_the_desk
async def test_the_last_look_says_what_becomes_of_the_passphrase_and_the_sheets(
    tmp_path: Path,
) -> None:
    async with open_rebuild(tmp_path) as desk:
        await desk.say_newest()
        await desk.look()
        assert desk.sees("with everything up to update 02", "New shards")
        assert desk.sees("The passphrase stays the same", "Use New backup to change it.")
        assert desk.sees("Create the PDFs")
        assert not desk.sees("may omit a newer")


@on_the_desk
async def test_without_old_sheets_the_user_agrees_to_the_printed_passphrase_first(
    tmp_path: Path,
) -> None:
    async with open_rebuild(tmp_path, BARE) as desk:
        await desk.wait_to_see("no old shards", "Your passphrase will be", "2 questions left")
        await desk.wait_to_see("Guide with", " passphrase ", "about 2")
        preview = desk.screen.query_one("RebuildPanel PageView", PageView)
        await desk.desk.until(
            lambda: preview.document is not None and preview.document.holds_passphrase,
            "the guide with the passphrase in the preview",
        )
        await desk.say_newest()
        await desk.wait_to_see("1 question left", "g print in guide", "? help")
        assert not desk.sees("Review pages  r")
        await desk.press("g")
        await desk.wait_to_see("You said it may be printed.", "3 PDFs, about 12 pages")
        await desk.look("Print the passphrase in the guide?")
        assert desk.sees("The guide alone opens this backup", "The passphrase stays the same")
        assert desk.sees("■ Guide with passphrase", "! Guide")
        # Going back is lit, so enter prints nothing.
        await desk.press("enter")
        await desk.back()
        assert not desk.run.states


@on_the_desk
async def test_an_old_sheet_can_be_loaded_instead(tmp_path: Path) -> None:
    (tmp_path / "sheet-1.txt").write_text("a shard", encoding="utf-8")
    async with open_rebuild(tmp_path, BARE) as desk:
        await desk.say_newest()
        await desk.click("Load an old shard")
        await desk.wait_to_see("sheet-1.txt", "esc")
        await desk.press("escape")
        await desk.back()
        await desk.press("a")
        await desk.wait_to_see("sheet-1.txt", "esc")


@on_the_desk
async def test_sheets_in_the_folder_count_also_after_a_passphrase(tmp_path: Path) -> None:
    async with open_rebuild(tmp_path, FOUND_IN_FOLDER) as desk:
        await desk.say_newest()
        await desk.wait_to_see("New shards", "Review pages  r")
        assert not desk.sees("Your passphrase will be")


# The newest version was made without update 01, and so was the one before it.
_FEW = {"legal/deed.txt": 100, "notes.txt": 300}
_WITHOUT_PHOTO = _FEW | {"keys.txt": 8}
_LACKING = (_FEW, _FEW | {"photos/a.jpg": 7}, _WITHOUT_PHOTO, _WITHOUT_PHOTO | {"more.txt": 9})


@on_the_desk
async def test_files_that_the_newest_version_lacks_are_said_to_be_left_out(tmp_path: Path) -> None:
    found = with_versions(*_LACKING, sheets=(sheet(1), sheet(2), sheet(3)))
    async with open_rebuild(tmp_path, found) as desk:
        await desk.wait_to_see("Files inside", "1 file of an earlier version", "will be left out.")
        assert desk.desk.text.count("1 not in this one") == 1
    async with open_rebuild(tmp_path, found, size=SMALLEST_WINDOW) as desk:
        await desk.wait_to_see("Files inside", "will be left out.", "more.txt")


@on_the_desk
async def test_a_newest_version_with_all_files_leaves_nothing_out(tmp_path: Path) -> None:
    async with open_rebuild(tmp_path) as desk:
        await desk.wait_to_see("Files inside", "will-2026.pdf")
        assert not desk.sees("left out") and not desk.sees("not in this one")


def test_only_the_newest_version_says_what_it_lacks_in_rebuild() -> None:
    found = with_versions(*_LACKING)

    def said(task: OpenTask) -> list[str]:
        rows = version_rows(found, task, asks_newest=False)
        return [row.lack for row in rows if row.index is not None]

    assert said("restore") == ["", "", "1 not in this one", "1 not in this one"]
    assert said("rebuild") == ["", "", "", "1 not in this one"]
    assert said("add_files") == said("replace_recovery_docs") == [""] * 4


@on_the_desk
async def test_a_locked_backup_says_so(tmp_path: Path) -> None:
    async with open_rebuild(tmp_path, locked_snapshot()) as desk:
        await desk.wait_to_see("Unlock it first", "Review pages")
        assert not desk.sees("Review pages  r")
        assert not desk.sees("Your passphrase will be")


@on_the_desk
async def test_an_unsigned_backup_can_not_be_rebuilt(tmp_path: Path) -> None:
    unsigned = open_snapshot(signatures="missing", unsigned=True)
    refusal = unsigned.refusal("rebuild")
    assert refusal is not None
    async with open_rebuild(tmp_path, unsigned) as desk:
        await desk.wait_to_see(refusal.words)
        assert not desk.sees("Review pages  r")


@on_the_desk
async def test_a_design_that_does_not_fit_is_told(tmp_path: Path) -> None:
    def fail(state, snapshot, contents) -> RebuildCount:
        return RebuildCount(problem=DOES_NOT_FIT)

    async with open_rebuild(tmp_path, count=fail) as desk:
        await desk.wait_to_see("Doesn't fit this design")
        await desk.press("m")
        await desk.wait_to_see("More options")
        await desk.press("down", "left", "escape")
        await desk.back()
        # What helps can be read in full, also when an option was changed.
        await desk.wait_to_see("Doesn't fit this design", "try another design, paper or density")
        assert not desk.sees("Review pages  r")


class CountsFromTheSecondTimeOn:
    """Counting that fails once, with an error whose text nobody may see."""

    def __init__(self) -> None:
        self.failed = False

    def __call__(self, state, snapshot, contents) -> RebuildCount:
        if not self.failed:
            self.failed = True
            raise OSError("no plum orbit candle")
        return made_up_rebuild_count(state, snapshot)


@on_the_desk
async def test_pages_that_were_not_counted_can_be_counted_again(tmp_path: Path) -> None:
    async with open_rebuild(tmp_path, count=CountsFromTheSecondTimeOn()) as desk:
        await desk.wait_to_see("Pages can't be counted", "check the settings", "Count again  r")
        assert not desk.sees("plum orbit candle")
        await desk.press("r")
        await desk.wait_to_see("about 9", "1 question left")


@pytest.mark.parametrize("away", [("question_mark", "escape"), ("1", "4")], ids=["help", "tab"])
@on_the_desk
async def test_pages_that_were_not_counted_are_counted_when_the_user_comes_back(
    tmp_path: Path, away: tuple[str, str]
) -> None:
    async with open_rebuild(tmp_path, count=CountsFromTheSecondTimeOn()) as desk:
        await desk.wait_to_see("Pages can't be counted")
        there, back = away
        await desk.press(there)
        await desk.wait_until_gone("Pages can't be counted")
        await desk.press(back)
        await desk.back()
        await desk.wait_to_see("about 9", "1 question left")


@on_the_desk
async def test_pages_that_can_not_be_read_are_told_and_read_again(tmp_path: Path) -> None:
    gone = True

    def read(_run) -> None:
        if gone:
            raise OSError("the folder is away")

    async with open_rebuild(tmp_path, read_contents=read) as desk:
        await desk.wait_to_see("Pages can't be counted", "the old backup can't be read")
        gone = False
        await desk.press("r")
        await desk.wait_to_see("about 9", "1 question left")


@on_the_desk
async def test_the_user_need_not_wait_for_the_count(tmp_path: Path) -> None:
    end = Event()

    def wait(state, snapshot, contents) -> RebuildCount:
        wait_for_the_test(end, "the count")
        return made_up_rebuild_count(state, snapshot)

    try:
        async with open_rebuild(tmp_path, count=wait) as desk:
            await desk.say_newest()
            await desk.wait_to_see("Counting pages")
            await desk.look()
            await desk.press("escape")
            await desk.back()
            end.set()
            await desk.wait_to_see("About 12 pages and new shards")
    finally:
        end.set()


@on_the_desk
async def test_a_count_that_fails_during_the_final_folder_check_stops_review(
    tmp_path: Path,
) -> None:
    count = HeldChecks(RebuildCount(problem=DOES_NOT_FIT), at="the count")
    folder = HeldChecks()
    count.hold()
    try:
        async with open_rebuild(tmp_path, count=count, check_folder=folder) as desk:
            await desk.say_newest()
            await desk.wait_to_see("Counting pages", "Review pages  r")
            await count.begin()
            await desk.only_one_at_work()
            folder.hold()
            await desk.press("r")
            await folder.begin()
            count.end.set()
            await desk.wait_to_see("Doesn't fit this design")
            folder.end.set()
            await desk.nothing_at_work()
            assert not desk.pages.begun.is_set()
            assert not desk.sees("Create this new backup?")
    finally:
        count.end.set()
        folder.end.set()


@on_the_desk
async def test_the_design_and_the_paper_go_round_with_the_keys(tmp_path: Path) -> None:
    async with open_rebuild(tmp_path) as desk:
        await desk.wait_to_see("Sentinel A4", "Recovery guide", "about 9")
        await desk.click("Recovery guide")
        await desk.wait_to_see("s paper size", "about 2")
        await desk.press("right")
        await desk.wait_to_see("‹ Archive › A4", "about 2")
        assert desk.state.design == "archive"
        await desk.press("s")
        await desk.wait_to_see("‹ Archive › Letter", "about 2")
        assert desk.state.paper_size == "LETTER"


@on_the_desk
async def test_a_folder_that_can_not_be_used_is_told_and_another_one_can_be_chosen(
    tmp_path: Path,
) -> None:
    records = tmp_path / "records"
    old = records / "backup-8d44f129"
    old.mkdir(parents=True)
    (tmp_path / "elsewhere").mkdir()
    async with open_rebuild(records, source=BackupSource("folder", (old,))) as desk:
        await desk.say_newest()
        await desk.wait_to_see("Review pages  r")
        desk.state.output_dir = old
        await desk.press("m")
        await desk.wait_to_see("More options", "esc close")
        await desk.press("escape")
        await desk.back()
        await desk.wait_to_see("Can't save here", "Change folder")
        await desk.click("Change folder")
        await desk.wait_to_see("Save the backup in", "enter choose")
        await desk.press("escape")
        await desk.back()
        desk.state.output_dir = None
        await desk.press("w")
        await desk.wait_to_see("Save the backup in", "elsewhere", "enter choose")
        await desk.wait_to_light("records")
        await desk.press("up", "enter")
        await desk.wait_to_see("elsewhere/", "Review pages  r")
        assert desk.state.output_dir == tmp_path / "elsewhere"


@needs_folder_rights
@on_the_desk
async def test_a_folder_that_was_closed_meanwhile_is_noticed_before_the_last_look(
    tmp_path: Path,
) -> None:
    async with open_rebuild(tmp_path) as desk:
        await desk.say_newest()
        await desk.wait_to_see("Review pages  r")
        tmp_path.chmod(0o500)
        try:
            await desk.press("r")
            await desk.wait_to_see("Can't save here")
            assert desk.task == "rebuild"
        finally:
            tmp_path.chmod(0o700)


@on_the_desk
async def test_two_presses_open_one_last_look(tmp_path: Path) -> None:
    async with open_rebuild(tmp_path) as desk:
        await desk.say_newest()
        await desk.wait_to_see("Review pages  r")
        await desk.desk.press_at_once("r", "r")
        await desk.wait_to_see("Create this new backup?", "enter go")
        await desk.press("escape")
        await desk.back()
        await desk.look()


@on_the_desk
async def test_a_paper_that_is_changed_after_r_is_in_the_last_look(tmp_path: Path) -> None:
    end = Event()

    def read(_run) -> None:
        wait_for_the_test(end, "the reading")

    try:
        async with open_rebuild(tmp_path, read_contents=read) as desk:
            await desk.say_newest()
            await desk.click("Recovery guide")
            await desk.wait_to_see("Counting pages", "s paper size", "Review pages  r")
            # The look waits, because the pages are still being read to count the new ones.
            await desk.press("r", "s")
            await desk.desk.until(lambda: desk.state.paper_size == "LETTER", "the other paper")
            end.set()
            await desk.wait_to_see("Create this new backup?", "enter go")
            await desk.press("enter")
            await desk.desk.until(lambda: bool(desk.run.states), "the run")
            (made,) = desk.run.states
            assert made.paper_size == "LETTER"
    finally:
        end.set()


@on_the_desk
async def test_a_folder_that_is_chosen_after_r_is_the_one_that_counts(tmp_path: Path) -> None:
    closed = TaskIssue(code="CLOSED", message="This folder is read-only.", section="output")
    records, elsewhere = tmp_path / "records", tmp_path / "elsewhere"
    records.mkdir()
    elsewhere.mkdir()
    begun, end, turned_bad = Event(), Event(), Event()

    def check(_state, folder: Path) -> TaskIssue | None:
        if folder != records or not turned_bad.is_set():
            return None
        begun.set()
        wait_for_the_test(end, "the look at the folder")
        return closed

    source = BackupSource("folder", (records / "backup-8d44f129",))
    try:
        async with open_rebuild(records, source=source, check_folder=check) as desk:
            await desk.say_newest()
            await desk.wait_to_see("About 12 pages and new shards", "Review pages  r")
            turned_bad.set()
            await desk.press("r")
            assert await asyncio.to_thread(begun.wait, PATIENCE)
            await desk.press("w")
            await desk.wait_to_see("Save the backup in", "elsewhere", "enter choose")
            await desk.wait_to_light("records")
            await desk.press("up", "enter")
            # The r still counts, for the folder that was chosen after it.
            await desk.wait_to_see("Create this new backup?", "enter go")
            end.set()
            await desk.nothing_at_work()
            await desk.press("escape")
            await desk.back()
            await desk.wait_to_see("elsewhere/", "Review pages  r")
            assert not desk.sees("Can't save here")
            assert desk.state.output_dir == elsewhere
    finally:
        end.set()


@on_the_desk
async def test_a_look_that_ends_behind_a_dialog_opens_when_that_is_closed(tmp_path: Path) -> None:
    end = Event()

    def read(_run) -> None:
        wait_for_the_test(end, "the reading")

    try:
        async with open_rebuild(tmp_path, read_contents=read) as desk:
            await desk.say_newest()
            await desk.wait_to_see("Counting pages", "Review pages  r")
            await desk.press("r", "m")
            await desk.wait_to_see("More options", "esc close")
            end.set()
            await desk.nothing_at_work()
            await desk.press("escape")
            await desk.wait_to_see("Create this new backup?", "enter go")
    finally:
        end.set()


@on_the_desk
async def test_after_the_last_look_nothing_opens_it_again(tmp_path: Path) -> None:
    async with open_rebuild(tmp_path) as desk:
        await desk.say_newest()
        await desk.click("Recovery guide")
        await desk.look()
        await desk.press("escape")
        await desk.back()
        await desk.press("s")
        await desk.wait_to_see("Letter", "Review pages  r")
        await desk.nothing_at_work()
        assert desk.task == "rebuild"


@on_the_desk
async def test_pages_that_can_not_be_read_in_the_last_look_are_told(tmp_path: Path) -> None:
    async with open_rebuild(tmp_path) as desk:
        await desk.say_newest()
        await desk.wait_to_see("About 12 pages and new shards", "Review pages  r")
        await desk.refuse_unreadable_pages(desk.pages, "Create this new backup?")


@on_the_desk
async def test_the_density_and_the_signatures_are_under_more_options(tmp_path: Path) -> None:
    kept = tmp_path / "signatures.txt"
    kept.write_text("=== AUTH FRAME ===\n", encoding="utf-8")
    async with open_rebuild(tmp_path, WITH_SHEETS) as desk:
        await desk.say_newest()
        await desk.wait_to_see("Review pages  r")
        await desk.press("m")
        await desk.wait_to_see("More options", "Signatures from", "the backup", "QR code density")
        await desk.press("down", "left")
        await desk.wait_to_see("More pages, easier to scan")
        await desk.press("escape")
        await desk.back()
        await desk.wait_to_see("QR code density", f"{desk.state.qr_chunk_size} bytes")
        await desk.press("m")
        await desk.wait_to_see("More options")
        await desk.press("enter")
        await desk.wait_to_see("Read the signatures from", "signatures.txt", "The backup")
        await desk.wait_to_light("signatures.txt")
        await desk.press("enter")
        await desk.wait_to_see("More options", "signatures.txt")
        source = desk.host.opened_backup.source
        assert source is not None
        assert source.signature_text == kept
        await desk.press("enter")
        await desk.wait_to_see("Read the signatures from")
        await desk.click("The backup")
        await desk.wait_to_see("More options", "the backup")
        source = desk.host.opened_backup.source
        assert source is not None
        assert source.signature_text is None


@on_the_desk
async def test_a_file_that_holds_no_signatures_is_refused(tmp_path: Path) -> None:
    (tmp_path / "photo.png").write_bytes(b"a picture")
    async with open_rebuild(tmp_path) as desk:
        await desk.say_newest()
        await desk.press("m")
        await desk.wait_to_see("More options", "the backup")
        await desk.press("enter")
        await desk.wait_to_see("Read the signatures from", "photo.png")
        await desk.wait_to_light("photo.png")
        await desk.press("enter")
        await desk.wait_to_see("Signatures come", "the backup")
        source = desk.host.opened_backup.source
        assert source is not None
        assert source.signature_text is None and source.signature_codes is None


@on_the_desk
async def test_two_changed_options_are_counted_in_the_bar(tmp_path: Path) -> None:
    (tmp_path / "signatures.txt").write_text("=== AUTH FRAME ===\n", encoding="utf-8")
    async with open_rebuild(tmp_path, WITH_SHEETS) as desk:
        await desk.say_newest()
        await desk.wait_to_see("Review pages  r")
        await desk.press("m")
        await desk.wait_to_see("More options", "Signatures from")
        await desk.press("enter")
        await desk.wait_to_see("Read the signatures from", "signatures.txt")
        await desk.wait_to_light("signatures.txt")
        await desk.press("enter")
        await desk.wait_to_see("More options", "signatures.txt")
        await desk.press("down", "left", "escape")
        await desk.back()
        await desk.wait_to_see("2 options changed")
