"""The pictures of a run while it works: every page in its place, then the test of the key.

Nothing on the screen may be ahead of the run, so every test holds the run at a point, reads the
picture there, and also looks for what must not be there yet.
"""

from __future__ import annotations

import errno
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from threading import Event, get_ident
from typing import Any
from unittest import mock

import pytest

from ethernity.app.desk.press import KeyTestPicture, PageGrid, Press
from ethernity.app.desk.run_screen import Answer
from ethernity.render.errors import RenderValidationError
from ethernity.tasks.add_files import AddFilesTaskState
from ethernity.tasks.backup_snapshot import OpenBackupSnapshot
from ethernity.tasks.kit import ApprovedKit, PrintKitTaskState
from ethernity.tasks.models import TaskExecutionResult
from ethernity.tasks.page_plan import DocumentPages
from ethernity.tasks.replace_recovery_docs import ReplaceRecoveryDocsTaskState
from ethernity.workflows.shared.events import (
    emit_phase,
    emit_progress,
    report_checked_page,
    report_render_page,
)
from tests.support import desk_add, desk_kit, desk_replace
from tests.support.desk import Desk
from tests.support.desk_backup import on_the_desk
from tests.support.desk_dialogs import some_records
from tests.support.desk_open import sheet
from tests.support.desk_press import (
    LINE,
    NEXT,
    READ,
    STAYS,
    WHITE,
    PressedRun,
    bars,
    filled,
    lines,
    open_press,
    paged,
    pages,
    places,
    shows,
    signs,
    words,
)
from tests.support.desk_rebuild import BARE, PAGES, WITH_SHEETS, RebuildDesk, open_rebuild
from tests.support.desk_run import HeldBackup, HeldClock, held_backup
from tests.support.waiting import wait_for_the_test

SIZES = [(116, 34), (120, 36), (160, 45), (116, 60), (205, 54), (300, 90)]
# The usual run here: a backup of 3 pages, a guide of 2, an inventory and 3 sheets, so 9 pages.
DARK, ALL_WHITE = ["dark"] * 9, ["white"] * 9
PASSED = ("✓ Shard 1", "✓ Shard 2", "✓ Key")
FILES = [("deed.pdf", 3000), ("letter.txt", 1200)]


def files_of_the_backup(state: HeldBackup) -> Any:
    return replace(paged(3, 2)(state), tested=lambda: FILES)


def a_backup(folder: Path) -> HeldBackup:
    return held_backup(some_records(folder))


async def _open_the_backup(run: PressedRun) -> None:
    """Let the run go on until its test has passed and is all on the screen."""
    await run.go("open")
    await run.wait_for("test")
    await run.desk.until(lambda: "✓ 2 files" in run.signs, "the files of the backup")


# Every page in its place


@on_the_desk
async def test_every_page_has_a_dark_place_before_the_first_report(tmp_path: Path) -> None:
    async with open_press(a_backup(tmp_path)) as run:
        assert run.shows == "piles"
        assert not run.host.screen.has_class("-pressing")
        await run.start()
        await run.wait_for_pages(*DARK)
        assert run.host.screen.has_class("-pressing")
        assert "0 of" not in words(run.host.screen, PageGrid)


@on_the_desk
async def test_a_page_is_white_only_after_it_was_read_back(tmp_path: Path) -> None:
    async with open_press(a_backup(tmp_path)) as run:
        await run.start()
        await run.go("begin 1")
        await run.wait_to_see("Backup PDF, preparing")
        assert run.pages == DARK
        await run.go("drawn 1")
        await run.wait_for_pages(*["grey"] * 3, *DARK[3:])
        await run.go("page 1 of 1")
        await run.wait_for_pages("white", *["grey"] * 2, *DARK[3:])
        assert "✓" not in words(run.host.screen, PageGrid)
        await run.go("page 3 of 1")
        await run.wait_for_pages(*["white"] * 3, *DARK[3:])
        # All pages were read back, but the run has not said yet that the PDF is good.
        assert "✓" not in words(run.host.screen, PageGrid)
        await run.go("checked 1")
        await run.desk.until(
            lambda: words(run.host.screen, PageGrid).count("✓") == 1, "the tick of the backup"
        )
        await run.go("drawn 2")
        await run.wait_for_pages(*["white"] * 3, *["grey"] * 2, *DARK[5:])


