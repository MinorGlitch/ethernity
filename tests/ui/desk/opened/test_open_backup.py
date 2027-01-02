"""What the desk shows about an opened backup, and what the user can do about it."""

from __future__ import annotations

import asyncio
import errno
from collections.abc import Sequence
from contextlib import AbstractAsyncContextManager
from pathlib import Path
from threading import Event
from unittest import mock

import pytest
from textual import events

from ethernity.app.desk.opening.backup_files import PagesToAdd
from ethernity.app.desk.opening.backup_snapshot import BackupSource, OpenBackupSnapshot, OpenTask
from ethernity.app.desk.panels.versions import VersionList
from tests.support.desk import Host
from tests.support.new_place_tasks import open_rebuild, open_restore
from tests.support.opened_backup import (
    WRONG_PASSPHRASE,
    Checker,
    MadeUp,
    OpenedBackup,
    fingerprint_of,
    locked_snapshot,
    open_backup,
    open_snapshot,
    sheet,
)
from tests.support.samples import SMALLEST_WINDOW
from tests.support.update_tasks import files_to_add, open_add, open_replace
from tests.support.waiting import PATIENCE, wait_for_the_test

# Not on the disk: what is in it is made up.
PAGES = BackupSource("folder", (Path("/visual-fixtures/backup-8d44f129"),))
ASKS = "Did you ever print an update 03?"
_EVERY_TASK: tuple[tuple[str, OpenTask], ...] = (
    ("4", "rebuild"),
    ("3", "replace_recovery_docs"),
    ("2", "add_files"),
    ("1", "restore"),
)


@pytest.mark.parametrize(
    "open_task,title",
    [
        (open_add, "Create update 03?"),
        (open_replace, "Create 3 new shards?"),
        (open_rebuild, "Create this new backup?"),
        (open_restore, "Restore these files?"),
    ],
)
async def test_unreadable_pages_block_review_until_retry(tmp_path: Path, open_task, title) -> None:
    if open_task is open_add:
        records = files_to_add(tmp_path)
        task = open_add(records, added=[records / "keys.txt"])
    else:
        task = open_task(tmp_path)
    async with task as desk:
        if open_task in (open_add, open_rebuild):
            await desk.say_newest()
        await desk.wait_to_see(
            "Restore files  r" if open_task is open_restore else "Review pages  r"
        )
        selected = desk.task
        failure = TimeoutError(errno.ETIMEDOUT, "quokka lantern")
        with mock.patch.object(type(desk.state), "assess_source", side_effect=failure):
            await desk.press("r")
            await desk.wait_to_see("The pages can't be read")
            assert not desk.sees("quokka")
            assert not desk.sees(title)
            assert desk.task == selected
        await desk.press("r")
        await desk.wait_to_see(title, "enter go")


async def test_with_nothing_open_the_first_way_is_lit(tmp_path: Path) -> None:
    async with open_backup(tmp_path) as opened:
        await opened.wait_to_see("Nothing is open yet", "Open a backup first")
        assert not opened.sees("more options")
        await opened.desk.until(
            lambda: "Open a folder, scans or PDFs" in opened.lit_words, "the way"
        )
        await opened.press("enter")
        await opened.wait_to_see("Open a backup", "enter choose")


async def test_while_the_pages_are_read_something_has_the_focus(tmp_path: Path) -> None:
    read = MadeUp(open_snapshot(), held=True)
    async with open_backup(tmp_path, read=read, source=PAGES) as opened:
        await opened.wait_to_see("Reading", "Still reading it")
        assert opened.something_has_the_focus
        # The keys work meanwhile, and going from task to task does not begin again.
        await opened.go_to("2", "add_files")
        await opened.go_to("1", "restore")
        read.end.set()
        await opened.wait_to_see("signed, unlocked", "update 02")
        assert opened.something_has_the_focus
        assert len(read.readings) == 1


async def test_unlocking_says_that_it_takes_a_while(tmp_path: Path) -> None:
    read = MadeUp(locked_snapshot(), open_snapshot())
    async with open_backup(tmp_path, read=read, source=PAGES) as opened:
        await opened.wait_to_see("signed, locked")
        read.end.clear()
        await opened.type_passphrase("words")
        opened.tell_unlocking(locked_snapshot())
        await opened.wait_to_see("Unlocking", "slow on purpose", "Unlocking it")
        assert opened.something_has_the_focus
        read.end.set()
        await opened.wait_to_see("signed, unlocked")


