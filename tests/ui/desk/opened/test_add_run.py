"""The run of Add files on the desk: from the last look to each way it can end."""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

from ethernity.app.desk.opening.backup_snapshot import OpenBackupSnapshot
from ethernity.app.desk.panels.add_facts import UpdateFolderCheck
from tests.support.desk import Host
from tests.support.opened_backup import HeldChecks, sheet
from tests.support.update_tasks import (
    FINGERPRINT,
    UPDATE_FOLDER,
    AddDesk,
    backup_with_updates,
    files_to_add,
    held_leaving_out,
    open_add,
    save_refused_at_the_end,
    saved_with_sheets,
    saved_without_sheets,
    unreadable_codes,
    update_saved_at_once,
)

# Sheets 1 and 3 of the original opened the backup.
_ORIGINAL = backup_with_updates().versions[0].fingerprint
_OPENED_WITH = tuple(dataclasses.replace(sheet(number), belongs_to=_ORIGINAL) for number in (1, 3))
WITH_SHEETS = backup_with_updates(sheets=(sheet(1), sheet(2)))


def with_the_new_update() -> OpenBackupSnapshot:
    """The same backup, once the update that was made is loaded too."""

    snapshot = backup_with_updates(3, sheets=WITH_SHEETS.sheets)
    *others, newest = snapshot.versions
    return dataclasses.replace(
        snapshot, versions=(*others, dataclasses.replace(newest, fingerprint=FINGERPRINT))
    )


@asynccontextmanager
async def open_ready(
    records: Path, *found: OpenBackupSnapshot, **options: Any
) -> AsyncIterator[AddDesk]:
    """Add files with one that was chosen before, and say that nothing newer was printed."""

    async with open_add(records, *found, added=[records / "keys.txt"], **options) as desk:
        await desk.say_newest()
        await desk.wait_to_see("Review pages  r")
        yield desk


async def test_a_finished_update_says_where_to_keep_it_and_leaves_nothing_behind(
    tmp_path: Path,
) -> None:
    records = files_to_add(tmp_path)
    submit = mock.Mock(wraps=update_saved_at_once)
    async with open_add(records, run=submit, host=Host()) as desk:
        await desk.wait_to_see("Choose files  r")
        await desk.add("keys.txt")
        await desk.say_newest()
        await desk.last_look()
        assert desk.sees("Create update 03?", "1 file, 500 B, on top of update 02")
        assert desk.sees("2 PDFs", "7 pages", "Once printed, update 03 is the newest.")
        assert desk.sees("Create 2 PDFs", "Go back")
        # That it is the newest was just answered.
        assert not desk.sees("may omit a newer")
        # The new pages are called an update.
        await desk.wait_to_see("■ Update 03", "■ Recovery guide")
        assert not desk.sees("■ Backup")
        await desk.press("enter")
        await desk.wait_for_ending("Update 03 is ready", "2 PDFs, 7 pages, all checked")
        await desk.wait_to_see("Made on your word that 02 was the last update")
        submit.assert_called_once()
        assert submit.call_args.args[0].output_dir == records / UPDATE_FOLDER
        assert not desk.sees("Try again")
        await desk.press("escape")
        await desk.wait_to_see("or open a backup you have")
        assert desk.host.opened_backup.source is None
        assert not desk.state.new_files


async def test_pressing_twice_opens_one_last_look(tmp_path: Path) -> None:
    submit = mock.Mock(wraps=update_saved_at_once)
    async with open_ready(files_to_add(tmp_path), run=submit) as desk:
        await desk.press("r", "r")
        await desk.wait_to_see("Create update 03?", "enter go")
        await desk.press("escape")
        await desk.back()
        await desk.wait_to_see("Review pages  r")
        await desk.last_look()
        submit.assert_not_called()