@on_the_desk
async def test_the_places_never_move(tmp_path: Path) -> None:
    async with open_press(a_backup(tmp_path)) as run:
        await run.start()
        await run.wait_for_pages(*DARK)
        before = [place[:4] for place in places(run.host.screen)]
        for point in ("page 2 of 1", "drawn 2", "page 1 of 4", "checked 6"):
            await run.go(point)
            done = len(run.host.progress.finished) if run.host.progress else 0
            await run.desk.until(lambda count=done: "white" in run.pages, "a white page")
            assert [place[:4] for place in places(run.host.screen)] == before, (point, done)


@on_the_desk
async def test_pages_ease_into_white_and_never_go_ahead(tmp_path: Path) -> None:
    async with open_press(a_backup(tmp_path), animated=True) as run:
        await run.start()
        await run.go("page 2 of 1")
        # The clock stands still: the pages were read back, and have only just begun to turn.
        await run.desk.until(lambda: run.shows == "pages" and "grey" in run.pages, "grey pages")
        assert "white" not in run.pages
        run.clock.now += WHITE
        await run.wait_for_pages(*["white"] * 2, "grey", *DARK[3:])


# Runs that do not make what was counted


@on_the_desk
async def test_without_a_count_the_piles_stay_until_the_key_is_tested(tmp_path: Path) -> None:
    uncounted = paged(None, None)
    documents = paged(3, 2)(a_backup(tmp_path)).plan.documents
    state = held_backup(tmp_path / "records")
    async with open_press(state, job=uncounted, makes=documents) as run:
        await run.start()
        await run.wait_to_see("Making your backup")
        assert run.shows == "piles"
        for point, papers in (
            ("page 2 of 1", ["checking", *["empty"] * 5]),
            ("page 1 of 2", ["checked", "checking", *["empty"] * 4]),
            ("checked 6", ["checked"] * 6),
        ):
            await run.go(point)
            await run.desk.until(lambda papers=papers: run.papers == papers, str(papers))
            assert run.shows == "piles"
        await run.go("testing")
        await run.wait_for_signs()
        assert run.lines == set()
        await run.go("shard 1")
        await run.wait_for_signs("✓ Shard 1")


@on_the_desk
async def test_another_number_of_pdfs_than_planned_falls_back_to_the_piles(tmp_path: Path) -> None:
    planned = paged(3, 2)(a_backup(tmp_path)).plan.documents
    state = held_backup(tmp_path / "records")
    # The inventory is left out.
    async with open_press(state, makes=(*planned[:2], *planned[3:])) as run:
        await run.start()
        await run.go("reading")
        await run.wait_for_pages(*DARK)
        await run.go("drawing")
        await run.wait_for("piles")
        await run.go("page 1 of 4")
        await run.wait_to_see("Shard 2, checking 1 page", "of 5 PDFs")
        assert run.shows == "piles"
        assert run.papers == ["checked"] * 3 + ["checking"]


@on_the_desk
async def test_the_test_shows_only_sheets_that_the_run_has_made(tmp_path: Path) -> None:
    planned = paged(3, 2)(a_backup(tmp_path)).plan.documents
    state = held_backup(tmp_path / "records")
    # The last sheet is left out.
    async with open_press(state, makes=planned[:-1]) as run:
        await run.start()
        await run.go("shard 1")
        await run.wait_for_signs("✓ Shard 1")
        assert "Shard 3" not in words(run.host.screen, KeyTestPicture)


# The test of the key


@on_the_desk
async def test_each_part_of_the_test_is_green_only_after_it_passed(tmp_path: Path) -> None:
    async with open_press(a_backup(tmp_path), job=files_of_the_backup) as run:
        await run.start()
        await run.go("testing")
        await run.wait_for_signs()
        assert run.lines == set()
        await run.go("shard 1")
        await run.wait_for_signs("✓ Shard 1")
        assert run.lines == {"green"}
        await run.go("shard 2")
        await run.wait_for_signs("✓ Shard 1", "✓ Shard 2")
        await run.go("key")
        await run.wait_for_signs(*PASSED)
        # The names of the files come only from an opened backup.
        assert "deed.pdf" not in words(run.host.screen, KeyTestPicture)
        assert "Backup" in words(run.host.screen, KeyTestPicture)
        await run.go("open")
        await run.wait_for_signs(*PASSED, "✓ 2 files")
        shown = words(run.host.screen, KeyTestPicture)
        assert "deed.pdf" in shown and "letter.txt" in shown
        assert run.lines == {"green"}


