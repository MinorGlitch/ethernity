"""The run of Rebuild on the desk: from the last look to each way it can end."""

from __future__ import annotations

import errno
from pathlib import Path
from unittest import mock

from ethernity.jobs.rebuild.request import RebuildRequest
from ethernity.jobs.shared.backup_facts import BackupResult
from ethernity.jobs.shared.issues import JobIssue
from tests.support.desk import Host
from tests.support.new_place_tasks import BARE, open_rebuild
from tests.support.samples import LARGE_WINDOW


async def test_the_new_backup_is_ready_and_the_old_sheets_still_matter(tmp_path: Path) -> None:
    async with open_rebuild(tmp_path, host=Host()) as desk:
        await desk.wait_to_see("Files inside", "17.6 KB", "legal/", "will-2026.pdf", "1.4 KB")
        await desk.wait_to_see("one new combined backup", "New shards", "about 9")
        await desk.wait_to_see("1 question left", "backup-‹id›/", "new folder here")
        assert not desk.sees("left out") and not desk.sees("not in this one")
        assert not desk.sees("Your passphrase will be")
        await desk.press("r")
        assert desk.task == "rebuild"
        await desk.say_newest()
        await desk.wait_to_see("About 12 pages and new shards", "Review pages  r")

        await desk.look()
        assert desk.sees("with everything up to update 02", "New shards")
        assert desk.sees("The passphrase stays the same", "Use New backup to change it.")
        assert desk.sees("Create the PDFs")
        assert not desk.sees("may omit a newer")
        await desk.press("enter")
        await desk.desk.until(lambda: bool(desk.run.states), "the run")
        (run,) = desk.run.states
        assert isinstance(run, RebuildRequest) and not run.allow_printed_passphrase
        desk.run.go_on_to("begin 1")
        await desk.wait_to_see("Making your new backup")
        await desk.end("Your new backup is ready", "6 PDFs, 15 pages, all checked")
        await desk.wait_to_see("Keep the old shards safe or destroy them")
        await desk.wait_to_see("They hold the same passphrase.", "The passphrase stays the same")
        # It is over: Home comes next, and nothing of the backup is kept.
        await desk.press("escape")
        await desk.wait_to_see("backups that live on paper")
        assert desk.host.opened_backup.source is None


async def test_a_last_look_that_is_refused_says_why_and_makes_nothing(tmp_path: Path) -> None:
    async with open_rebuild(tmp_path, size=LARGE_WINDOW) as desk:
        await desk.say_newest()
        await desk.wait_to_see("Review pages  r")
        issue = JobIssue(
            code="REFUSED", message="Page 4 of the old backup is missing.", section="source"
        )
        with mock.patch.object(RebuildRequest, "issues", return_value=(issue,)):
            await desk.press("r")
            await desk.wait_to_see("Create this new backup?", issue.message)
        await desk.press("enter")
        await desk.back()
        await desk.wait_to_see("Review pages  r")
        assert not desk.run.states


async def test_the_result_says_which_paper_holds_the_passphrase(tmp_path: Path) -> None:
    async with open_rebuild(tmp_path, BARE) as desk:
        await desk.say_newest()
        await desk.press("g")
        await desk.look("Print the passphrase in the guide?")
        await desk.press("up")
        focused = desk.host.screen.focused
        assert focused is not None
        assert (
            focused.styles.background.hex.lower() == desk.host.get_css_variables()["error"].lower()
        )
        await desk.press("enter")
        await desk.desk.until(lambda: bool(desk.run.states), "the run")
        (run,) = desk.run.states
        assert isinstance(run, RebuildRequest) and run.allow_printed_passphrase
        assert BARE.newest is not None and run.expected_head_doc_hash == BARE.newest.fingerprint
        await desk.end("Your new backup is ready", "The passphrase is printed in the guide")
        await desk.wait_to_see("The passphrase stays the same")


async def test_stopping_a_rebuild_returns_to_review_with_the_same_version(tmp_path: Path) -> None:
    async with open_rebuild(tmp_path) as desk:
        await desk.say_newest()
        await desk.start()
        desk.run.go_on_to("begin 1")
        await desk.wait_to_see("Making your new backup", "esc")
        await desk.press("escape")
        await desk.wait_to_see("Stopping")
        await desk.end("Stopped", "Nothing was saved")
        assert desk.desk.result is None
        await desk.press("escape")
        await desk.back()
        await desk.wait_to_see("Review pages  r", "You said 02 is the last one.")


async def test_without_room_another_folder_can_be_chosen(tmp_path: Path) -> None:
    async with open_rebuild(tmp_path) as desk:
        await desk.say_newest()
        await desk.start()
        desk.run.error = OSError(errno.ENOSPC, "No space left", str(tmp_path))
        await desk.end("Your new backup was not made", "The disk is full.")
        await desk.click("Choose another folder")
        await desk.wait_to_see("Save the backup in")


def _unplugged(_result: BackupResult) -> BackupResult:
    raise OSError(errno.ENXIO, "Device not configured")


async def test_what_may_be_there_is_looked_at_and_not_made_twice(tmp_path: Path) -> None:
    async with open_rebuild(tmp_path) as desk:
        desk.run.afterwards = _unplugged
        await desk.say_newest()
        await desk.start()
        await desk.end("Look in the folder first")
        assert not desk.sees("Try again")
