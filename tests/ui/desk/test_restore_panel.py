"""Restore on the desk: what the panel shows, where the files go, and the way to the last look."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from ethernity.app.desk.opening.backup_snapshot import BackupSource, OpenProblem, Way
from tests.support.commands import needs_folder_rights
from tests.support.desk import on_the_desk
from tests.support.new_place_tasks import held_place, open_restore
from tests.support.opened_backup import (
    HeldChecks,
    held_signatures,
    locked_snapshot,
    open_snapshot,
    with_files,
)
from tests.support.samples import MANY_FILES, SMALLEST_WINDOW


@on_the_desk
async def test_the_panel_lists_the_files_and_the_bar_says_where_they_go(tmp_path: Path) -> None:
    async with open_restore(tmp_path) as desk:
        await desk.wait_to_see("Files inside", "3 files, 17.6 KB", "legal/", "will-2026.pdf")
        await desk.wait_to_see("restored-files/", "new folder here", "Restore files  r")
        # Few files need no search.
        assert not desk.sees("/ find")
        assert desk.state.output_path == tmp_path / "restored-files"


@on_the_desk
async def test_another_version_shows_its_own_files(tmp_path: Path) -> None:
    async with open_restore(tmp_path) as desk:
        await desk.wait_to_see("recovery-codes.txt", "Restore files  r")
        await desk.press("up")
        await desk.wait_until_gone("recovery-codes.txt")
        await desk.wait_to_see("2 files, 16.2 KB", "accounts.kdbx")


@on_the_desk
async def test_a_locked_backup_says_so_and_can_not_be_restored(tmp_path: Path) -> None:
    async with open_restore(tmp_path, locked_snapshot()) as desk:
        await desk.wait_to_see("Unlock it first", "restored-files/", "Restore files")
        assert not desk.sees("Restore files  r")
        await desk.press("r")
        await desk.desk.settle()
        assert desk.task == "restore"


@pytest.mark.parametrize(
    "problem",
    [
        OpenProblem(
            "SOURCE_PAGES_MISSING",
            "Some pages are missing",
            "8 of 9 codes found.",
            (Way("add_files", "Add a better scan"),),
        ),
        OpenProblem(
            "UNSIGNED",
            "These pages are not signed",
            "Nobody can tell if they were changed.",
            (Way("allow_unsigned", "Allow unsigned pages"),),
        ),
    ],
    ids=["not readable yet", "unsigned"],
)
@on_the_desk
async def test_what_is_wrong_and_what_helps_are_told_and_nothing_can_be_restored(
    tmp_path: Path, problem: OpenProblem
) -> None:
    async with open_restore(tmp_path, locked_snapshot(phase="failed", problem=problem)) as desk:
        await desk.wait_to_see(problem.words, problem.detail, problem.ways[0].words)
        assert not desk.sees("Restore files")
        await desk.press("r")
        await desk.desk.settle()
        assert desk.task == "restore"


@on_the_desk
async def test_a_short_list_that_does_not_fit_can_be_reached_and_moved(tmp_path: Path) -> None:
    files = {f"folder-{number:02}/file-{number:02}.txt": 1000 for number in range(20)}
    async with open_restore(tmp_path, with_files(files), size=SMALLEST_WINDOW) as desk:
        await desk.wait_to_see("folder-00/", "Restore files  r")
        assert not desk.sees("file-19.txt")
        await desk.click("update 02")
        await desk.press("tab", "end")
        await desk.wait_to_see("file-19.txt")


@on_the_desk
async def test_unsigned_pages_are_said_to_be_so(tmp_path: Path) -> None:
    unsigned = open_snapshot(signatures="missing", unsigned=True)
    async with open_restore(tmp_path, unsigned) as desk:
        await desk.wait_to_see("Nobody can tell if these pages were changed", "Restore files  r")


@on_the_desk
async def test_a_wrong_signature_is_told_before_the_last_look(tmp_path: Path) -> None:
    wrong = open_snapshot(signatures="wrong", unsigned=True)
    async with open_restore(tmp_path, wrong) as desk:
        await desk.wait_to_see("The signature does not belong to these pages", "Restore files  r")
        assert not desk.sees("Nobody can tell")


@needs_folder_rights
@on_the_desk
async def test_a_folder_that_can_not_be_used_is_told_and_another_one_can_be_chosen(
    tmp_path: Path,
) -> None:
    closed = tmp_path / "closed"
    closed.mkdir()
    (tmp_path / "elsewhere").mkdir()
    closed.chmod(0o500)
    source = BackupSource("folder", (closed / "backup",))
    try:
        async with open_restore(tmp_path, source=source) as desk:
            await desk.wait_to_see("Can't save here", "Change folder", "can't be made here")
            assert not desk.sees("Restore files")
            await desk.click("Change folder")
            await desk.wait_to_see("Restore the files in", "enter choose")
            await desk.wait_to_light("closed")
            await desk.press("down", "enter")
            await desk.wait_to_see("Restore files  r")
            # It is empty, so it takes the files itself.
            assert desk.state.output_path == tmp_path / "elsewhere"
    finally:
        closed.chmod(0o700)


@on_the_desk
async def test_a_usual_folder_that_was_filled_meanwhile_gives_way_to_a_new_one(
    tmp_path: Path,
) -> None:
    async with open_restore(tmp_path) as desk:
        await desk.wait_to_see("restored-files/", "Restore files  r")
        await desk.go_home()
        (tmp_path / "restored-files").mkdir()
        (tmp_path / "restored-files" / "mine.txt").write_text("mine", encoding="utf-8")
        await desk.press("r")
        await desk.wait_to_see("restored-files-2/", "new folder here", "Restore files  r")


@needs_folder_rights
@on_the_desk
async def test_a_new_usual_folder_that_can_not_be_made_is_told_at_once(tmp_path: Path) -> None:
    backups = tmp_path / "backups"
    backups.mkdir()
    source = BackupSource("folder", (backups / "backup-8d44f129",))
    try:
        async with open_restore(tmp_path, source=source) as desk:
            await desk.wait_to_see("restored-files/", "Restore files  r")
            await desk.go_home()
            # The old one can still be used, but it is no longer a new one.
            (backups / "restored-files").mkdir()
            backups.chmod(0o500)
            await desk.press("r")
            await desk.wait_to_see("restored-files-2/", "Can't save here", "Change folder  w")
    finally:
        backups.chmod(0o700)


@on_the_desk
async def test_a_folder_that_is_chosen_after_r_is_the_one_that_counts(tmp_path: Path) -> None:
    look, records = HeldChecks(), tmp_path / "records"
    records.mkdir()
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "elsewhere" / "mine.txt").write_text("mine", encoding="utf-8")
    with held_place() as place:
        async with open_restore(records, check_folder=look) as desk:
            await desk.wait_to_see("Restore files  r")
            await desk.nothing_at_work()
            look.hold()
            try:
                await desk.press("r")
                await look.begin()
                await desk.press("w")
                await desk.wait_to_see("Restore the files in", "elsewhere", "enter choose")
                await desk.wait_to_light("records")
                await desk.press("up", "enter")
                await desk.back()
            finally:
                look.end.set()
            await desk.only_one_at_work()
            place.set()
            # The r still counts, for the folder that was chosen after it.
            await desk.wait_to_see("Restore these files?", "enter go")
            await desk.press("enter")
            await desk.end("Your files are back")
            (made,) = desk.run.restored
            assert made.output_path == tmp_path / "elsewhere" / "restored-files"


@on_the_desk
async def test_nothing_is_restored_while_chosen_signatures_are_still_read(tmp_path: Path) -> None:
    look = HeldChecks()
    (tmp_path / "signatures.txt").write_text("=== AUTH FRAME ===\n", encoding="utf-8")
    with held_signatures() as signatures:
        async with open_restore(tmp_path, check_folder=look) as desk:
            await desk.wait_to_see("Restore files  r")
            await desk.nothing_at_work()
            look.hold()
            try:
                await desk.press("r")
                await look.begin()
                await desk.press("m")
                await desk.wait_to_see("More options", "Signatures from", "esc close")
                await desk.press("down", "enter")
                await desk.wait_to_see("Read the signatures from")
                await desk.wait_to_light("signatures.txt")
                await desk.press("enter")
                await signatures.begin()
            finally:
                look.end.set()
            await desk.wait_to_see("More options")
            await desk.press("escape")
            await desk.back()
            await desk.only_one_at_work()
            await desk.desk.settle()
            assert desk.task == "restore"
            signatures.end.set()
            # The backup is read again with them, and what comes of that is for the user to see.
            await desk.wait_to_see("signatures.txt", "Restore files  r")
            await desk.look()


@on_the_desk
async def test_a_chosen_folder_is_kept_when_the_user_goes_home_right_after(tmp_path: Path) -> None:
    records, elsewhere = tmp_path / "records", tmp_path / "elsewhere"
    records.mkdir()
    elsewhere.mkdir()
    (elsewhere / "mine.txt").write_text("mine", encoding="utf-8")
    with held_place() as place:
        async with open_restore(records) as desk:
            await desk.wait_to_see("Restore files  r")
            await desk.nothing_at_work()
            await desk.press("w")
            await desk.wait_to_see("Restore the files in", "elsewhere", "enter choose")
            await desk.wait_to_light("records")
            await desk.press("up", "enter")
            await desk.back()
            await desk.press("escape")
            await desk.desk.settle()
            place.set()
            await desk.wait_to_see("backups that live on paper")
            assert desk.state.output_path == elsewhere / "restored-files"


@on_the_desk
async def test_nobody_else_reads_the_backup_while_a_last_look_ends(tmp_path: Path) -> None:
    (tmp_path / "signatures.txt").write_text("=== AUTH FRAME ===\n", encoding="utf-8")
    with held_signatures() as signatures:
        async with open_restore(tmp_path) as desk:
            await desk.wait_to_see("Restore files  r")
            await desk.nothing_at_work()
            pages = desk.pages
            pages.hold()
            try:
                await desk.press("r")
                await pages.begin()
                await desk.press("m")
                await desk.wait_to_see("More options", "Signatures from", "esc close")
                await desk.press("down", "enter")
                await desk.wait_to_see("Read the signatures from")
                await desk.wait_to_light("signatures.txt")
                await desk.press("enter")
                await signatures.begin()
                await desk.desk.settle()
                # The change gave up the last look, but its thread still reads the pages.
                assert desk.host.opened_backup.turn.locked()
            finally:
                pages.end.set()
            signatures.end.set()
            await desk.wait_to_see("More options")
            await desk.press("escape")
            await desk.back()
            await desk.wait_to_see("signatures.txt", "Restore files  r")
            await desk.nothing_at_work()
            assert not desk.host.opened_backup.turn.locked()
            await desk.look()


@on_the_desk
async def test_r_behind_a_dialog_opens_the_last_look_after_it(tmp_path: Path) -> None:
    look = HeldChecks()
    async with open_restore(tmp_path, check_folder=look) as desk:
        await desk.wait_to_see("Restore files  r")
        await desk.nothing_at_work()
        await desk.look_behind_the_help(look)
        await desk.wait_to_see("Restore these files?", "enter go")


@on_the_desk
async def test_r_is_forgotten_when_the_user_goes_to_another_tab(tmp_path: Path) -> None:
    look = HeldChecks()
    async with open_restore(tmp_path, check_folder=look) as desk:
        await desk.wait_to_see("Restore files  r")
        await desk.nothing_at_work()
        look.hold()
        try:
            await desk.press("r")
            await look.begin()
            await desk.go_to("2", "add_files")
        finally:
            look.end.set()
        await desk.nothing_at_work()
        assert desk.task == "add_files"
        await desk.go_to("1", "restore")
        await desk.nothing_at_work()
        await desk.desk.settle()
        assert desk.task == "restore"
        # And it can be asked for again.
        await desk.look()


@on_the_desk
async def test_two_presses_open_one_last_look(tmp_path: Path) -> None:
    async with open_restore(tmp_path) as desk:
        await desk.wait_to_see("Restore files  r")
        await desk.desk.press_at_once("r", "r")
        await desk.wait_to_see("Restore these files?", "Restore 3 files", "enter go")
        await desk.press("escape")
        await desk.back()
        # And it can be asked for again.
        await desk.look()


@on_the_desk
async def test_a_folder_that_was_filled_meanwhile_is_noticed_before_the_last_look(
    tmp_path: Path,
) -> None:
    async with open_restore(tmp_path) as desk:
        await desk.wait_to_see("Restore files  r")
        (tmp_path / "restored-files").mkdir()
        (tmp_path / "restored-files" / "mine.txt").write_text("mine", encoding="utf-8")
        await desk.press("r")
        await desk.wait_to_see("Can't save here", "there are files in it already")
        assert desk.task == "restore"


@on_the_desk
async def test_pages_that_can_not_be_read_in_the_last_look_are_told(tmp_path: Path) -> None:
    async with open_restore(tmp_path) as desk:
        await desk.wait_to_see("Restore files  r")
        await desk.refuse_unreadable_pages(desk.pages, "Restore these files?")


@on_the_desk
async def test_the_last_look_says_that_pages_of_another_backup_are_left_out(
    tmp_path: Path,
) -> None:
    foreign = replace(open_snapshot(), foreign_documents=1)
    async with open_restore(tmp_path, foreign) as desk:
        await desk.look()
        assert desk.sees("Pages of another backup are left out")


@on_the_desk
async def test_of_many_files_only_the_folders_are_listed_at_first(tmp_path: Path) -> None:
    async with open_restore(tmp_path, with_files(MANY_FILES)) as desk:
        await desk.wait_to_see("299 files", "39 files", "/ find")
        assert not desk.sees("statement-01.pdf")
        await desk.press("right")
        await desk.wait_to_see("statement-01.pdf")
        await desk.press("left")
        await desk.wait_until_gone("statement-01.pdf")


@on_the_desk
async def test_a_file_is_found_by_its_name_and_shown_in_its_folder(tmp_path: Path) -> None:
    async with open_restore(tmp_path, with_files(MANY_FILES)) as desk:
        await desk.wait_to_see("/ find", "Restore files  r")
        await desk.press("slash")
        await desk.wait_to_see("299 found")
        # The letter of the button is only a letter here.
        await desk.type("repair")
        await desk.wait_to_see("0 found")
        await desk.press(*["backspace"] * 6)
        await desk.type("INVOICE-07")
        await desk.wait_to_see("1 found", "invoice-07.pdf", "house/repairs/")
        await desk.press("enter")
        await desk.wait_to_see("enter show its folder", "esc close find")
        await desk.press("enter")
        await desk.wait_to_see("repairs/", "invoice-08.pdf")
        assert desk.lit == "invoice-07.pdf"
        await desk.press("slash")
        await desk.wait_to_see("299 found")
        await desk.press("escape")
        await desk.wait_until_gone("299 found")
        assert desk.task == "restore"