@pytest.mark.parametrize("sheets", [1, 5])
@on_the_desk
async def test_the_job_says_how_many_sheets_the_test_needs(tmp_path: Path, sheets: int) -> None:
    jobs = []

    def job(state: HeldBackup) -> Any:
        jobs.append(paged(3, 2, sheets=sheets)(state))
        return jobs[-1]

    async with open_press(a_backup(tmp_path), job=job) as run:
        needed = jobs[0].needed
        assert needed == min(sheets, 2)
        await run.start()
        await run.go("testing")
        await run.wait_for("test")
        picture, spare = run.host.screen.query_one(KeyTestPicture), ("spare",) * (sheets - needed)
        assert picture.facts.parts == ("awaited",) * needed + spare
        await run.go(f"shard {needed}")
        await run.desk.until(
            lambda: picture.facts.parts == ("read",) * needed + spare, "the shards that were read"
        )
        await run.desk.until(lambda: run.lines == {"green"}, "a green line")
        assert "✓ Key" not in run.signs


@on_the_desk
async def test_without_sheets_the_passphrase_is_not_shown_as_a_passed_test(tmp_path: Path) -> None:
    async with open_press(a_backup(tmp_path), job=paged(3, 2, sheets=0)) as run:
        assert "key" not in run.run.points
        await run.start()
        await run.go("testing")
        await run.wait_for_signs()
        assert "Passphrase" in words(run.host.screen, KeyTestPicture)
        assert run.lines == set()
        await run.go("open")
        await run.desk.until(lambda: run.lines == {"green"}, "the line to the backup")
        assert [sign for sign in run.signs if "Key" in sign] == []


@on_the_desk
async def test_all_pages_are_white_for_a_moment_before_the_test_comes(tmp_path: Path) -> None:
    async with open_press(a_backup(tmp_path), animated=True) as run:
        await run.start()
        await run.go("shard 1")
        await run.wait_to_see("Do shards 1 and 2 open the backup?")
        run.clock.now += 0.4
        await run.wait_for_pages(*ALL_WHITE)
        run.clock.now += NEXT - 0.4
        await run.wait_for("test")
        run.clock.now += LINE
        await run.wait_for_signs("✓ Shard 1")


@on_the_desk
async def test_the_list_of_files_is_made_beside_the_run(tmp_path: Path) -> None:
    let_it_go, asked_in = Event(), []

    def slow() -> list[tuple[str, int]]:
        asked_in.append(get_ident())
        wait_for_the_test(let_it_go, "the list of the files")
        return FILES

    async with open_press(a_backup(tmp_path), job=paged(3, 2, tested=slow)) as run:
        try:
            await run.start()
            await run.desk.until(lambda: bool(asked_in), "the question for the files")
            assert asked_in != [get_ident()]
            # The screen and the run go on without the list.
            await run.go("page 1 of 1")
            await run.wait_for_pages("white", *["grey"] * 2, *DARK[3:])
            await run.go("open")
            await run.wait_for_signs(*PASSED, "✓ Backup")
            assert "deed.pdf" not in words(run.host.screen, KeyTestPicture)
        finally:
            let_it_go.set()
        await run.wait_for_signs(*PASSED, "✓ 2 files")
        assert "deed.pdf" in words(run.host.screen, KeyTestPicture)
        assert len(asked_in) == 1


@on_the_desk
async def test_without_a_list_of_the_files_the_backup_opens_without_names(tmp_path: Path) -> None:
    async with open_press(a_backup(tmp_path)) as run:
        await run.start()
        await run.go("open")
        await run.wait_for_signs(*PASSED, "✓ Backup")
        await run.go_to_the_end()
        await run.wait_to_see("Your backup is ready")


@on_the_desk
async def test_the_files_of_a_new_backup_are_those_that_the_run_has_loaded(tmp_path: Path) -> None:
    state = a_backup(tmp_path)
    # A file that was chosen and is gone by now is not in the backup, and one that came is.
    state.run.loaded = (("letter.txt", 1200), ("late.txt", 8), ("deed.pdf", 3000))
    async with open_press(state) as run:
        assert run.host.screen.job.tested is None
        await run.start()
        await run.go("key")
        await run.wait_for("test")
        assert "deed.pdf" not in words(run.host.screen, KeyTestPicture)
        await run.go("open")
        await run.wait_for_signs(*PASSED, "✓ 3 files")
        names = words(run.host.screen, KeyTestPicture)
        assert names.index("deed.pdf") < names.index("letter.txt") < names.index("late.txt")


# How it ends


