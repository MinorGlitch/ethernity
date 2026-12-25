"""The run of Add files on the desk: from the last look to each way it can end."""

from __future__ import annotations

import dataclasses
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from ethernity.tasks.add_files import AddFilesTaskState, UpdateFolderCheck
from ethernity.tasks.backup_snapshot import OpenBackupSnapshot
from ethernity.tasks.models import TaskExecutionResult
from tests.support.desk_add import (
    FINGERPRINT,
    FOLDER,
    AddDesk,
    backup_with_updates,
    files_to_add,
    held_leaving_out,
    open_add,
    refused_at_the_end,
    saved_at_once,
    saved_without_sheets,
    unreadable_codes,
)
from tests.support.desk_backup import on_the_desk
from tests.support.desk_open import HeldChecks, sheet

WITH_SHEETS = backup_with_updates(sheets=(sheet(1), sheet(2)))


def with_the_new_update() -> OpenBackupSnapshot:
    """The same backup, once the update that was made is loaded too."""

    snapshot = backup_with_updates(3, sheets=WITH_SHEETS.sheets)
    *others, newest = snapshot.versions
    return dataclasses.replace(
        snapshot, versions=(*others, dataclasses.replace(newest, fingerprint=FINGERPRINT))
    )


async def ready(desk: AddDesk) -> None:
    """Add a file, and say that nothing newer was printed."""

    await desk.wait_to_see("Choose files  r")
    await desk.add("keys.txt")
    await desk.say_newest()
    await desk.wait_to_see("Review pages  r")


@on_the_desk
async def test_the_last_look_says_what_the_update_is(tmp_path: Path) -> None:
    async with open_add(files_to_add(tmp_path)) as desk:
        await ready(desk)
        await desk.last_look()
        assert desk.sees("Create update 03?", "1 file, 500 B, on top of update 02")
        assert desk.sees("2 PDFs", "7 pages", "Once printed, update 03 is the newest.")
        assert desk.sees("Create 2 PDFs", "Go back")


@on_the_desk
async def test_the_last_look_does_not_ask_again_what_was_just_answered(tmp_path: Path) -> None:
    async with open_add(files_to_add(tmp_path)) as desk:
        await ready(desk)
        await desk.last_look()
        assert not desk.sees("may omit a newer")


@on_the_desk
async def test_the_last_look_calls_the_new_pages_an_update(tmp_path: Path) -> None:
    async with open_add(files_to_add(tmp_path)) as desk:
        await ready(desk)
        await desk.last_look()
        await desk.wait_to_see("■ Update 03", "■ Recovery guide")
        assert not desk.sees("■ Backup")


@on_the_desk
async def test_a_finished_update_says_where_to_keep_it_and_leaves_nothing_behind(
    tmp_path: Path,
) -> None:
    records = files_to_add(tmp_path)
    async with open_add(records) as desk:
        await ready(desk)
        await desk.run("Update 03 is ready", "2 PDFs, 7 pages, all checked")
        await desk.wait_to_see("Made on your word that 02 was the last update")
        assert (records / FOLDER).is_dir()
        assert not desk.sees("Try again")
        await desk.press("escape")
        await desk.wait_to_see("or open a backup you have")
        assert desk.host.opened_backup.source is None
        assert not desk.state.new_files


@on_the_desk
async def test_pressing_twice_opens_one_last_look(tmp_path: Path) -> None:
    asked: list[Any] = []
    async with open_add(files_to_add(tmp_path), run=lambda state: asked.append(state)) as desk:
        await ready(desk)
        await desk.press("r", "r")
        await desk.wait_to_see("Create update 03?", "enter go")
        await desk.press("escape")
        await desk.back()
        await desk.wait_to_see("Review pages  r")
        await desk.last_look()
        assert not asked


@on_the_desk
async def test_a_folder_that_is_chosen_after_r_is_the_one_that_counts(tmp_path: Path) -> None:
    look, made = HeldChecks(UpdateFolderCheck()), []
    (tmp_path / "elsewhere").mkdir()

    def run(state: AddFilesTaskState) -> TaskExecutionResult:
        made.append(state.output_dir)
        return saved_at_once(state)

    async with open_add(files_to_add(tmp_path), check_folder=look, run=run) as desk:
        try:
            await ready(desk)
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
        assert made == [tmp_path / "elsewhere" / FOLDER]