async def test_only_one_reading_at_a_time_when_another_backup_is_opened(tmp_path: Path) -> None:
    read = MadeUp(open_snapshot(), held=True)
    async with open_backup(tmp_path, read=read, source=_first(tmp_path)) as opened:
        await opened.wait_to_see("Still reading it")
        await asyncio.to_thread(_wait_for, read)
        await opened.open("second")
        await opened.wait_to_see("second/", "reading")
        read.end.set()
        await opened.wait_to_see("second/", "signed, unlocked")
        assert [found.source.name for found in read.readings][-1].endswith("second")
        assert (len(read.readings), read.most_at_work) == (2, 1)


async def test_coming_back_during_a_reading_waits_for_it_to_end(tmp_path: Path) -> None:
    read = MadeUp(open_snapshot(), held=True)
    async with open_backup(tmp_path, read=read, source=PAGES, host=Host()) as opened:
        await opened.wait_to_see("Still reading it")
        await asyncio.to_thread(_wait_for, read)
        await opened.press("escape")
        await opened.wait_to_see("backups that live on paper")
        await opened.press("r")
        await opened.wait_to_see("Still reading it")
        read.end.set()
        await opened.wait_to_see("signed, unlocked")
        assert read.most_at_work == 1


def _first(folder: Path) -> BackupSource:
    """The first of two backups, which are beside each other on the disk."""
    for name in ("first", "second"):
        (folder / name).mkdir()
    return BackupSource("folder", (folder / "first",))


def _wait_for(read: MadeUp) -> None:
    """Wait in a thread until a reading has begun."""
    if not read.begun.wait(PATIENCE):
        raise TimeoutError("Nothing was read")


async def test_a_task_that_cannot_be_used_yet_says_why(tmp_path: Path) -> None:
    sealed = open_snapshot(sealed=True)
    async with open_backup(tmp_path, read=MadeUp(sealed), source=PAGES) as opened:
        await opened.wait_to_see("signed, unlocked")
        await opened.go_to("2", "add_files")
        await opened.wait_to_see("Not with this backup", "This backup is sealed. It can't be")
        await opened.go_to("3", "replace_recovery_docs")
        await opened.wait_to_see("New shards need its signing-key", "Load signing-key shards")
        assert not opened.sees("Review pages")
        await opened.press("a")
        await opened.wait_to_see("Load signing-key shards", "enter choose")


async def test_each_task_offers_both_ways_to_unlock_the_same_backup(tmp_path: Path) -> None:
    async with open_backup(tmp_path, read=MadeUp(locked_snapshot()), source=PAGES) as opened:
        await opened.wait_to_see("signed, locked")
        for number, task in _EVERY_TASK:
            await opened.go_to(number, task)
            await opened.wait_to_see("Unlock it first", "Load shards", "Type the passphrase")
            assert not opened.sees("Review pages  r")
            assert not opened.sees("Your passphrase will be")


@pytest.mark.parametrize(
    "key, name",
    [
        ("a", "Load shards"),
        ("p", "Type the passphrase"),
        ("o", "Open a backup"),
    ],
)
async def test_a_dialog_that_was_closed_changes_nothing(
    tmp_path: Path, key: str, name: str
) -> None:
    read = MadeUp(locked_snapshot(sheet(1)))
    async with open_backup(tmp_path, read=read, source=PAGES) as opened:
        await opened.wait_to_see("1 of 2 shards", "shard 2 or 3")
        lit = opened.lit_words
        await opened.press(key)
        await opened.wait_for_dialog(name)
        await opened.press("escape")
        await opened.back()
        assert opened.lit_words == lit
        assert len(read.readings) == 1


async def test_the_button_does_what_helps_with_a_problem(tmp_path: Path) -> None:
    found = locked_snapshot(problem=WRONG_PASSPHRASE)
    async with open_backup(tmp_path, read=MadeUp(found), source=PAGES) as opened:
        # A typed passphrase was wrong, so its dialog is there already.
        await opened.wait_to_see("signed, locked", "esc close")
        await opened.press("escape")
        await opened.back()
        await opened.wait_to_see("Change the passphrase  p")
        await opened.press("tab", "enter")
        await opened.wait_for_dialog("Type the passphrase")


# Versions