@pytest.mark.parametrize("animated", [False, True])
@on_the_desk
async def test_the_opened_backup_stays_until_it_was_read(tmp_path: Path, animated: bool) -> None:
    async with open_press(a_backup(tmp_path), job=files_of_the_backup, animated=animated) as run:
        await run.start()
        await run.go("open")
        await run.wait_to_see("Do shards 1 and 2 open the backup?")
        if animated:
            run.clock.now += NEXT
            await run.wait_for("test")
            # The parts of the test come one after the other, also when the run did all at once.
            assert "✓ 2 files" not in run.signs
            await run.ease(3 * LINE)
        await _open_the_backup(run)
        await run.go_to_the_end()
        await run.wait_to_see("Your backup is ready")
        assert run.shows == "test"
        if not animated:
            run.clock.now += STAYS
            await run.desk.settle()
            assert run.shows == "test"
        run.clock.now += READ
        await run.wait_for("piles")
        assert run.papers == ["checked"] * 6
        assert not run.host.screen.has_class("-pressing")


@on_the_desk
async def test_a_slow_save_shows_the_piles_once_the_backup_was_read(tmp_path: Path) -> None:
    async with open_press(a_backup(tmp_path), job=files_of_the_backup) as run:
        await run.start()
        await _open_the_backup(run)
        await run.go("saving")
        await run.wait_to_see("Saving. This can't be stopped now.")
        run.clock.now += READ
        await run.wait_for("piles")
        await run.go_to_the_end()
        assert run.shows == "piles"


_FAILED_AT = {
    "shard 1": [],
    "shard 2": ["✓ Shard 1"],
    "key": ["✓ Shard 1", "✓ Shard 2", "× Key"],
    "open": ["✓ Shard 1", "✓ Shard 2", "✓ Key"],
}


@pytest.mark.parametrize("before", _FAILED_AT)
@on_the_desk
async def test_a_failed_test_stays_with_its_red_line_and_no_other_tick(
    tmp_path: Path, before: str
) -> None:
    async with open_press(a_backup(tmp_path), job=files_of_the_backup) as run:
        await run.start()
        await run.fail(before, ValueError("these pages don't open it"))
        await run.wait_for_signs(*_FAILED_AT[before])
        await run.wait_to_see("Your backup was not made")
        assert "deed.pdf" not in words(run.host.screen, KeyTestPicture)
        assert "✓ Backup" not in run.signs
        if before == "key":
            assert run.lines == {"green"}
        else:
            assert "red" in run.lines
        # It stays to be looked at.
        run.clock.now += 100
        await run.desk.settle()
        assert run.shows == "test"
        assert run.signs == sorted(_FAILED_AT[before])


@on_the_desk
async def test_trying_again_after_a_failed_test_starts_clean(tmp_path: Path) -> None:
    async with open_press(a_backup(tmp_path), job=files_of_the_backup) as run:
        await run.start()
        await run.fail("open", ValueError("these pages don't open it"))
        await run.wait_for_signs(*PASSED)
        run.run.error = None
        run.run.hold()
        await run.click("Try again")
        await run.wait_for_pages(*DARK)
        await run.go("page 1 of 1")
        await run.wait_for_pages("white", *["grey"] * 2, *DARK[3:])
        await run.go("testing")
        await run.wait_for_signs()
        assert run.lines == set()
        await _open_the_backup(run)
        await run.go_to_the_end()
        run.clock.now += READ
        await run.wait_for("piles")
        assert len(run.run.states) == 2


@on_the_desk
async def test_a_page_with_a_fault_never_looks_checked(tmp_path: Path) -> None:
    async with open_press(a_backup(tmp_path)) as run:
        await run.start()
        await run.go("page 1 of 1")
        await run.wait_for_pages("white", *["grey"] * 2, *DARK[3:])
        run.run.error = RenderValidationError("Page 2 can't be read back")
        await run.go_to_the_end()
        await run.wait_for("piles")
        await run.wait_to_see("Your backup was not made")
        assert run.papers == ["failed", *["unmade"] * 5]


@on_the_desk
async def test_trying_again_after_a_faulty_page_has_no_white_page(tmp_path: Path) -> None:
    async with open_press(a_backup(tmp_path)) as run:
        await run.start()
        await run.fail("page 2 of 2", RenderValidationError("Page 2 can't be read back"))
        await run.wait_for("piles")
        run.run.error = None
        run.run.hold()
        await run.click("Try again")
        await run.wait_for_pages(*DARK)
        assert filled(run.host.screen) == [(0, None)]


@on_the_desk
async def test_a_failure_while_saving_keeps_no_page_that_looks_saved(tmp_path: Path) -> None:
    async with open_press(a_backup(tmp_path), job=files_of_the_backup) as run:
        await run.start()
        await _open_the_backup(run)
        await run.fail("end", OSError(errno.ENOSPC, "No space left"))
        await run.wait_to_see("Your backup was not made", "It failed at 'Save'")
        # At once: the clock stands still, and an opened backup would look like one that is there.
        await run.desk.settle()
        assert run.shows == "piles"
        assert run.papers == ["unsaved"] * 6


