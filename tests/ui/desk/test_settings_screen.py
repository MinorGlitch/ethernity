"""Settings: each saved default can be changed in place, and the file has it at once."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import Event

import pytest

from ethernity.app.desk import app as desk_app, settings as settings_screen
from ethernity.app.desk.pictures.page import PageView
from ethernity.app.desk.preferences import (
    SavedSettings,
    SettingsFile,
    SettingsTaskState,
    read_settings_file,
    save_settings,
)
from ethernity.app.desk.printing.page_sketch import PrintedDocument, page_sketch
from ethernity.jobs.shared.issues import TaskIssue
from tests.support.desk import on_the_desk
from tests.support.samples import SMALLEST_WINDOW
from tests.support.screens import BUILT_IN, OpenSettings, open_settings
from tests.support.waiting import wait_for_the_test

BROKEN = BUILT_IN.replace('style = "sentinel"', 'style = "forge"').replace(
    "chunk_size = 512", 'chunk_size = "x"', 1
)


@on_the_desk
async def test_a_change_is_saved_and_untouched_tasks_follow(tmp_path: Path) -> None:
    async with open_settings(tmp_path) as settings:
        await settings.light("Paper size")
        await settings.press("right")

        await settings.wait_until_saved("page_size", "LETTER")
        assert settings.desk.tasks.backup.paper_size == "LETTER"
        await settings.wait_to_see("Letter", "saved")


@on_the_desk
async def test_a_task_with_a_paper_of_its_own_keeps_it(tmp_path: Path) -> None:
    async with open_settings(tmp_path) as settings:
        settings.desk.tasks.backup.paper_size = "A5"
        await settings.light("Paper size")
        await settings.press("right")

        await settings.wait_until_saved("page_size", "LETTER")
        assert settings.desk.tasks.backup.paper_size == "A5"


@on_the_desk
async def test_quick_presses_all_count_and_the_last_one_is_saved(tmp_path: Path) -> None:
    async with open_settings(tmp_path) as settings:
        await settings.light("QR code density")
        await settings.desk.press_at_once("right", "right", "right", "left", "down", "right")

        await settings.wait_until_saved("qr_chunk_size", 768)
        await settings.wait_until_saved("qr_error", "Q")


@on_the_desk
async def test_leaving_at_once_loses_nothing(tmp_path: Path) -> None:
    async with open_settings(tmp_path) as settings:
        await settings.light("Animations")
        await settings.desk.press_at_once("left", "escape")

        await settings.wait_until_saved("ui_no_animations", True)
        assert settings.desk.open_task is None
        await settings.desk.quit()


@on_the_desk
async def test_a_number_can_be_typed_and_a_wrong_one_stays_with_its_reason(tmp_path: Path) -> None:
    async with open_settings(tmp_path) as settings:
        await settings.light("QR code density")
        await settings.press("enter")
        await settings.wait_to_see("Type a whole number, 1 or more.", "512")
        await settings.press("ctrl+u")
        await settings.desk.type("many")
        await settings.press("enter")
        await settings.wait_to_see("many", "This is not such a number")
        assert settings.saved("qr_chunk_size") == 512

        await settings.press("ctrl+u")
        await settings.desk.type("384")
        await settings.press("enter")

        await settings.wait_until_saved("qr_chunk_size", 384)
        await settings.wait_to_see("384 bytes")


@on_the_desk
async def test_quitting_names_a_number_that_was_typed_and_not_taken(tmp_path: Path) -> None:
    async with open_settings(tmp_path) as settings:
        await settings.light("QR code density")
        await settings.press("enter", "7", "ctrl+c")

        await settings.wait_to_see("Quit and lose this?", "a number")


@on_the_desk
async def test_a_folder_is_picked_and_taken_away_again(tmp_path: Path) -> None:
    async with open_settings(tmp_path) as settings:
        await settings.light("Save in")
        await settings.press("enter")
        await settings.wait_to_see("Save new backups in")
        await settings.press("slash")
        await settings.press("ctrl+u")
        await settings.desk.type(str(tmp_path))
        await settings.press("enter")
        await settings.wait_to_see("config.toml")
        await settings.press("full_stop")
        await settings.wait_until_saved("backup_output_dir", str(tmp_path))

        await settings.press("enter")
        await settings.wait_to_see("Save new backups in")
        await settings.press("x")

        await settings.wait_until_saved("backup_output_dir", None)
        await settings.wait_to_see("the current folder")


@on_the_desk
async def test_own_sheets_for_the_signing_key_bring_rows_of_their_own(tmp_path: Path) -> None:
    async with open_settings(tmp_path) as settings:
        await settings.light("Signing key")
        await settings.press("right")
        await settings.wait_until_saved("backup_signing_key_mode", "sharded")
        await settings.wait_to_see("Signing key shards", "Key shards needed")
        assert settings.lit == "Signing key"

        await settings.press("left")
        await settings.wait_until_gone("Key shards needed")


@on_the_desk
async def test_every_row_is_reached_with_the_keyboard_and_is_whole_in_view(tmp_path: Path) -> None:
    async with open_settings(tmp_path, size=SMALLEST_WINDOW) as settings:
        names = settings.names
        assert {"Largest chunk", "Colour"} < set(names)
        assert names[-1] == "Put everything back"
        for name in names:
            assert settings.lit == name
            assert settings.lit_is_whole_in_view
            assert settings.row(name)
            await settings.press("down")


@on_the_desk
async def test_putting_everything_back_asks_first(tmp_path: Path) -> None:
    changed = BUILT_IN.replace('style = "sentinel"', 'style = "forge"')
    async with open_settings(tmp_path, text=changed) as settings:
        await settings.light("Put everything back")
        await settings.wait_to_see("1 changed")
        await settings.press("enter")
        await settings.wait_to_see("Put every setting back?")
        await settings.press("enter")
        await settings.wait_until_gone("Put every setting back?")
        assert settings.saved("render_style") == "forge"

        await settings.press("enter", "right", "enter")

        await settings.wait_until_saved("render_style", "sentinel")
        await settings.wait_to_see("nothing changed")


@on_the_desk
async def test_a_wrong_value_in_the_file_is_named_with_the_way_out(tmp_path: Path) -> None:
    async with open_settings(tmp_path, text=BROKEN) as settings:
        await settings.wait_to_see("must be an integer", "put the wrong value back")
        await settings.light("Design")
        await settings.press("right")
        await settings.wait_to_see("Put the wrong value back first")
        assert settings.file.read_text(encoding="utf-8") == BROKEN

        await settings.press("b")

        await settings.wait_until_saved("qr_chunk_size", 512)
        # What was right in the file is still there, and the tasks have it now.
        assert settings.desk.tasks.backup.design == "forge"
        await settings.wait_until_gone("must be an integer")


@on_the_desk
async def test_saving_over_a_file_that_is_no_toml_says_where_the_old_one_is(tmp_path: Path) -> None:
    async with open_settings(tmp_path, text="this is [not toml") as settings:
        await settings.wait_to_see("keeps the old one")
        await settings.press("left")

        await settings.wait_to_see("kept as")


@on_the_desk
async def test_a_failed_save_says_so_and_can_be_tried_again(tmp_path: Path) -> None:
    async with open_settings(tmp_path) as settings:
        away = settings.file.rename(tmp_path / "away.toml")
        await settings.press("left")
        await settings.wait_to_see("not saved", "could not be saved", "s save again")
        # Leaving it is noticed when quitting.
        await settings.press("ctrl+c")
        await settings.wait_to_see("Quit and lose this?", "unsaved settings")
        await settings.press("escape")

        away.rename(settings.file)
        # Even with focus in Prints, S retries the save and does not change paper.
        await settings.press("tab", "s")

        await settings.desk.until(lambda: not settings.app_has.save_pending, "the save")
        assert settings.saved("render_style") != "sentinel"
        assert settings.saved("page_size") == "A4"
        await settings.wait_until_gone("could not be saved")


@on_the_desk
async def test_a_change_made_elsewhere_is_not_overwritten(tmp_path: Path) -> None:
    async with open_settings(tmp_path) as settings:
        await settings.press("escape")
        await settings.desk.until(lambda: settings.desk.open_task is None, "Home")
        settings.file.write_text(BUILT_IN.replace('size = "A4"', 'size = "A5"'), encoding="utf-8")
        await settings.press("comma")
        await settings.wait_to_see("A5")
        await settings.press("left")

        await settings.desk.until(
            lambda: settings.saved("render_style") != "sentinel", "the other design"
        )
        assert settings.saved("page_size") == "A5"


@on_the_desk
async def test_the_page_beside_them_is_of_the_chosen_design(tmp_path: Path) -> None:
    async with open_settings(tmp_path) as settings:
        await settings.wait_to_see("Sentinel A4", "Recovery guide", "Shards")
        await settings.press("tab", "left")

        await settings.wait_until_saved("render_style", "maritime")
        await settings.wait_to_see("Maritime A4")
        preview = settings.desk.app.screen.query_one(PageView)
        expected = page_sketch("maritime", "A4", PrintedDocument("backup"))
        await settings.desk.until(
            lambda: preview.document is not None and preview.document.page == expected,
            "the Maritime main document",
        )


@on_the_desk
async def test_settings_previews_the_selected_shard_with_its_full_title(tmp_path: Path) -> None:
    async with open_settings(tmp_path, size=SMALLEST_WINDOW) as settings:
        await settings.wait_to_see("Sentinel A4", "Shards")
        await settings.press("tab", "down", "down", "down")
        preview = settings.desk.app.screen.query_one(PageView)
        await settings.desk.until(
            lambda: preview.document is not None and preview.document.kind == "sheet",
            "the first shard",
        )
        document = preview.document
        assert document is not None and document.name == document.page.title
        assert document.pages is None
        assert not settings.desk.sees("sample PDF")


@contextmanager
def held_saves(*, refused: int = 0) -> Iterator[tuple[Event, list[SettingsTaskState]]]:
    """Hold every save until the event is set. ``refused`` is the save that then fails, from 1.

    The list has the settings of each save that began.
    """
    go_on = Event()
    begun: list[SettingsTaskState] = []

    def save(settings: SettingsTaskState) -> SavedSettings:
        begun.append(settings)
        number = len(begun)
        wait_for_the_test(go_on, "the save")
        if number == refused:
            problem = TaskIssue(code="DISK_FULL", message="The disk is full.")
            return SavedSettings(settings.not_saved_yet(), problem=problem)
        return save_settings(settings)

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(desk_app, "save_settings", save)
        try:
            yield go_on, begun
        finally:
            go_on.set()


@on_the_desk
async def test_an_earlier_save_does_not_hide_that_the_last_change_is_unsaved(
    tmp_path: Path,
) -> None:
    async with open_settings(tmp_path) as settings:
        with held_saves(refused=2) as (go_on, begun):
            await settings.light("Paper size")
            await settings.press("right")
            await settings.desk.until(lambda: bool(begun), "the first save")
            await settings.press("right")
            go_on.set()
            await settings.wait_to_see("The disk is full.", "not saved")

            assert settings.app_has.values == begun[1].values
            assert settings.app_has.save_pending
            await settings.press("ctrl+c")
            await settings.wait_to_see("Quit and lose this?", "unsaved settings")


@on_the_desk
async def test_what_changed_again_before_its_save_began_is_not_saved(tmp_path: Path) -> None:
    async with open_settings(tmp_path) as settings:
        with held_saves() as (go_on, begun):
            await settings.light("QR code density")
            await settings.press("right")
            await settings.desk.until(lambda: bool(begun), "the first save")
            await settings.press("right", "right", "right")
            last = settings.app_has.setting_value("qr_chunk_size")
            go_on.set()

            await settings.desk.until(lambda: not settings.app_has.save_pending, "the last save")
            assert len(begun) == 2
            assert settings.saved("qr_chunk_size") == last


@on_the_desk
async def test_a_save_that_fails_after_leaving_is_told_on_home(tmp_path: Path) -> None:
    async with open_settings(tmp_path) as settings:
        with held_saves(refused=1) as (go_on, begun):
            await settings.press("left")
            await settings.desk.until(lambda: bool(begun), "the save")
            await settings.press("escape")
            await settings.desk.until(lambda: settings.desk.open_task is None, "Home")
            go_on.set()

            await settings.wait_to_see("The disk is full.")
            assert settings.app_has.save_pending


@on_the_desk
async def test_a_save_that_fails_while_settings_closes_is_told_on_home(tmp_path: Path) -> None:
    async with open_settings(tmp_path) as settings:
        with held_saves(refused=1) as (go_on, begun):
            await settings.press("left")
            await settings.desk.until(lambda: bool(begun), "the save")
            # Home is back at this signal, and the Settings screen is not gone yet.
            app = settings.desk.app
            app.screen_change_signal.subscribe(app, lambda _home: go_on.set())
            await settings.press("escape")

            await settings.wait_to_see("The disk is full.")
            assert settings.desk.open_task is None
            assert settings.app_has.save_pending


async def leave_and_come_back(settings: OpenSettings) -> None:
    await settings.press("escape")
    await settings.desk.until(lambda: settings.desk.open_task is None, "Home")
    await settings.press("comma")
    await settings.wait_to_see("not saved yet")


@on_the_desk
async def test_a_save_from_before_leaving_does_not_hide_that_a_later_one_failed(
    tmp_path: Path,
) -> None:
    async with open_settings(tmp_path) as settings:
        with held_saves(refused=2) as (go_on, begun):
            await settings.light("Paper size")
            await settings.press("right")
            await settings.desk.until(lambda: bool(begun), "the first save")
            await leave_and_come_back(settings)
            await settings.light("Paper size")
            await settings.press("right")
            go_on.set()
            await settings.wait_to_see("The disk is full.", "not saved")

            assert settings.app_has.values == begun[1].values
            assert settings.app_has.save_pending
            await settings.press("ctrl+c")
            await settings.wait_to_see("Quit and lose this?", "unsaved settings")


@on_the_desk
async def test_a_save_from_before_leaving_is_shown_as_saved_after_coming_back(
    tmp_path: Path,
) -> None:
    async with open_settings(tmp_path) as settings:
        with held_saves() as (go_on, begun):
            await settings.press("left")
            await settings.desk.until(lambda: bool(begun), "the save")
            await leave_and_come_back(settings)
            go_on.set()

            await settings.wait_until_gone("not saved yet")
            assert not settings.app_has.save_pending


@contextmanager
def held_read() -> Iterator[tuple[Event, Event]]:
    """Let Settings read its file, and hold what was read until the second event is set.

    The first event says that the file was read.
    """
    was_read, go_on = Event(), Event()

    def read(path: Path | None, **offered: bool) -> SettingsFile:
        file = read_settings_file(path, **offered)
        was_read.set()
        wait_for_the_test(go_on, "the read of the settings")
        return file

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(settings_screen, "read_settings_file", read)
        try:
            yield was_read, go_on
        finally:
            go_on.set()


@on_the_desk
async def test_a_palette_opened_while_settings_load_uses_them_for_search(tmp_path: Path) -> None:
    async with open_settings(tmp_path) as settings:
        desk = settings.desk
        await settings.press("escape")
        await desk.until(lambda: desk.open_task is None, "Home")
        with held_read() as (was_read, read_ends):
            await settings.press("comma")
            await desk.until(was_read.is_set, "the settings file to be read")
            screen = desk.app.screen
            assert isinstance(screen, settings_screen.Settings)
            await settings.press("ctrl+p")
            await settings.wait_to_see("Search for commands", "Close Ethernity")
            assert not desk.sees("Copy the path of the settings file")

            read_ends.set()
            await desk.until(lambda: screen.settings is not None, "the settings to load")
            await desk.type("Copy the path")
            await settings.wait_to_see(
                "Copy the path of the settings file", "It goes to the clipboard"
            )


@on_the_desk
async def test_a_read_from_before_a_save_ended_does_not_bring_old_values_back(
    tmp_path: Path,
) -> None:
    async with open_settings(tmp_path) as settings:
        with held_saves() as (save_ends, begun), held_read() as (was_read, read_ends):
            await settings.light("Paper size")
            await settings.press("right")
            await settings.desk.until(lambda: bool(begun), "the save")
            await settings.press("escape")
            await settings.desk.until(lambda: settings.desk.open_task is None, "Home")
            await settings.press("comma")
            await settings.desk.until(was_read.is_set, "the old file to be read")
            save_ends.set()
            await settings.wait_until_saved("page_size", "LETTER")
            read_ends.set()
            await settings.desk.app.workers.wait_for_complete()
            await settings.desk.settle()

            assert "Letter" in settings.row("Paper size")
            assert settings.app_has.setting_value("page_size") == "LETTER"
            await settings.light("QR code density")
            await settings.press("right")
            await settings.wait_until_saved("qr_chunk_size", 640)
            assert settings.saved("page_size") == "LETTER"


@pytest.mark.parametrize("refused", [0, 1], ids=["saved", "refused"])
@on_the_desk
async def test_how_a_late_save_ended_is_shown_under_a_dialog_too(
    tmp_path: Path, refused: int
) -> None:
    async with open_settings(tmp_path) as settings:
        with held_saves(refused=refused) as (go_on, begun):
            await settings.press("left")
            await settings.desk.until(lambda: bool(begun), "the save")
            await leave_and_come_back(settings)
            await settings.light("QR code density")
            await settings.press("enter")
            await settings.wait_to_see("Type a whole number")
            go_on.set()
            if refused:
                await settings.wait_to_see("The disk is full.")
            else:
                await settings.desk.until(lambda: not settings.app_has.save_pending, "the save")
            await settings.press("escape")
            await settings.wait_until_gone("Type a whole number")

            await settings.wait_until_gone("not saved yet")
            for words in ("not saved", "s save again"):
                assert settings.desk.sees(words) == bool(refused)


@on_the_desk
async def test_a_change_in_one_app_does_not_count_in_another(tmp_path: Path) -> None:
    here, there = tmp_path / "here", tmp_path / "there"
    here.mkdir()
    there.mkdir()
    async with open_settings(here) as settings, open_settings(there) as others:
        with held_saves() as (go_on, begun):
            await settings.press("left")
            await settings.desk.until(lambda: bool(begun), "the save")
            await others.light("Paper size")
            await others.press("right")
            go_on.set()

            await others.wait_until_saved("page_size", "LETTER")
            await settings.desk.until(lambda: not settings.app_has.save_pending, "its own save")
            assert settings.saved("render_style") != "sentinel"
            assert settings.saved("page_size") == "A4"


@on_the_desk
async def test_where_the_old_file_is_kept_is_told_on_home_too(tmp_path: Path) -> None:
    async with open_settings(tmp_path, text="this is [not toml") as settings:
        await settings.wait_to_see("keeps the old one")
        with held_saves() as (go_on, begun):
            await settings.press("left")
            await settings.desk.until(lambda: bool(begun), "the save")
            await settings.press("escape")
            await settings.desk.until(lambda: settings.desk.open_task is None, "Home")
            go_on.set()

            await settings.wait_to_see("kept as")


@on_the_desk
async def test_the_folder_of_the_file_is_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[Path] = []
    monkeypatch.setattr(settings_screen, "open_folder", opened.append)
    async with open_settings(tmp_path) as settings:
        await settings.light("Show the file")
        await settings.press("enter")
        await settings.desk.until(lambda: opened == [tmp_path], "the folder")

        await settings.command("Show the settings file")
        await settings.desk.until(lambda: opened == [tmp_path, tmp_path], "the folder again")


@pytest.mark.parametrize("leaves", [False, True], ids=["in Settings", "after leaving it"])
@on_the_desk
async def test_a_folder_that_cannot_be_opened_is_told(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, leaves: bool
) -> None:
    asked, answer = Event(), Event()

    def refuse(_folder: Path) -> None:
        asked.set()
        wait_for_the_test(answer, "the viewer")
        raise OSError("no viewer")

    monkeypatch.setattr(settings_screen, "open_folder", refuse)
    async with open_settings(tmp_path) as settings:
        await settings.light("Show the file")
        await settings.press("enter")
        await settings.desk.until(asked.is_set, "the viewer")
        if leaves:
            await settings.press("escape")
            await settings.desk.until(lambda: settings.desk.open_task is None, "Home")
        answer.set()

        await settings.wait_to_see("The folder can't be opened.")


@on_the_desk
async def test_a_save_that_ends_at_once_leaves_nothing_unsaved(tmp_path: Path) -> None:
    """The end of a quick save reached the app before the word that the save had begun."""

    def at_once(app: desk_app.DeskApp, asked: SettingsTaskState) -> None:
        app._take_saved(asked, save_settings(asked))

    async with open_settings(tmp_path) as settings:
        with pytest.MonkeyPatch.context() as patched:
            patched.setattr(desk_app.DeskApp, "_write_settings", at_once)
            await settings.light("Paper size")
            await settings.press("right")

            await settings.wait_until_saved("page_size", "LETTER")