@on_the_desk
async def test_a_file_that_is_left_out_after_r_is_not_in_the_update(tmp_path: Path) -> None:
    records, look, made = files_to_add(tmp_path), HeldChecks(UpdateFolderCheck()), []

    def run(state: AddFilesTaskState) -> TaskExecutionResult:
        made.append(state.new_files)
        return saved_at_once(state)

    added = (records / "keys.txt", records / "insurance.pdf")
    with held_leaving_out() as leaving:
        async with open_add(tmp_path, check_folder=look, run=run, added=added) as desk:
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
            assert made == [(records / "insurance.pdf",)]


@on_the_desk
async def test_r_behind_a_dialog_opens_the_last_look_after_it(tmp_path: Path) -> None:
    look = HeldChecks(UpdateFolderCheck())
    async with open_add(files_to_add(tmp_path), check_folder=look) as desk:
        await ready(desk)
        await desk.nothing_at_work()
        await desk.look_behind_the_help(look)
        await desk.wait_to_see("Create update 03?", "enter go")


@on_the_desk
async def test_a_folder_that_came_meanwhile_stops_the_last_look(tmp_path: Path) -> None:
    records = files_to_add(tmp_path)
    async with open_add(records) as desk:
        await ready(desk)
        (records / FOLDER).mkdir()
        await desk.press("r")
        await desk.wait_to_see("Update 03 is already here", "Change folder  w")
        await desk.desk.settle()
        assert desk.task == "add_files"
        assert not desk.sees("Create update 03?")


@on_the_desk
async def test_a_folder_that_was_refused_is_changed_without_adding_the_files_again(
    tmp_path: Path,
) -> None:
    records = files_to_add(tmp_path)
    async with open_add(records, run=refused_at_the_end) as desk:
        await ready(desk)
        await desk.run("Update 03 was not made", "Nothing was saved")
        await desk.click("Choose another folder")
        await desk.wait_to_see("Save the update in")
        await desk.press("escape")
        await desk.back()
        assert desk.state.new_files == (records / "keys.txt",)


@on_the_desk
async def test_codes_that_can_not_be_read_back_lead_to_the_options(tmp_path: Path) -> None:
    records = files_to_add(tmp_path)
    async with open_add(records, run=unreadable_codes) as desk:
        await ready(desk)
        await desk.run("Update 03 was not made", "Use larger codes")
        await desk.click("Use larger codes")
        await desk.wait_to_see("More options", "QR code density", "esc close")
        assert desk.state.new_files == (records / "keys.txt",)


@pytest.mark.parametrize("drawn", [1, 3])
@on_the_desk
async def test_sheets_that_were_drawn_but_not_saved_have_no_tick(
    tmp_path: Path, drawn: int
) -> None:
    async with open_add(
        files_to_add(tmp_path), WITH_SHEETS, run=partial(saved_without_sheets, drawn=drawn)
    ) as desk:
        await ready(desk)
        await desk.press("tab", "tab", "right", "down", "right")
        await desk.wait_to_see("5 PDFs, 10 pages")
        await desk.run("Update 03 is saved, but its new sheets", "3 new sheets")
        await desk.wait_to_see("✓ Update", "✓ Guide", "× Sheet 1", "× Sheet 2", "× Sheet 3")


@on_the_desk
async def test_sheets_that_were_not_made_are_made_alone(tmp_path: Path) -> None:
    records = files_to_add(tmp_path)
    async with open_add(
        records,
        WITH_SHEETS,
        with_the_new_update(),
        run=saved_without_sheets,
    ) as desk:
        await ready(desk)
        await desk.press("tab", "tab", "right", "down", "right")
        await desk.wait_to_see("All 3 new sheets open it.", "5 PDFs, 10 pages")
        await desk.run("Update 03 is saved, but its new sheets", "3 new sheets")
        await desk.wait_to_see("Don't add the files again.", "Make only the sheets")
        await desk.wait_to_see("✓ Update", "× Sheet 1", "× Sheet 2", "× Sheet 3")
        assert not desk.sees("Try again")
        await desk.press("enter")
        await desk.back()
        await desk.wait_to_see("The fingerprint matches 03", "a new set", "Needed")
        assert desk.task == "replace_recovery_docs"
        # The update that was just made belongs to the backup, and no question is asked about it.
        opened = desk.host.opened_backup
        assert opened.source is not None
        assert records / FOLDER / "0-backup.pdf" in opened.source.paths
        assert opened.newest_answer == "fingerprint"
        replace = desk.host.tasks.replace_recovery_docs
        assert (replace.recovery_threshold, replace.recovery_document_count) == (3, 3)
        assert not desk.state.new_files