@on_the_desk
async def test_what_an_earlier_run_still_tells_does_not_hide_the_next_one(tmp_path: Path) -> None:
    async with open_press(a_backup(tmp_path), job=files_of_the_backup) as run:
        await run.start()
        await _open_the_backup(run)
        await run.fail("end", OSError(errno.ENOSPC, "No space left"))
        run.run.error = None
        run.run.hold()
        await run.click("Try again")
        await run.wait_for_pages(*DARK)
        press = run.host.screen.query_one(Press)
        press.post_message(Press.Through())
        await run.desk.settle()
        await run.go("page 1 of 1")
        await run.wait_for_pages("white", *["grey"] * 2, *DARK[3:])
        await run.go("shard 1")
        await run.wait_for_signs("✓ Shard 1")


# Stopping


@on_the_desk
async def test_stopping_while_pages_are_read_back(tmp_path: Path) -> None:
    async with open_press(a_backup(tmp_path)) as run:
        await run.start()
        await run.go("page 1 of 2")
        await run.wait_for_pages(*["white"] * 4, "grey", *DARK[5:])
        await run.press("escape")
        await run.wait_to_see("Stopping", "Nothing will be saved.")
        assert run.shows == "pages"
        await run.desk.until(lambda: run.pages[0] == "faded", "the pages that are given up")
        assert run.pages[:3] == ["faded"] * 3
        await run.go_to_the_end()
        await run.wait_for("piles")
        await run.wait_to_see("Stopped")
        assert run.papers == ["unsaved", *["unmade"] * 5]


@on_the_desk
async def test_no_page_stays_white_while_the_run_stops(tmp_path: Path) -> None:
    async with open_press(a_backup(tmp_path)) as run:
        await run.start()
        await run.go("page 1 of 2")
        await run.wait_for_pages(*["white"] * 4, "grey", *DARK[5:])
        await run.press("escape")
        await run.wait_to_see("Stopping", "Nothing will be saved.")
        await run.desk.until(lambda: run.pages[0] == "faded", "the pages that are given up")
        # Page 1 of the guide was read back too, and nothing of the guide is kept either.
        assert "white" not in run.pages


@pytest.mark.parametrize("last", ["shard 1", "key"])
@on_the_desk
async def test_stopping_during_the_test(tmp_path: Path, last: str) -> None:
    async with open_press(a_backup(tmp_path)) as run:
        await run.start()
        await run.go(last)
        passed = PASSED[: 1 if last == "shard 1" else 3]
        await run.wait_for_signs(*passed)
        await run.press("escape")
        await run.wait_to_see("Stopping", "Nothing will be saved.")
        assert run.shows == "test"
        assert run.signs == sorted(passed)
        assert "red" not in run.lines
        await run.go_to_the_end()
        await run.wait_for("piles")
        await run.wait_to_see("Stopped")
        assert run.papers == ["unsaved"] * 6


@on_the_desk
async def test_a_run_that_was_stopped_after_its_test_shows_the_piles_at_once(
    tmp_path: Path,
) -> None:
    async with open_press(a_backup(tmp_path), job=files_of_the_backup) as run:
        await run.start()
        await _open_the_backup(run)
        await run.press("escape")
        await run.wait_to_see("Stopping", "Nothing will be saved.")
        await run.go_to_the_end()
        await run.desk.settle()
        await run.wait_to_see("Stopped")
        # An opened backup with a tick, beside "Stopped", would look like one that was saved.
        assert run.shows == "piles"


@on_the_desk
async def test_starting_again_after_a_stop_starts_clean(tmp_path: Path) -> None:
    async with open_press(a_backup(tmp_path)) as run:
        await run.start()
        await run.go("key")
        await run.wait_for_signs(*PASSED)
        await run.press("escape")
        await run.wait_to_see("Stopping")
        await run.go_to_the_end()
        await run.wait_for("piles")
        run.run.hold()
        await run.click("Start again")
        await run.wait_for_pages(*DARK)
        await run.go("testing")
        await run.wait_for_signs()
        assert run.lines == set()


# The bars on the right


