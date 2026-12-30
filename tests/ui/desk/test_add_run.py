"""The run of Add files on the desk: from the last look to each way it can end."""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from ethernity.app.desk.opening.backup_snapshot import OpenBackupSnapshot
from ethernity.app.desk.panels.add_facts import UpdateFolderCheck
from ethernity.app.desk.pictures.press import KeyTestPicture
from ethernity.app.desk.printing.page_plan import DocumentPages
from ethernity.app.desk.screens.run import RunScreen
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.add_files.service import AddFilesExecutionResult
from tests.support.desk import on_the_desk
from tests.support.opened_backup import HeldChecks, sheet
from tests.support.update_tasks import (
    FINGERPRINT,
    UPDATE_FOLDER,
    AddDesk,
    backup_with_updates,
    files_to_add,
    held_leaving_out,
    open_add,
    saved_without_sheets,
    unreadable_codes,
    update_refused_at_the_end,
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


@on_the_desk
async def test_the_last_look_says_what_the_update_is_and_asks_nothing_again(tmp_path: Path) -> None:
    async with open_ready(files_to_add(tmp_path)) as desk:
        await desk.last_look()
        assert desk.sees("Create update 03?", "1 file, 500 B, on top of update 02")
        assert desk.sees("2 PDFs", "7 pages", "Once printed, update 03 is the newest.")
        assert desk.sees("Create 2 PDFs", "Go back")
        # That it is the newest was just answered.
        assert not desk.sees("may omit a newer")
        # The new pages are called an update.
        await desk.wait_to_see("■ Update 03", "■ Recovery guide")
        assert not desk.sees("■ Backup")
        assert not desk.sees("may omit a newer")


@on_the_desk
async def test_a_finished_update_says_where_to_keep_it_and_leaves_nothing_behind(
    tmp_path: Path,
) -> None:
    records = files_to_add(tmp_path)
    async with open_add(records) as desk:
        await desk.wait_to_see("Choose files  r")
        await desk.add("keys.txt")
        await desk.say_newest()
        await desk.run("Update 03 is ready", "2 PDFs, 7 pages, all checked")
        await desk.wait_to_see("Made on your word that 02 was the last update")
        assert (records / UPDATE_FOLDER).is_dir()
        assert not desk.sees("Try again")
        await desk.press("escape")
        await desk.wait_to_see("or open a backup you have")
        assert desk.host.opened_backup.source is None
        assert not desk.state.new_files


@on_the_desk
async def test_pressing_twice_opens_one_last_look(tmp_path: Path) -> None:
    asked: list[Any] = []
    async with open_ready(files_to_add(tmp_path), run=lambda state: asked.append(state)) as desk:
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

    def run(state: AddFilesRequest) -> AddFilesExecutionResult:
        made.append(state.output_dir)
        return update_saved_at_once(state)

    async with open_ready(files_to_add(tmp_path), check_folder=look, run=run) as desk:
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
        assert made == [tmp_path / "elsewhere" / UPDATE_FOLDER]


@on_the_desk
async def test_a_file_that_is_left_out_after_r_is_not_in_the_update(tmp_path: Path) -> None:
    records, look, made = files_to_add(tmp_path), HeldChecks(UpdateFolderCheck()), []

    def run(state: AddFilesRequest) -> AddFilesExecutionResult:
        made.append(state.new_files)
        return update_saved_at_once(state)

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
    async with open_ready(files_to_add(tmp_path), check_folder=look) as desk:
        await desk.nothing_at_work()
        await desk.look_behind_the_help(look)
        await desk.wait_to_see("Create update 03?", "enter go")


@on_the_desk
async def test_a_folder_that_came_meanwhile_stops_the_last_look(tmp_path: Path) -> None:
    records = files_to_add(tmp_path)
    async with open_ready(records) as desk:
        (records / UPDATE_FOLDER).mkdir()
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
    async with open_ready(records, run=update_refused_at_the_end) as desk:
        await desk.run("Update 03 was not made", "Nothing was saved")
        await desk.click("Choose another folder")
        await desk.wait_to_see("Save the update in")
        await desk.press("escape")
        await desk.back()
        assert desk.state.new_files == (records / "keys.txt",)


@on_the_desk
async def test_codes_that_can_not_be_read_back_lead_to_the_options(tmp_path: Path) -> None:
    records = files_to_add(tmp_path)
    async with open_ready(records, run=unreadable_codes) as desk:
        await desk.run("Update 03 was not made", "Use larger codes")
        await desk.click("Use larger codes")
        await desk.wait_to_see("More options", "QR code density", "esc close")
        assert desk.state.new_files == (records / "keys.txt",)


@pytest.mark.parametrize("drawn", [1, 3])
@on_the_desk
async def test_sheets_that_were_drawn_but_not_saved_have_no_tick(
    tmp_path: Path, drawn: int
) -> None:
    async with open_ready(
        files_to_add(tmp_path), WITH_SHEETS, run=partial(saved_without_sheets, drawn=drawn)
    ) as desk:
        await desk.press("tab", "tab", "right", "down", "right")
        await desk.wait_to_see("5 PDFs, 10 pages")
        await desk.run("Update 03 is saved, but its new shards", "3 new shards")
        await desk.wait_to_see("✓ Update", "✓ Guide", "× Shard 1", "× Shard 2", "× Shard 3")


@on_the_desk
async def test_sheets_that_were_not_made_are_made_alone(tmp_path: Path) -> None:
    records = files_to_add(tmp_path)
    async with open_ready(
        records,
        WITH_SHEETS,
        with_the_new_update(),
        run=saved_without_sheets,
    ) as desk:
        await desk.press("tab", "tab", "right", "down", "right")
        await desk.wait_to_see("All 3 new shards open it.", "5 PDFs, 10 pages")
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


async def all_pdfs(desk: AddDesk) -> None:
    """Open the test of the result, on all the new PDFs."""

    await desk.press("t")
    await desk.wait_to_see("What do you want to test?")
    await desk.press("down")


def parts(desk: AddDesk) -> tuple[str, ...]:
    """What the test does with each of the sheets that the picture shows."""

    return desk.host.screen.query_one(KeyTestPicture).facts.parts


@on_the_desk
async def test_the_test_of_an_update_with_new_sheets_shows_how_many_it_takes(
    tmp_path: Path,
) -> None:
    async with open_ready(files_to_add(tmp_path), WITH_SHEETS, animated=False) as desk:
        await desk.press("tab", "tab", "right", "down", "right")
        await desk.wait_to_see("5 PDFs, 10 pages")
        await desk.run("Update 03 is ready")
        await all_pdfs(desk)
        await desk.wait_to_see("Shard 1", "Shard 2", "Shard 3")
        assert parts(desk) == ("awaited", "awaited", "awaited")


@pytest.mark.parametrize("without", ["not wanted", "drawn but not saved"])
@on_the_desk
async def test_the_test_of_an_update_without_sheets_shows_those_that_open_the_original(
    tmp_path: Path, without: str
) -> None:
    opened = backup_with_updates(sheets=_OPENED_WITH)
    run = (
        partial(saved_without_sheets, drawn=3) if without != "not wanted" else update_saved_at_once
    )
    async with open_ready(files_to_add(tmp_path), opened, run=run, animated=False) as desk:
        if without != "not wanted":
            await desk.press("tab", "tab", "right", "down", "right")
            await desk.wait_to_see("5 PDFs, 10 pages")
        await desk.run("Update 03 is")
        await all_pdfs(desk)
        await desk.wait_to_see("Shard 1", "Shard 3")
        assert not desk.sees("Shard 2")
        assert parts(desk) == ("awaited", "awaited")


@on_the_desk
async def test_the_test_of_an_update_shows_the_passphrase_when_that_opened_it(
    tmp_path: Path,
) -> None:
    async with open_ready(files_to_add(tmp_path), animated=False) as desk:
        await desk.run("Update 03 is ready")
        await all_pdfs(desk)
        await desk.wait_to_see("Passphrase")
        assert parts(desk) == ()


@pytest.mark.parametrize("with_sheets", [True, False], ids=["sheets", "a passphrase"])
@on_the_desk
async def test_every_sheet_that_can_be_in_a_scan_is_drawn_whatever_the_update_made(
    tmp_path: Path, with_sheets: bool
) -> None:
    # A backup that a passphrase opened has no sheets. Its scan can have one all the same.
    opened = (backup_with_updates(sheets=_OPENED_WITH),) if with_sheets else ()
    async with open_ready(files_to_add(tmp_path), *opened, animated=False) as desk:
        await desk.last_look()
        screen = desk.host.screen
        assert isinstance(screen, RunScreen) and screen.job.draw is not None
        for kind, name in (("sheet", "SHARD 5"), ("signing_sheet", "KEY SHARD 5")):
            # More sheets than this update knows of.
            drawn = screen.job.draw(DocumentPages(kind=kind, pages=1, number=5, total=6))
            assert (drawn.kind, drawn.name) == (kind, name), kind
            assert drawn.page.codes, kind
            # The only one, and one of which nobody knows how many there are.
            for number, total in ((1, 1), (1, None)):
                alone = DocumentPages(kind=kind, pages=1, number=number, total=total)
                assert screen.job.draw(alone).page.codes, kind
