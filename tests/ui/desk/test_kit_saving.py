"""Recovery kit: where the PDF is saved, and that no file is replaced without a question."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest import mock

import pytest

from ethernity.app.desk import run_screen
from ethernity.tasks.kit import ApprovedKit, PrintKitTaskState
from tests.support.desk_backup import on_the_desk
from tests.support.desk_kit import USUAL_NAME, open_kit, refused_at_the_end, saved_at_once

OLD = b"somebody else's file"
needs_folder_rights = pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="needs folder rights"
)


@on_the_desk
async def test_the_bar_names_the_file_and_whether_it_is_new(tmp_path: Path) -> None:
    async with open_kit(tmp_path) as kit:
        await kit.wait_to_see(USUAL_NAME, "new file here")


@on_the_desk
async def test_a_file_is_named_in_the_picker_and_shown_in_full_in_the_last_look(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "for [bold]ada"
    folder.mkdir()
    async with open_kit(folder) as kit:
        await kit.name_the_file("paper kit.pdf")
        await kit.wait_to_see("paper kit.pdf", "new file here")
        await kit.last_look()
        await kit.wait_to_see("Create this kit?", "for [bold]ada/", "paper kit.pdf")
    assert list(folder.iterdir()) == []


@on_the_desk
async def test_another_folder_is_named_in_the_bar(tmp_path: Path) -> None:
    (tmp_path / "paper").mkdir()

    def save_there(state: PrintKitTaskState) -> None:
        state.output_path = tmp_path / "paper" / "kit.pdf"

    async with open_kit(tmp_path, prepare=save_there, size=(160, 45)) as kit:
        await kit.wait_to_see("kit.pdf", "new file in ", "paper/")


@on_the_desk
async def test_the_name_of_a_folder_is_not_taken_for_the_file(tmp_path: Path) -> None:
    (tmp_path / "letters.pdf").mkdir()
    async with open_kit(tmp_path) as kit:
        await kit.name_the_file("letters.pdf")
        await kit.wait_to_see("This is the name of a folder. Type another name.")
        assert kit.state.output_path.name == USUAL_NAME


@on_the_desk
async def test_a_name_that_is_no_pdf_is_refused_with_a_way_to_change_it(tmp_path: Path) -> None:
    async with open_kit(tmp_path) as kit:
        await kit.name_the_file("kit.txt")
        await kit.wait_to_see("Can't save here", "Use a .pdf file name.", "Change folder")
        await kit.press("r")
        await kit.desk.settle()
        assert kit.desk.open_task == "kit"


@on_the_desk
async def test_pressing_enter_again_and_again_never_replaces_a_file(tmp_path: Path) -> None:
    (tmp_path / USUAL_NAME).write_bytes(OLD)
    async with open_kit(tmp_path) as kit:
        await kit.wait_to_see("replaces the one here", "Review pages")
        await kit.press("enter")
        await kit.wait_for_last_look()
        await kit.wait_to_see("Replace the file that is here?", "The old file will be gone.")
        await kit.press("enter")
        await kit.back_on_the_kit()
        await kit.desk.press_at_once("enter", "enter")
        await kit.wait_for_last_look()
        assert kit.desk.result is None
    assert (tmp_path / USUAL_NAME).read_bytes() == OLD


@on_the_desk
async def test_a_file_that_appeared_since_the_screen_opened_is_asked_about(tmp_path: Path) -> None:
    async with open_kit(tmp_path) as kit:
        await kit.wait_to_see("new file here", "Review pages")
        (tmp_path / USUAL_NAME).write_bytes(OLD)
        await kit.last_look()
        await kit.wait_to_see("Replace the file that is here?")
    assert (tmp_path / USUAL_NAME).read_bytes() == OLD


@on_the_desk
async def test_a_file_that_appears_during_the_last_look_is_kept_and_then_asked_about(
    tmp_path: Path,
) -> None:
    async with open_kit(tmp_path) as kit:
        await kit.wait_to_see("new file here", "Review pages")
        await kit.last_look()
        await kit.wait_to_see("Create this kit?")
        (tmp_path / USUAL_NAME).write_bytes(OLD)
        await kit.press("enter")
        await kit.wait_to_see("The kit was not made", "There is now a file with this name.")
        await kit.press("enter")
        await kit.wait_to_see("Replace the file that is here?")
    assert (tmp_path / USUAL_NAME).read_bytes() == OLD


@needs_folder_rights
@on_the_desk
async def test_a_read_only_folder_is_noticed_before_the_last_look(tmp_path: Path) -> None:
    folder = tmp_path / "locked"
    folder.mkdir()
    folder.chmod(0o500)
    try:
        async with open_kit(folder) as kit:
            await kit.wait_to_see("Can't save here", "this folder is read-only", "Change folder")
            await kit.press("enter")
            await kit.wait_to_see("Save the kit as")
    finally:
        folder.chmod(0o700)


@on_the_desk
async def test_a_refused_save_leads_to_another_place_and_keeps_the_kit(tmp_path: Path) -> None:
    with mock.patch.object(ApprovedKit, "execute", refused_at_the_end):
        async with open_kit(tmp_path) as kit:
            await kit.wait_to_see("5 pages", "6 pages")
            await kit.click("Paste text and scan QR codes")
            await kit.wait_to_see("1 PDF, 6 pages")
            await kit.last_look()
            await kit.press("enter")
            await kit.wait_to_see("The kit was not made", "This folder is read-only.")
            await kit.press("enter")
            await kit.wait_to_see("Save the kit as")
            assert kit.state.variant == "scanner"


@on_the_desk
async def test_f_opens_the_folder_of_a_finished_kit_and_not_the_pdf(tmp_path: Path) -> None:
    opened: list[Path] = []
    with (
        mock.patch.object(ApprovedKit, "execute", saved_at_once),
        mock.patch.object(run_screen, "open_folder", opened.append),
    ):
        async with open_kit(tmp_path) as kit:
            await kit.wait_to_see("new file here", "Review pages")
            await kit.last_look()
            await kit.press("enter")
            await kit.wait_to_see("Your kit is ready", "f open the folder")
            await kit.press("f")
            await kit.desk.until(lambda: bool(opened), "the folder")
            assert opened == [kit.state.destination.parent]


@on_the_desk
async def test_a_long_name_in_wide_signs_leaves_the_button_its_room(tmp_path: Path) -> None:
    folder = tmp_path / ("\u66f8\u985e" * 12)
    folder.mkdir()

    def save_there(state: PrintKitTaskState) -> None:
        state.output_path = folder / ("\u5fa9\u65e7\u30ad\u30c3\u30c8" * 8 + ".pdf")

    async with open_kit(tmp_path, prepare=save_there) as kit:
        await kit.wait_to_see("1 PDF, 5 pages", "\u5fa9\u65e7\u30ad\u30c3\u30c8", "\u2026")
        await kit.wait_to_see("new file in ", "\u985e/", "Review pages")


@on_the_desk
async def test_the_picker_offers_no_way_to_have_no_file(tmp_path: Path) -> None:
    async with open_kit(tmp_path) as kit:
        await kit.press("w")
        await kit.wait_to_see("Save the kit as", USUAL_NAME)
        assert not kit.sees(" none")
        await kit.press("escape")
        await kit.wait_until_gone("Save the kit as")
        assert kit.state.output_path.name == USUAL_NAME