@on_the_desk
async def test_the_bar_of_a_pdf_grows_with_its_pages_and_is_not_made_anew(tmp_path: Path) -> None:
    async with open_press(a_backup(tmp_path), job=paged(4, 3)) as run:
        await run.start()
        await run.go("checked 1")
        await run.go("drawn 2")
        waiting = [(0, 1)] * 4
        await run.desk.until(
            lambda: filled(run.host.screen) == [(1, 1), (0, None), *waiting], "a bar at work"
        )
        await run.go("page 1 of 2")
        await run.desk.until(
            lambda: filled(run.host.screen) == [(1, 1), (1, 3), *waiting], "the first page"
        )
        before = bars(run.host.screen)
        for page in (2, 3):
            await run.go(f"page {page} of 2")
            await run.desk.until(
                lambda page=page: filled(run.host.screen) == [(1, 1), (page, 3), *waiting],
                f"page {page}",
            )
            assert bars(run.host.screen) == before
        await run.go("checked 2")
        await run.desk.until(
            lambda: filled(run.host.screen) == [(1, 1), (1, 1), (0, None), *waiting[1:]],
            "the next PDF",
        )
        assert not set(bars(run.host.screen)) & set(before)


@on_the_desk
async def test_the_bars_are_made_anew_when_more_than_a_page_changes(tmp_path: Path) -> None:
    async with open_press(a_backup(tmp_path), job=paged(4, 3)) as run:
        await run.start()
        await run.go("page 2 of 1")
        await run.desk.until(lambda: filled(run.host.screen)[0] == (2, 4), "two pages")
        await run.press("escape")
        await run.wait_to_see("Stopping")
        # What was read back so far is not kept, so no bar is on its way any more.
        await run.desk.until(lambda: filled(run.host.screen) == [(0, 1)] * 6, "empty bars")


# The other tasks that make PDFs


class HeldPrinting:
    """Reports of a run, which then waits for the test before it goes on to ``saves``."""

    def __init__(self, tells: Callable[[], None], saves: Callable[[Any], TaskExecutionResult]):
        self.tells, self.saves = tells, saves
        self.go_on = Event()

    def __call__(self, state: Any) -> TaskExecutionResult:
        self.tells()
        wait_for_the_test(self.go_on, "the run")
        return self.saves(state)


async def _sees_pages(desk: Desk, *looks: str) -> None:
    await desk.until(
        lambda: shows(desk.app.screen) == "pages" and pages(desk.app.screen) == [*looks],
        f"the pages {looks}",
    )


async def _sees_signs(desk: Desk, *names: str) -> None:
    await desk.until(
        lambda: shows(desk.app.screen) == "test" and signs(desk.app.screen) == sorted(names),
        f"the signs {names}",
    )


def _made(kind: str, count: int, *, checked: int) -> None:
    report_render_page(kind, count, count)
    if checked:
        report_checked_page(kind, checked, count)


@on_the_desk
async def test_an_update_shows_its_pages_and_no_test(tmp_path: Path) -> None:
    def tells() -> None:
        emit_phase(phase="prepare", label="Raw label")
        emit_phase(phase="render", label="Raw label")
        _made("main", 5, checked=3)

    run = HeldPrinting(tells, desk_add.update_saved_at_once)
    async with desk_add.open_add(desk_add.files_to_add(tmp_path), run=run) as desk:
        try:
            await desk.wait_to_see("Choose files  r")
            await desk.add("keys.txt")
            await desk.say_newest()
            await desk.last_look()
            await desk.press("enter")
            await _sees_pages(desk.desk, *["white"] * 3, *["grey"] * 2, *["dark"] * 2)
            assert "Update" in words(desk.host.screen, PageGrid)
        finally:
            run.go_on.set()
        await desk.wait_to_see("Update 03 is ready", "enter go")
        assert shows(desk.host.screen) == "piles"


@on_the_desk
async def test_an_update_with_new_sheets_keeps_every_place(tmp_path: Path) -> None:
    def tells() -> None:
        # The core counts no documents while it makes the update, but it counts the sheets.
        emit_phase(phase="prepare", label="Raw label")
        emit_phase(phase="render", label="Raw label")
        _made("main", 5, checked=5)
        _made("recovery", 2, checked=2)
        emit_phase(phase="validate", label="Raw label")
        emit_phase(phase="publish", label="Raw label")
        for phase in ("output", "generate", "render"):
            emit_phase(phase=phase, label="Raw label")
        _made("shard", 1, checked=1)
        emit_progress(
            phase="render",
            current=1,
            total=3,
            unit="documents",
            details={"kind": "shard_document"},
        )
        _made("shard", 1, checked=0)

    def saves(state: AddFilesTaskState) -> TaskExecutionResult:
        return desk_add.saved_without_sheets(state, drawn=3)

    run = HeldPrinting(tells, saves)
    snapshot = desk_add.backup_with_updates(sheets=(sheet(1), sheet(2)))
    async with desk_add.open_add(desk_add.files_to_add(tmp_path), snapshot, run=run) as desk:
        try:
            await desk.wait_to_see("Choose files  r")
            await desk.add("keys.txt")
            await desk.say_newest()
            await desk.press("tab", "tab", "right", "down", "right")
            await desk.wait_to_see("5 PDFs, 10 pages")
            await desk.last_look()
            await desk.press("enter")
            await _sees_pages(desk.desk, *["white"] * 8, "grey", "dark")
        finally:
            run.go_on.set()
        await desk.desk.until(lambda: desk.ending is not None, "the ending")