async def test_up_and_down_choose_the_version_to_restore(tmp_path: Path) -> None:
    async with open_backup(tmp_path, read=MadeUp(open_snapshot()), source=PAGES) as opened:
        await opened.wait_to_see("newest you loaded")
        assert opened.tasks.restore.target == "latest"
        assert not opened.sees(ASKS)
        await opened.press("up")
        await opened.desk.until(lambda: opened.tasks.restore.extension_index == 1, "update 01")
        stale = opened.screen.query_one(VersionList).last_told
        assert stale is not None
        await opened.press("up")
        await opened.desk.until(lambda: opened.tasks.restore.target == "original", "the original")
        opened.screen.post_message(stale)
        await opened.desk.settle()
        assert opened.lit_version == opened.chosen_version == "original"
        # The choice is still there after a look at another task.
        await opened.go_to("2", "add_files")
        await opened.go_to("1", "restore")
        await opened.press("down")
        await opened.desk.until(lambda: opened.tasks.restore.extension_index == 1, "update 01")


async def press_during_reload(opened: OpenedBackup, first: str, second: str) -> None:
    """Send the second key after the old rows leave but before a new row is lit."""
    versions = opened.screen.query_one(VersionList)
    extend = versions.extend
    sent = False

    def refill(rows):
        nonlocal sent
        if not sent and versions.choosing and not opened.lit_version:
            sent = True
            opened.host.post_message(events.Key(second, None).set_sender(opened.host))
        return extend(rows)

    with mock.patch.object(versions, "extend", refill):
        await opened.press(first)
        await opened.desk.until(lambda: sent, "the versions to reload")


@pytest.mark.parametrize("key,version", [("up", "update 01"), ("down", "update 03")])
async def test_a_step_while_the_list_is_refilling_starts_from_the_chosen_version(
    tmp_path: Path, key: str, version: str
) -> None:
    read = MadeUp(open_snapshot(updates=4))
    async with open_backup(tmp_path, read=read, source=PAGES) as opened:
        await opened.wait_to_see("newest you loaded")
        await opened.press("up", "up")
        await opened.desk.until(lambda: opened.chosen_version == "update 02", "the middle update")
        await opened.go_to("2", "add_files")
        await press_during_reload(opened, "1", key)
        await opened.desk.until(
            lambda: opened.lit_version == opened.chosen_version == version, version
        )


@pytest.mark.parametrize(
    "keys, version, target",
    [
        (("up", "up", "2", "1"), "original", "original"),
        (("up", "down", "up"), "update 01", "specific_update"),
        (("2", "1", "up", "up"), "original", "original"),
    ],
)
async def test_quick_keys_end_on_the_version_they_lead_to(
    tmp_path: Path, keys: tuple[str, ...], version: str, target: str
) -> None:
    async with open_backup(tmp_path, read=MadeUp(open_snapshot()), source=PAGES) as opened:
        await opened.wait_to_see("newest you loaded")
        await opened.desk.press_at_once(*keys)
        await opened.desk.until(
            lambda: opened.lit_version == opened.chosen_version == version, version
        )
        assert opened.tasks.restore.target == target


async def test_the_line_of_keys_is_of_the_lit_option_when_a_key_comes_early(tmp_path: Path) -> None:
    unsigned = open_snapshot(signatures="missing", unsigned=True)
    async with open_backup(tmp_path, read=MadeUp(unsigned), source=PAGES) as opened:
        await opened.wait_to_see("newest you loaded")
        await opened.press("m")
        await opened.wait_to_see("More options", "Unsigned pages", "change")
        # Unsigned pages are allowed, so the backup is read again behind the options.
        await press_during_reload(opened, "right", "down")
        await opened.wait_to_see("More options", "allow", "enter choose")
        assert not opened.sees("←→ change")


async def test_the_chosen_one_of_many_versions_is_in_view(tmp_path: Path) -> None:
    read = MadeUp(open_snapshot(updates=15))
    async with open_backup(tmp_path, read=read, source=PAGES, size=SMALLEST_WINDOW) as opened:
        await opened.wait_to_see("update 15", "newest you loaded")
        await opened.press(*["up"] * 15)
        await opened.wait_to_see("original")
        await opened.press("down", "down")
        await opened.go_to("3", "replace_recovery_docs")
        await opened.wait_to_see("new shards")
        await opened.go_to("1", "restore")
        await opened.wait_to_see("update 02")
        assert opened.lit_version == opened.chosen_version == "update 02"