async def test_a_folder_that_is_chosen_after_r_is_the_one_that_counts(tmp_path: Path) -> None:
    look = HeldChecks(UpdateFolderCheck())
    (tmp_path / "elsewhere").mkdir()
    submit = mock.Mock(wraps=update_saved_at_once)
    async with open_ready(files_to_add(tmp_path), check_folder=look, run=submit) as desk:
        try:
            await desk.nothing_at_work()
            look.hold()
            await desk.press("r")
            await look.begin()
            await desk.press("w")
            await desk.wait_to_see("Save the update in", "elsewhere", "enter choose")
            await desk.wait_to_light("records")
            await desk.press("up", "enter")
        finally:
            look.end.set()
        # The r still counts, for the folder that was chosen after it.
        await desk.wait_to_see("Create update 03?", "enter go")
        await desk.press("enter")
        await desk.wait_to_see("Update 03 is ready")
        submit.assert_called_once()
        assert submit.call_args.args[0].output_dir == tmp_path / "elsewhere" / UPDATE_FOLDER


async def test_a_file_that_is_left_out_after_r_is_not_in_the_update(tmp_path: Path) -> None:
    records, look = files_to_add(tmp_path), HeldChecks(UpdateFolderCheck())
    submit = mock.Mock(wraps=update_saved_at_once)
    added = (records / "keys.txt", records / "insurance.pdf")
    with held_leaving_out() as leaving:
        async with open_add(tmp_path, check_folder=look, run=submit, added=added) as desk:
            await desk.say_newest()
            await desk.wait_to_see("Review pages  r")
            await desk.nothing_at_work()
            await desk.click("keys.txt")
            await desk.wait_to_see("x remove")
            look.hold()
            try:
                await desk.press("r")
                await look.begin()
                await desk.press("x")
                # The button has no key while the files change.
                await desk.wait_until_gone("Review pages  r")
            finally:
                look.end.set()
            await desk.only_one_at_work()
            leaving.set()
            # The r still counts, for the file that is left.
            await desk.wait_to_see("Create update 03?", "1 file, 1.0 KB", "enter go")
            await desk.press("enter")
            await desk.wait_to_see("Update 03 is ready")
            submit.assert_called_once()
            assert submit.call_args.args[0].new_files == (records / "insurance.pdf",)


async def test_a_folder_that_came_meanwhile_stops_the_last_look(tmp_path: Path) -> None:
    records = files_to_add(tmp_path)
    async with open_ready(records) as desk:
        (records / UPDATE_FOLDER).mkdir()
        await desk.press("r")
        await desk.wait_to_see("Update 03 is already here", "Change folder  w")
        await desk.nothing_at_work()
        assert desk.task == "add_files"
        assert not desk.sees("Create update 03?")


async def test_a_folder_that_was_refused_is_changed_without_adding_the_files_again(
    tmp_path: Path,
) -> None:
    records = files_to_add(tmp_path)
    (tmp_path / "elsewhere").mkdir()
    async with open_ready(records, run=save_refused_at_the_end) as desk:
        await desk.run("Update 03 was not made", "Nothing was saved")
        previous = desk.state.output_dir
        await desk.click("Choose another folder")
        await desk.wait_to_see("Save the update in", "elsewhere")
        await desk.press("escape")
        await desk.back()
        assert desk.state.output_dir == previous
        assert desk.state.new_files == (records / "keys.txt",)

        await desk.press("w")
        await desk.wait_to_see("Save the update in", "elsewhere")
        await desk.wait_to_light("records")
        await desk.press("up", "enter")
        await desk.back()
        assert desk.state.output_dir == tmp_path / "elsewhere" / UPDATE_FOLDER
        assert desk.state.new_files == (records / "keys.txt",)


async def test_codes_that_can_not_be_read_back_lead_to_the_options(tmp_path: Path) -> None:
    records = files_to_add(tmp_path)
    async with open_ready(records, run=unreadable_codes) as desk:
        await desk.run("Update 03 was not made", "Use larger codes")
        await desk.click("Use larger codes")
        await desk.wait_to_see("More options", "QR code density", "esc close")
        assert desk.state.new_files == (records / "keys.txt",)