@on_the_desk
async def test_new_sheets_show_their_pages(tmp_path: Path) -> None:
    def tells() -> None:
        for phase in ("plan", "generate", "output", "render"):
            emit_phase(phase=phase, label="Raw label")
        _made("shard", 1, checked=1)
        emit_progress(
            phase="render",
            current=1,
            total=3,
            unit="documents",
            details={"kind": "shard_document"},
        )
        _made("shard", 1, checked=0)

    def saves(state: ReplaceRecoveryDocsTaskState) -> TaskExecutionResult:
        return desk_replace.shards_saved_at_once(state)

    run = HeldPrinting(tells, saves)
    async with desk_replace.open_replace(tmp_path, run=lambda state: run(state)) as desk:
        try:
            await desk.last_look()
            await desk.press("enter")
            await _sees_pages(desk.desk, "white", "grey", "dark")
        finally:
            run.go_on.set()
        await desk.wait_to_see("Your new shards are ready", "enter go")
        assert shows(desk.host.screen) == "piles"


@on_the_desk
async def test_a_kit_shows_its_pages_while_it_is_checked(tmp_path: Path) -> None:
    def tells() -> None:
        # Only the kit is checked in a stage of its own.
        for phase in ("prepare", "output", "render"):
            emit_phase(phase=phase, label="Raw label")
        report_render_page("kit", 5, 5)
        emit_phase(phase="verify", label="Raw label")
        report_checked_page("kit", 2, 5)

    def saves(state: PrintKitTaskState) -> TaskExecutionResult:
        return desk_kit.kit_saved_at_once(state)

    run = HeldPrinting(tells, saves)
    with mock.patch.object(ApprovedKit, "execute", lambda state: run(state)):
        async with desk_kit.open_kit(tmp_path) as kit:
            try:
                await kit.wait_to_see("1 PDF, 5 pages", "Review pages")
                await kit.last_look()
                await kit.press("enter")
                await _sees_pages(kit.desk, *["white"] * 2, *["grey"] * 3)
            finally:
                run.go_on.set()
            await kit.wait_to_see("Your kit is ready", "enter go")
            assert shows(kit.host.screen) == "piles"


@asynccontextmanager
async def _rebuilding(folder: Path, snapshot: OpenBackupSnapshot) -> AsyncIterator[RebuildDesk]:
    """Rebuild a backup, with a run that reports every step and a clock that stands still."""

    clock, sheets = HeldClock(), (1, 2, 3) if snapshot.sheets else ()
    async with open_rebuild(folder, snapshot, clock=clock) as desk:
        desk.host.animation_level = "none"
        documents = (
            *(DocumentPages(kind=kind, pages=count) for kind, count in PAGES.items()),
            *(DocumentPages(kind="sheet", pages=1, number=number) for number in sheets),
        )
        desk.run.prepare(documents, needed=2 if sheets else 0)
        await desk.say_newest()
        if not sheets:
            await desk.press("g")
        title = "Create this new backup?" if sheets else "Print the passphrase in the guide?"
        await desk.look(title)
        clock.now += 1
        await desk.click(f"Create {len(PAGES)} PDFs" if not sheets else "Create the PDFs")
        yield desk


@on_the_desk
async def test_a_rebuild_without_sheets_shows_its_pages_and_names_its_files(
    tmp_path: Path,
) -> None:
    async with _rebuilding(tmp_path, BARE) as desk:
        desk.run.go_on_to("page 4 of 1")
        await _sees_pages(desk.desk, *["white"] * 4, *["grey"] * 5, *["dark"] * 3)
        desk.run.go_on_to("testing")
        await _sees_signs(desk.desk)
        assert BARE.newest is not None
        # A long name is cut in this window, so only the beginning of each is looked for.
        names = [path.split("/")[-1][:8] for path, _ in BARE.newest.files]
        assert not any(name in words(desk.host.screen, KeyTestPicture) for name in names)
        desk.run.go_on_to("open")
        await _sees_signs(desk.desk, f"✓ {len(names)} files")
        assert all(name in words(desk.host.screen, KeyTestPicture) for name in names)


