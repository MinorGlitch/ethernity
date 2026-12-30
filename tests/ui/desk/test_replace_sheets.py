"""Replace sheets: what is printed, how it looks, and what the options are for."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from ethernity.app.desk.panels.replace_facts import CountedSheets, NewSheets, count_new_sheets
from ethernity.app.desk.widgets.print_preview import PrintPreview
from ethernity.jobs.replace.request import ReplacementRecoveryRequest
from tests.support.desk import on_the_desk
from tests.support.opened_backup import HeldChecks, open_snapshot, sheet
from tests.support.samples import SMALLEST_WINDOW, USUAL_WINDOW
from tests.support.update_tasks import HeldShardCount, made_up_shard_count, open_replace


@on_the_desk
async def test_a_new_set_is_offered_and_the_old_sheets_keep_working(tmp_path: Path) -> None:
    async with open_replace(tmp_path) as desk:
        await desk.wait_to_see("a new set", "3 PDFs, 3 pages", "Review pages  r")
        assert desk.sees("plus any 2 of 3", "Enough of the old shards still", "don't mix.")


@on_the_desk
async def test_the_number_of_sheets_can_be_changed_and_stays_on_other_tabs(tmp_path: Path) -> None:
    async with open_replace(tmp_path) as desk:
        await desk.press("down", "right", "right", "down", "right")
        await desk.wait_to_see("plus any 3 of 5", "5 PDFs, 5 pages")
        await desk.go_to("1", "restore")
        await desk.go_to("3", "replace_recovery_docs")
        await desk.wait_to_see("plus any 3 of 5", "5 PDFs, 5 pages")


@on_the_desk
async def test_an_old_sheet_is_printed_again_once_the_others_are_loaded(tmp_path: Path) -> None:
    old = [tmp_path / name for name in ("first.png", "second.png")]
    for path in old:
        path.write_bytes(b"a scan")
    loaded = open_snapshot(sheets=tuple(sheet(n, file=str(f)) for n, f in enumerate(old, 1)))
    async with open_replace(tmp_path, open_snapshot(), loaded) as desk:
        await desk.wait_to_see("To print an old shard again")
        await desk.press("enter")
        await desk.pick("Load shards", "first.png", "second.png")
        await desk.wait_to_see("Or only shards that are missing")
        await desk.press("right")
        await desk.wait_to_see("only shard 3", "1 PDF, 1 page", "It works with the shards you")
        await desk.last_look()
        assert desk.sees("Print shard 3 again?")


@on_the_desk
async def test_the_signing_key_can_have_sheets_and_then_the_others_can_be_left_out(
    tmp_path: Path,
) -> None:
    async with open_replace(tmp_path) as desk:
        await desk.press("down", "down", "down", "right")
        await desk.wait_to_see("own shards", "6 PDFs, 6 pages", "Signing-key shards")
        await desk.press("up", "up", "up", "left")
        await desk.wait_to_see("none", "3 PDFs, 3 pages", "The shards stay")
        await desk.last_look()
        assert desk.sees("Create 3 signing-key shards?")


@on_the_desk
async def test_old_sheets_of_the_signing_key_are_loaded_in_the_options(tmp_path: Path) -> None:
    key = tmp_path / "key.png"
    key.write_bytes(b"a scan")
    loaded = open_snapshot(sheets=(replace(sheet(1, file=str(key)), kind="signing_key"),))
    async with open_replace(tmp_path, open_snapshot(), loaded) as desk:
        await desk.options()
        await desk.press("down", "enter")
        await desk.wait_to_see("Load signing-key shards")
        await desk.wait_to_light("key.png")
        await desk.press("space")
        await desk.wait_to_see("1 marked")
        await desk.press("enter")
        # The dialog stays open, and tells when they are read.
        await desk.wait_to_see("More options", "its old shards")
        assert desk.host.opened_backup.sheet_files == (key,)


@on_the_desk
async def test_the_design_and_the_paper_are_changed_beside_the_page(tmp_path: Path) -> None:
    async with open_replace(tmp_path) as desk:
        await desk.wait_to_see("Sentinel A4", "3 PDFs, 3 pages")
        await desk.press("tab", "right", "s")
        await desk.wait_until_gone("Sentinel")
        await desk.wait_to_see("Letter")
        assert desk.state.design != "sentinel"
        assert desk.state.paper_size == "LETTER"


@pytest.mark.parametrize("away", [("question_mark", "escape"), ("1", "3")], ids=["help", "tab"])
@on_the_desk
async def test_pages_that_were_not_counted_are_counted_when_the_user_comes_back(
    tmp_path: Path, away: tuple[str, str]
) -> None:
    fails, gone = True, {"config_path": tmp_path / "gone.toml"}

    def count(state: ReplacementRecoveryRequest, sheets: NewSheets) -> CountedSheets:
        if not fails:
            return made_up_shard_count(state, sheets)
        # This is the real count, so that its answer is the one the panel has to know.
        return count_new_sheets(state.model_copy(update=gone), sheets)

    async with open_replace(tmp_path, count=count) as desk:
        await desk.wait_to_see("Pages can't be counted")
        await desk.nothing_at_work()
        fails = False
        there, back = away
        await desk.press(there)
        await desk.wait_until_gone("Pages can't be counted")
        await desk.press(back)
        await desk.back()
        await desk.wait_to_see("3 PDFs, 3 pages", "Review pages  r")


@on_the_desk
async def test_nothing_goes_on_while_the_pages_are_counted(tmp_path: Path) -> None:
    count = HeldShardCount()
    async with open_replace(tmp_path, count=count) as desk:
        try:
            await desk.wait_to_see("3 PDFs, counting pages", "Counting pages")
            await desk.press("r")
            assert desk.task == "replace_recovery_docs"
        finally:
            count.end.set()
        await desk.wait_to_see("3 PDFs, 3 pages", "Review pages  r")


@on_the_desk
async def test_changed_options_are_counted_and_leave_room_for_the_folder(tmp_path: Path) -> None:
    async with open_replace(tmp_path, size=SMALLEST_WINDOW) as desk:
        await desk.press("down", "down", "down", "right")
        await desk.wait_to_see("own shards", "6 PDFs, 6 pages")
        await desk.options()
        # One key changes both numbers for the sheets of the signing key.
        await desk.press("down", "down", "right", "escape")
        await desk.back()
        for size in (SMALLEST_WINDOW, USUAL_WINDOW):
            await desk.desk.resize(*size)
            await desk.wait_to_see("2 options changed", "new folder here", "Review pages  r")


@on_the_desk
async def test_a_destination_change_never_counts_or_redraws_pages(tmp_path: Path) -> None:
    count = Mock(wraps=made_up_shard_count)
    check = Mock(return_value=None)
    async with open_replace(tmp_path, count=count, check_folder=check) as desk:
        await desk.wait_to_see("3 PDFs, 3 pages", "Review pages  r")
        await desk.nothing_at_work()
        preview = desk.screen.query_one("#replace_recovery_docs PrintPreview", PrintPreview)
        count.reset_mock()
        check.reset_mock()
        with patch.object(preview, "draw_page", wraps=preview.draw_page) as draw:
            await desk.press("w")
            await desk.wait_to_see("Save the new shards as")
            await desk.press("ctrl+u")
            await desk.type("other")
            await desk.press("enter")
            await desk.wait_to_see("other/", "3 PDFs, 3 pages", "Review pages  r")
            await desk.nothing_at_work()
            check.assert_called_with(tmp_path / "other")
            count.assert_not_called()
            draw.assert_not_called()

            check.reset_mock()
            await desk.press("down", "right")
            await desk.wait_to_see("plus any 2 of 4", "4 PDFs, 4 pages")
            await desk.nothing_at_work()
            check.assert_not_called()
            count.assert_called_once()
            assert draw.called


@on_the_desk
async def test_a_late_count_cannot_replace_the_new_layout(tmp_path: Path) -> None:
    slow = HeldChecks(at="the four-shard layout")
    slow.hold()

    def count(state: ReplacementRecoveryRequest, sheets: NewSheets) -> CountedSheets:
        if state.recovery_document_count == 4:
            slow()
        return made_up_shard_count(state, sheets)

    async with open_replace(tmp_path, count=count) as desk:
        await desk.wait_to_see("3 PDFs, 3 pages")
        try:
            await desk.press("down", "right")
            await slow.begin()
            await desk.wait_to_see("4 PDFs, counting pages")
            await desk.press("right")
            await desk.wait_to_see("5 PDFs, 5 pages", "Review pages  r")
        finally:
            slow.end.set()
        await desk.nothing_at_work()
        assert desk.sees("5 PDFs, 5 pages", "plus any 2 of 5")
        await desk.last_look()
        assert desk.sees("Create 5 new shards?")