async def require_three_shards(desk: AddDesk) -> None:
    await desk.press("tab", "tab", "right")
    await desk.wait_to_see("Any 2 of the 3 new shards", "Needed")
    await desk.press("down", "right")
    await desk.wait_to_see("All 3 new shards open it.", "5 PDFs, 10 pages")


async def test_a_partial_shard_set_has_no_ticks_and_explains_the_error(tmp_path: Path) -> None:
    async with open_ready(
        files_to_add(tmp_path), WITH_SHEETS, run=partial(saved_without_sheets, drawn=1)
    ) as desk:
        await require_three_shards(desk)
        await desk.run("Update 03 is saved, but its new shards", "3 new shards")
        await desk.wait_to_see("✓ Update", "✓ Guide", "× Shard 1", "× Shard 2", "× Shard 3")
        assert desk.says("✓ Update 03 2 PDFs, 7 pages", "× 3 new shards not made")
        assert desk.says("Don't add the files again. It has them.", "e shows the error itself")
        await desk.press("e")
        await desk.wait_to_see("What the error says", "Not created: no ink")


async def test_sheets_that_were_not_made_are_made_alone(tmp_path: Path) -> None:
    records = files_to_add(tmp_path)
    async with open_ready(
        records,
        WITH_SHEETS,
        with_the_new_update(),
        run=saved_without_sheets,
    ) as desk:
        await require_three_shards(desk)
        await desk.run("Update 03 is saved, but its new shards", "3 new shards")
        await desk.wait_to_see("Don't add the files again.", "Make only the shards")
        await desk.wait_to_see("✓ Update", "× Shard 1", "× Shard 2", "× Shard 3")
        assert not desk.sees("Try again")
        await desk.press("enter")
        await desk.back()
        await desk.wait_to_see("The fingerprint matches 03", "a new set", "Needed")
        assert desk.task == "replace_recovery_docs"
        # The update that was just made belongs to the backup, and no question is asked about it.
        opened = desk.host.opened_backup
        assert opened.source is not None
        assert records / UPDATE_FOLDER / "0-backup.pdf" in opened.source.paths
        assert opened.newest_answer == "fingerprint"
        replace = desk.host.tasks.replace_recovery_docs
        assert (replace.recovery_threshold, replace.recovery_document_count) == (3, 3)
        assert not desk.state.new_files


@pytest.mark.parametrize(
    "opening,save,ending,expected,absent",
    [
        (
            backup_with_updates(sheets=_OPENED_WITH),
            saved_with_sheets,
            "Update 03 is ready",
            ("Shard 1", "Shard 2", "Shard 3"),
            "Passphrase",
        ),
        (
            backup_with_updates(sheets=_OPENED_WITH),
            partial(saved_without_sheets, drawn=3),
            "Update 03 is saved",
            ("Shard 1", "Shard 3"),
            "Shard 2",
        ),
        (
            backup_with_updates(by_passphrase=True),
            update_saved_at_once,
            "Update 03 is ready",
            ("Passphrase",),
            "Shard 1",
        ),
    ],
    ids=["new shards", "drawn but unsaved shards", "passphrase"],
)
async def test_pdf_test_offers_only_the_keys_of_the_saved_update(
    tmp_path: Path,
    opening: OpenBackupSnapshot,
    save,
    ending: str,
    expected: tuple[str, ...],
    absent: str,
) -> None:
    async with open_ready(files_to_add(tmp_path), opening, run=save, animated=False) as desk:
        if not opening.by_passphrase:
            await require_three_shards(desk)
        await desk.run(ending)
        await desk.press("t")
        await desk.wait_to_see("What do you want to test?")
        await desk.press("down")
        await desk.wait_to_see(*expected)
        assert not desk.sees(absent)
