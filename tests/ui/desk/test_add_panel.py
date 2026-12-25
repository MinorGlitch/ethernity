"""Add files on the desk: the files, the question, the sheets, the folder and the options."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from threading import Event

from ethernity.formats.extension_mode import UpdateMode
from ethernity.tasks.add_files import (
    AddFilesTaskState,
    UpdateCount,
    UpdateFolderCheck,
    check_update_folder,
    update_problem,
)
from ethernity.tasks.backup_files import PagesToAdd
from ethernity.tasks.backup_snapshot import BackupSource, OpenBackupSnapshot
from tests.support.desk import wait_for_the_test
from tests.support.desk_add import (
    FOLDER,
    AddDesk,
    backup_with_updates,
    files_to_add,
    open_add,
    quick_count,
)
from tests.support.desk_backup import on_the_desk
from tests.support.desk_open import HeldLook, held_sources, locked_snapshot


@on_the_desk
async def test_files_and_folders_are_listed_with_what_they_are(tmp_path: Path) -> None:
    records = files_to_add(tmp_path)
    (records / "[red] tax [2026].txt").write_bytes(b"t")
    async with open_add(records) as desk:
        await desk.wait_to_see("Choose what the backup gets now.", "Choose files  r")
        await desk.press("r")
        await desk.pick("Add to the backup", "insurance.pdf", "photos")
        await desk.wait_to_see("insurance.pdf", "from records/", "1.0 KB")
        await desk.wait_to_see("photos/", "2 files", "5.0 KB", "6.0 KB")
        await desk.add("keys.txt")
        await desk.wait_to_see("keys.txt", "6.5 KB")
        await desk.add("[red] tax [2026].txt")
        await desk.wait_to_see("+ [red] tax [2026].txt")


@on_the_desk
async def test_there_are_no_page_counts_before_the_question_is_answered(tmp_path: Path) -> None:
    async with open_add(files_to_add(tmp_path)) as desk:
        await desk.wait_to_see("Choose files  r")
        await desk.add("keys.txt")
        await desk.wait_to_see("1 question left", "Update 03", FOLDER[:20])
        assert not desk.sees("Review pages  r")
        await desk.press("r")
        await desk.desk.settle()
        assert desk.task == "add_files"
        await desk.press("n")
        await desk.wait_to_see("2 PDFs, 7 pages", "Review pages  r")


@on_the_desk
async def test_more_files_are_added_wherever_the_focus_is(tmp_path: Path) -> None:
    async with open_add(files_to_add(tmp_path)) as desk:
        await desk.wait_to_see("Choose files  r")
        await desk.add("keys.txt")
        await desk.say_newest()
        await desk.press("shift+tab", "shift+tab")
        await desk.wait_until_gone("a add")
        await desk.press("a")
        await desk.pick("Add to the backup", "insurance.pdf")
        await desk.wait_to_see("insurance.pdf", "1.5 KB")


@on_the_desk
async def test_a_file_that_is_gone_is_marked_and_left_out(tmp_path: Path) -> None:
    records = files_to_add(tmp_path)
    async with open_add(records) as desk:
        await desk.wait_to_see("Choose files  r")
        await desk.add("insurance.pdf")
        (records / "insurance.pdf").unlink()
        await desk.add("keys.txt")
        await desk.say_newest()
        await desk.wait_to_see("1 file is gone", "Leave it out  x")
        await desk.press("x")
        await desk.wait_to_see("Review pages  r")
        assert not desk.sees("insurance.pdf")
        assert desk.state.new_files == (records / "keys.txt",)


@on_the_desk
async def test_the_lit_file_is_taken_off_the_list(tmp_path: Path) -> None:
    async with open_add(files_to_add(tmp_path)) as desk:
        await desk.wait_to_see("Choose files  r")
        await desk.add("insurance.pdf", "keys.txt")
        await desk.wait_to_see("keys.txt", "x remove")
        await desk.press("down", "x")
        await desk.wait_until_gone("keys.txt")
        assert desk.sees("insurance.pdf")
        await desk.press("x")
        await desk.wait_to_see("Choose what the backup gets now.", "Choose files  r", "a add")


@on_the_desk
async def test_files_without_anything_new_say_so(tmp_path: Path) -> None:
    def nothing_new(
        _state: AddFilesTaskState, _snapshot: OpenBackupSnapshot, measured: UpdateCount
    ) -> UpdateCount:
        return replace(measured, problem=update_problem("ADD_FILES_NO_CHANGES"))

    async with open_add(files_to_add(tmp_path), count=nothing_new) as desk:
        await desk.wait_to_see("Choose files  r")
        await desk.add("keys.txt")
        await desk.say_newest()
        await desk.wait_to_see("Nothing new in these files")
        assert not desk.sees("Review pages  r")


@on_the_desk
async def test_the_run_waits_for_the_pages(tmp_path: Path) -> None:
    end = Event()

    def wait(*asked) -> UpdateCount:
        wait_for_the_test(end, "the count")
        return quick_count(*asked)

    try:
        async with open_add(files_to_add(tmp_path), count=wait) as desk:
            await desk.wait_to_see("Choose files  r")
            await desk.add("keys.txt")
            await desk.say_newest()
            await desk.wait_to_see("Counting pages", "2 PDFs")
            await desk.press("r")
            await desk.desk.settle()
            assert desk.task == "add_files"
            end.set()
            await desk.wait_to_see("2 PDFs, 7 pages", "Review pages  r")
    finally:
        end.set()


@on_the_desk
async def test_new_sheets_are_printed_with_the_update(tmp_path: Path) -> None:
    async with open_add(files_to_add(tmp_path)) as desk:
        await desk.wait_to_see("Your old sheets open it too.", "Choose files  r")
        await desk.add("keys.txt")
        await desk.say_newest()
        await desk.wait_to_see("Review pages  r")
        await desk.press("tab", "tab", "right")
        await desk.wait_to_see("5 PDFs, 10 pages", "Needed")
        assert desk.state.new_sheets is not None
        assert desk.state.new_sheets.total == 3


@on_the_desk
async def test_the_pages_of_an_update_that_is_there_are_loaded(tmp_path: Path) -> None:
    pages = tmp_path / FOLDER

    def with_pages(folder: Path) -> UpdateFolderCheck:
        return check_update_folder(folder, look=lambda paths: tuple(paths))

    pages.mkdir()
    async with open_add(
        tmp_path, backup_with_updates(), backup_with_updates(3), check_folder=with_pages
    ) as desk:
        files_to_add(tmp_path)
        await desk.wait_to_see("Choose files  r")
        await desk.add("records")
        await desk.wait_to_see("Update 03 is already here", "won't be replaced", "Load it first  r")
        await desk.press("r")
        await desk.wait_to_see("records/", "Update 04")
        source = desk.host.opened_backup.source
        assert source is not None
        assert pages in source.paths
        assert desk.state.new_files == (tmp_path / "records",)


@on_the_desk
async def test_a_folder_that_is_no_update_makes_way_for_another(tmp_path: Path) -> None:
    (tmp_path / FOLDER).mkdir()
    (tmp_path / "elsewhere").mkdir()
    files_to_add(tmp_path)
    async with open_add(tmp_path) as desk:
        await desk.wait_to_see("Choose files  r")
        await desk.add("records")
        await desk.say_newest()
        await desk.wait_to_see("Update 03 is already here", "  w")
        assert not desk.sees("Load it first")
        await desk.press("w")
        await desk.wait_to_see("Save the update in")
        await desk.press("right")
        await desk.wait_to_see("elsewhere")
        await desk.press("down", "down")
        await desk.wait_to_light("elsewhere")
        await desk.press("enter")
        await desk.back()
        await desk.wait_to_see("Review pages  r", "elsewhere")
        assert desk.state.output_dir == tmp_path / "elsewhere" / FOLDER


@on_the_desk
async def test_a_backup_that_came_as_text_can_not_load_the_folder(tmp_path: Path) -> None:
    (tmp_path / FOLDER).mkdir()
    files_to_add(tmp_path)

    def with_pages(folder: Path) -> UpdateFolderCheck:
        return check_update_folder(folder, look=lambda paths: tuple(paths))

    typed = BackupSource("text", text="made up")
    async with open_add(tmp_path, source=typed, check_folder=with_pages) as desk:
        await desk.wait_to_see("Choose files  r")
        await desk.add("records")
        await desk.wait_to_see("Update 03 is already here", "  w")
        assert not desk.sees("Load it first")


@on_the_desk
async def test_the_base_folder_is_chosen_in_the_options(tmp_path: Path) -> None:
    records = files_to_add(tmp_path)
    async with open_add(tmp_path) as desk:
        await desk.wait_to_see("Choose files  r")
        await desk.add("records")
        await desk.say_newest()
        await desk.wait_to_see("Review pages  r")
        await desk.options()
        await desk.wait_to_see("Read from", "Signatures from", "Keep paths from")
        await desk.wait_to_see("Must match the original", "Update holds", "QR code density")
        await desk.press("down", "down", "enter")
        await desk.wait_to_see("Keep paths from", "records")
        await desk.wait_to_light("records")
        await desk.press("space", "enter")
        await desk.wait_to_see("esc close", "records/")
        assert desk.state.base_dir == records
        await desk.press("escape")
        await desk.back()
        await desk.wait_to_see("Keep paths from")


@on_the_desk
async def test_the_backup_and_its_signatures_can_be_read_from_other_files(tmp_path: Path) -> None:
    records = files_to_add(tmp_path)
    (tmp_path / "signatures.txt").write_text("made-up words", encoding="utf-8")
    (tmp_path / "guide.txt").write_text("made-up words", encoding="utf-8")
    async with open_add(tmp_path, added=[records / "keys.txt"]) as desk:
        await desk.wait_to_see("keys.txt")
        opened = desk.host.opened_backup
        await desk.options()
        await desk.press("down", "enter")
        await desk.choose("Read the signatures from", "signatures.txt")
        await desk.desk.until(
            lambda: (
                opened.source is not None
                and opened.source.signature_text == tmp_path / "signatures.txt"
            ),
            "the signatures from a file of their own",
        )
        await desk.press("up", "enter")
        await desk.choose("Read the backup from", "guide.txt", several=True)
        await desk.desk.until(
            lambda: opened.source is not None and opened.source.paths == (tmp_path / "guide.txt",),
            "the other copy of the backup",
        )
        assert desk.state.new_files == (records / "keys.txt",)


async def _begin_to_load_pages(desk: AddDesk, look: HeldLook[PagesToAdd]) -> None:
    """Load more pages, and open the options while they are still being looked at."""

    await desk.wait_to_see("Did you ever print")
    await desk.press("y")
    await desk.pick("Load the newer update", "update-03")
    await desk.wait_to_see("Still reading it")
    await look.begin()
    await desk.options()


def _two_backups(folder: Path) -> BackupSource:
    for name in ("first", "update-03"):
        (folder / name).mkdir()
    (folder / "second.pdf").write_bytes(b"%PDF")
    return BackupSource("folder", (folder / "first",))


@on_the_desk
async def test_pages_that_were_looked_at_for_one_backup_do_not_join_the_next_one(
    tmp_path: Path,
) -> None:
    look = HeldLook(lambda paths: PagesToAdd(tuple(paths)))
    async with open_add(tmp_path, source=_two_backups(tmp_path), check=look) as desk:
        try:
            await _begin_to_load_pages(desk, look)
            await desk.press("enter")
            await desk.choose("Read the backup from", "second.pdf", several=True)
            await desk.wait_to_see("More options", "second.pdf")
            await desk.press("escape")
            await desk.back()
        finally:
            look.end.set()
        await desk.nothing_at_work()
        source = desk.host.opened_backup.source
        assert source is not None and source.paths == (tmp_path / "second.pdf",)
        await desk.wait_to_see("second.pdf", "signed, unlocked", "Did you ever print")


@on_the_desk
async def test_pages_that_were_looked_at_for_one_backup_do_not_join_typed_text(
    tmp_path: Path,
) -> None:
    look = HeldLook(lambda paths: PagesToAdd(tuple(paths)))
    async with open_add(tmp_path, source=_two_backups(tmp_path), check=look) as desk:
        try:
            await _begin_to_load_pages(desk, look)
            await desk.read_from_text("words")
            await desk.press("escape")
            await desk.back()
        finally:
            look.end.set()
        await desk.nothing_at_work()
        await desk.wait_to_see("signed, unlocked", "Did you ever print")
        assert desk.host.opened_backup.source == BackupSource("text", text="words")


@on_the_desk
async def test_files_that_were_looked_at_do_not_take_the_place_of_a_later_backup(
    tmp_path: Path,
) -> None:
    with held_sources() as look:
        async with open_add(tmp_path, source=_two_backups(tmp_path)) as desk:
            await desk.wait_to_see("Did you ever print")
            await desk.options()
            await desk.press("enter")
            await desk.choose("Read the backup from", "second.pdf", several=True)
            await look.begin()
            await desk.wait_to_see("More options", "Read from")
            await desk.read_from_text("words")
            look.end.set()
            await desk.nothing_at_work()
            assert desk.host.opened_backup.source == BackupSource("text", text="words")


@on_the_desk
async def test_a_backup_from_the_options_does_not_wait_for_pages_of_the_one_before(
    tmp_path: Path,
) -> None:
    look = HeldLook(lambda paths: PagesToAdd(tuple(paths)))
    async with open_add(tmp_path, source=_two_backups(tmp_path), check=look) as desk:
        try:
            await _begin_to_load_pages(desk, look)
            await desk.read_from_text("words")
            await desk.press("escape")
            await desk.back()
            await desk.wait_to_see("signed, unlocked", "Did you ever print")
            assert not desk.sees("Still reading it")
        finally:
            look.end.set()


@on_the_desk
async def test_the_first_update_chooses_what_updates_hold(tmp_path: Path) -> None:
    async with open_add(files_to_add(tmp_path), backup_with_updates(0)) as desk:
        await desk.wait_to_see("Choose files  r")
        await desk.options()
        await desk.press("down", "down", "down", "right")
        await desk.desk.until(
            lambda: desk.state.update_mode == UpdateMode.INCREMENTAL, "the other kind of update"
        )


@on_the_desk
async def test_a_later_update_can_not_choose_it(tmp_path: Path) -> None:
    async with open_add(
        files_to_add(tmp_path), backup_with_updates(update_mode=UpdateMode.CUMULATIVE)
    ) as desk:
        await desk.wait_to_see("Choose files  r")
        await desk.options()
        await desk.wait_to_see("Set by the first update")


@on_the_desk
async def test_the_design_and_the_paper_can_be_changed(tmp_path: Path) -> None:
    async with open_add(files_to_add(tmp_path)) as desk:
        await desk.wait_to_see("Sentinel", "A4", "Choose files  r")
        await desk.click("Recovery guide")
        await desk.wait_to_see("‹", "›", "s paper size")
        await desk.press("right")
        await desk.wait_until_gone("Sentinel")
        await desk.press("s")
        await desk.wait_until_gone("A4")


@on_the_desk
async def test_pages_that_can_not_be_read_in_the_last_look_are_told(tmp_path: Path) -> None:
    records = files_to_add(tmp_path)
    async with open_add(records, added=[records / "keys.txt"]) as desk:
        await desk.say_newest()
        await desk.wait_to_see("Review pages  r")
        await desk.refuse_unreadable_pages(desk.pages, "Create update 03?")


@on_the_desk
async def test_a_locked_backup_asks_for_the_key_first(tmp_path: Path) -> None:
    async with open_add(files_to_add(tmp_path), locked_snapshot()) as desk:
        await desk.wait_to_see("Unlock")
        assert not desk.sees("Review pages  r")


@on_the_desk
async def test_two_changed_options_are_counted_in_the_bar(tmp_path: Path) -> None:
    async with open_add(tmp_path) as desk:
        await desk.wait_to_see("Choose files  r")
        await desk.options()
        await desk.press("down", "down", "down", "right", "down", "left", "escape")
        await desk.back()
        await desk.wait_to_see("2 options changed")