async def test_another_backup_starts_with_its_newest_version(tmp_path: Path) -> None:
    async with open_backup(
        tmp_path, read=MadeUp(open_snapshot()), source=_first(tmp_path)
    ) as opened:
        await opened.wait_to_see("newest you loaded")
        await opened.press("up")
        await opened.desk.until(lambda: opened.tasks.restore.extension_index == 1, "update 01")
        await opened.go_to("2", "add_files")
        await opened.open("second")
        await opened.wait_to_see("second/", "signed, unlocked")
        await opened.go_to("1", "restore")
        assert opened.tasks.restore.target == "latest"


# Whether it is the newest


def _asks(
    tmp_path: Path,
    check: Checker | None = None,
    source: BackupSource = PAGES,
) -> AbstractAsyncContextManager[OpenedBackup]:
    return open_backup(
        tmp_path, task="add_files", read=MadeUp(open_snapshot()), check=check, source=source
    )


async def test_the_question_has_the_focus_and_enter_alone_answers_nothing(tmp_path: Path) -> None:
    async with _asks(tmp_path) as opened:
        await opened.wait_to_see(ASKS, "No, 02 is the last one", "Yes, load it")
        await opened.press("enter")
        assert opened.sees(ASKS)
        assert opened.host.opened_backup.newest_answer is None
        await opened.press("down")
        await opened.desk.press_at_once("enter", "enter")
        await opened.wait_to_see("You said 02 is the last one.")
        assert opened.host.opened_backup.newest_answer == "said_last"
        assert opened.tasks.add_files.allow_stale_head


async def test_a_double_click_on_an_answer_gives_it_once(tmp_path: Path) -> None:
    answer = "No, 02 is the last one"
    async with _asks(tmp_path) as opened:
        await opened.wait_to_see(ASKS, answer)
        await opened.desk.click_at_once(answer, answer)
        await opened.wait_to_see("You said 02 is the last one.")
        assert opened.host.opened_backup.newest_answer == "said_last"


async def test_the_answers_are_in_view_below_many_updates(tmp_path: Path) -> None:
    read = MadeUp(open_snapshot(updates=9))
    async with open_backup(
        tmp_path, task="add_files", read=read, source=PAGES, size=SMALLEST_WINDOW
    ) as opened:
        await opened.wait_to_see("No, 09 is the last one", "Yes, load it", "Not sure")


async def test_the_answer_holds_for_every_task_and_can_be_changed(tmp_path: Path) -> None:
    async with _asks(tmp_path) as opened:
        await opened.wait_to_see(ASKS)
        await opened.press("n")
        await opened.wait_to_see("You said 02 is the last one.", "Change the answer")
        await opened.go_to("4", "rebuild")
        await opened.wait_to_see("You said 02 is the last one.")
        await opened.press("n")
        await opened.wait_to_see(ASKS)


async def test_a_newer_update_is_loaded_with_the_pages_that_are_there(tmp_path: Path) -> None:
    folder = tmp_path / "will"
    folder.mkdir()
    (tmp_path / "update-03").mkdir()
    read = MadeUp(open_snapshot(), open_snapshot(updates=3))
    source = BackupSource("folder", (folder,))
    async with open_backup(tmp_path, task="add_files", read=read, source=source) as opened:
        await opened.wait_to_see(ASKS)
        await opened.press("y")
        await opened.wait_to_see("Load the newer update", "loaded")
        await opened.pick("Load the newer update", "update-03")
        await opened.wait_to_see("Did you ever print an update 04?", "2 files")
        assert read.readings[-1].source.paths == (folder, tmp_path / "update-03")


async def test_an_error_while_new_pages_are_looked_at_leaves_the_backup_open(
    tmp_path: Path,
) -> None:
    def fail(_paths: Sequence[Path]) -> PagesToAdd:
        raise KeyError("a line of the page")

    (tmp_path / "update-03").mkdir()
    source = _first(tmp_path)
    async with _asks(tmp_path, source=source, check=fail) as opened:
        await opened.wait_to_see(ASKS)
        await opened.press("y")
        await opened.pick("Load the newer update", "update-03")
        await opened.wait_to_see("Something went wrong. Nothing is added.", ASKS)
        assert not opened.sees("a line of the page")
        assert opened.host.opened_backup.source == source