@on_the_desk
async def test_a_rebuild_with_new_sheets_keeps_to_the_piles(tmp_path: Path) -> None:
    # The sheets are not part of what was counted, so not every page has a place.
    async with _rebuilding(tmp_path, WITH_SHEETS) as desk:
        desk.run.go_on_to("page 4 of 1")
        await desk.wait_to_see("checking 9 pages")
        assert shows(desk.host.screen) == "piles"


@on_the_desk
async def test_a_rebuild_tests_its_new_sheets(tmp_path: Path) -> None:
    async with _rebuilding(tmp_path, WITH_SHEETS) as desk:
        desk.run.go_on_to("shard 1")
        await desk.desk.until(lambda: shows(desk.host.screen) == "test", "the test of the key")
        # The sheets are what is tested here, and not the passphrase that the run still has.
        assert "Passphrase" not in words(desk.host.screen, KeyTestPicture)
        await _sees_signs(desk.desk, "✓ Shard 1")
        picture = desk.host.screen.query_one(KeyTestPicture)
        assert picture.facts.parts == ("read", "awaited", "spare")


@on_the_desk
async def test_a_rebuild_whose_new_sheet_can_not_be_read_shows_where_it_failed(
    tmp_path: Path,
) -> None:
    async with _rebuilding(tmp_path, WITH_SHEETS) as desk:
        desk.run.go_on_to("shard 1")
        await _sees_signs(desk.desk, "✓ Shard 1")
        desk.run.error = ValueError("this shard can't be read")
        await desk.end("Your new backup was not made")
        await _sees_signs(desk.desk, "✓ Shard 1")
        assert "Passphrase" not in words(desk.host.screen, KeyTestPicture)
        assert "red" in lines(desk.host.screen)


# Every window


@pytest.mark.parametrize("size", SIZES, ids=lambda size: f"{size[0]}x{size[1]}")
@on_the_desk
async def test_nothing_is_cut_off_in_any_window(tmp_path: Path, size: tuple[int, int]) -> None:
    many = [(f"file-{number:02}.pdf", 900 + number) for number in range(40)]
    job = paged(23, 8, sheets=5, tested=lambda: many)
    async with open_press(a_backup(tmp_path), job=job, size=size) as run:
        await run.start()
        await run.go("page 1 of 2")
        await run.wait_for_pages(*["white"] * 24, *["grey"] * 7, *["dark"] * 6)
        assert len({place[2:4] for place in places(run.host.screen)}) == 1
        titles = words(run.host.screen, PageGrid)
        for name in ("✓ Backup", "Guide", "Inventory", *(f"Shard {n}" for n in range(1, 6))):
            assert name in titles.replace("Recovery guide", "Guide"), name
        await _is_inside(run, PageGrid)

        await run.go("open")
        await run.wait_for("test")
        await run.desk.until(lambda: "✓ 40 files" in run.signs, "the files")
        shown = words(run.host.screen, KeyTestPicture)
        assert "Key" in shown
        assert "file-00.pdf" in shown
        assert "file-39.pdf" in shown or " more" in shown
        await _is_inside(run, KeyTestPicture)


async def _is_inside(run: PressedRun, picture: Any) -> None:
    left = run.host.screen.query(".left").first().content_region
    region = run.host.screen.query_one(picture).region
    assert left.contains_region(region)


@on_the_desk
async def test_a_window_that_changes_its_size_keeps_the_pages(tmp_path: Path) -> None:
    async with open_press(a_backup(tmp_path)) as run:
        await run.start()
        await run.go("page 1 of 1")
        looks = ("white", *["grey"] * 2, *DARK[3:])
        await run.wait_for_pages(*looks)
        for width, height in reversed(SIZES):
            await run.desk.resize(width, height)
            await run.wait_for_pages(*looks)


@on_the_desk
async def test_nothing_can_be_pressed_in_the_pictures(tmp_path: Path) -> None:
    async with open_press(a_backup(tmp_path)) as run:
        await run.start()
        await run.go("key")
        await run.wait_for("test")
        await run.press("tab", "enter", "space")
        await run.desk.settle()
        assert not run.host.screen.query(Answer)
        assert run.footer == ["stop"]
        assert run.signs == sorted(PASSED)