async def test_another_backup_can_be_opened_while_new_pages_are_looked_at(tmp_path: Path) -> None:
    begun, end = Event(), Event()

    def check(paths: Sequence[Path]) -> PagesToAdd:
        begun.set()
        wait_for_the_test(end, "the look at the new pages")
        return PagesToAdd(tuple(paths))

    (tmp_path / "update-03").mkdir()
    async with _asks(tmp_path, source=_first(tmp_path), check=check) as opened:
        await opened.wait_to_see(ASKS)
        await opened.press("y")
        try:
            await opened.pick("Load the newer update", "update-03")
            await opened.wait_to_see("Still reading it")
            assert await asyncio.to_thread(begun.wait, PATIENCE)
            await opened.open("second")
            await opened.wait_to_see("second/", "signed, unlocked", ASKS)
        finally:
            end.set()
        # What was found is for the first backup, so nothing in view tells that it has come.
        await opened.nothing_at_work()
        second = opened.host.opened_backup.source
        assert second is not None and [path.name for path in second.paths] == ["second"]


async def test_the_right_fingerprint_answers_the_question(tmp_path: Path) -> None:
    async with _asks(tmp_path) as opened:
        await opened.wait_to_see(ASKS)
        await opened.press("f")
        await opened.wait_to_see("Is update 02 the last one you printed?", "Not checked yet.")
        typed = fingerprint_of(2)
        await opened.type(typed[:12])
        await opened.wait_to_see("12 of 64")
        # What is missing is not told, so that nobody copies it from the screen. The made-up
        # fingerprints differ in their first character only, so look for the groups as they are
        # shown: the folder of the update carries the same characters from the original's.
        assert opened.sees(f"{typed[4:8]}  {typed[8:12]}")
        assert not opened.sees(f"{typed[8:12]}  {typed[12:16]}")
        await opened.type(typed[12:])
        await opened.press("enter")
        await opened.back()
        await opened.wait_to_see("The fingerprint matches 02.")
        assert opened.tasks.add_files.expected_head_doc_hash == typed


async def test_a_different_fingerprint_leads_to_loading_the_newer_update(tmp_path: Path) -> None:
    async with _asks(tmp_path) as opened:
        await opened.wait_to_see(ASKS)
        await opened.press("f")
        await opened.wait_to_see("Not checked yet.")
        await opened.type("ab" * 10)
        await opened.press("enter")
        assert opened.sees("Is update 02 the last one you printed?")
        await opened.type("ab" * 22)
        await opened.press("enter")
        await opened.wait_to_see("Load the newer update")


# What is not lost, and what is not told


async def test_the_backup_is_held_once_wherever_the_user_was(tmp_path: Path) -> None:
    async with open_backup(tmp_path, read=MadeUp(open_snapshot()), source=PAGES) as opened:
        await opened.wait_to_see("signed, unlocked")
        for key, task in (("2", "add_files"), ("3", "replace_recovery_docs"), ("4", "rebuild")):
            await opened.go_to(key, task)  # type: ignore[arg-type]
        await opened.press("ctrl+c")
        await opened.wait_to_see("Quit and lose this?")
        assert opened.desk.text.count("an opened backup") == 1


async def test_quitting_names_an_edited_passphrase_without_showing_it(tmp_path: Path) -> None:
    read = MadeUp(locked_snapshot(), locked_snapshot(problem=WRONG_PASSPHRASE))
    async with open_backup(tmp_path, read=read, source=PAGES) as opened:
        await opened.wait_to_see("signed, locked")
        await opened.type_passphrase("marmalade")
        await opened.wait_to_see("This didn't open the backup")
        await opened.type("x")
        await opened.press("ctrl+c")
        await opened.wait_to_see("Quit and lose this?", "a passphrase", "an opened backup")
        assert not opened.sees("marmalade")


async def test_pasted_text_is_named_before_quitting(tmp_path: Path) -> None:
    async with open_backup(tmp_path) as opened:
        await opened.press("t")
        await opened.wait_to_see("Type or paste the text")
        await opened.type("ybnd")
        await opened.press("ctrl+c")
        await opened.wait_to_see("Quit and lose this?", "the text of a guide")


def _never_opens(_reading: object) -> OpenBackupSnapshot:
    raise RuntimeError("quokka 77 lantern")


async def test_an_error_while_reading_is_told_without_its_text(tmp_path: Path) -> None:
    async with open_backup(tmp_path, read=_never_opens, source=PAGES) as opened:
        await opened.wait_to_see("This backup can't be opened", "Choose something else")
        assert not opened.sees("quokka")
