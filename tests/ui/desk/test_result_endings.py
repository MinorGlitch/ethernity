"""Every ending of a run: what it says, what it offers, and what it says about the papers."""

from __future__ import annotations

import errno
import os
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from ethernity.tasks.endings import StoryButton, StoryStep, StoryText
from ethernity.tasks.models import TaskExecutionResult
from ethernity.workflows.shared import issue_codes
from tests.support.desk import on_the_desk, some_records
from tests.support.runs import PASSPHRASE, OpenRun, backup_job, held_backup, open_run
from tests.support.samples import SMALLEST_WINDOW, USUAL_WINDOW, in_windows

_SMALLER_CODES = {
    "code": issue_codes.BACKUP_QR_CHUNK_SIZE_REDUCED,
    "message": "Raw words of the core",
    "details": {"requested_chunk_size": 1024, "effective_chunk_size": 744},
}


def _uncounted(result: TaskExecutionResult) -> TaskExecutionResult:
    first, *others = result.documents
    documents = (type(first)(first.path, first.kind, None), *others)
    return result.model_copy(update={"documents": documents})


def _one_gone(result: TaskExecutionResult) -> TaskExecutionResult:
    result.output_paths[-1].unlink()
    return result.model_copy(update={"documents": result.documents[:-1]})


def _all_gone(result: TaskExecutionResult) -> TaskExecutionResult:
    shutil.rmtree(result.output_paths[0].parent)
    return result.model_copy(update={"documents": ()})


def _drive_gone(result: TaskExecutionResult) -> TaskExecutionResult:
    shutil.rmtree(result.output_paths[0].parent.parent)
    return result.model_copy(update={"documents": ()})


def _not_confirmed(result: TaskExecutionResult) -> TaskExecutionResult:
    raise OSError(errno.EIO, "the disk did not answer")


def _nothing_told(result: TaskExecutionResult) -> None:
    return None


class Ending(NamedTuple):
    kind: str
    # Where the run fails, if it does, and what it does once the PDFs are in place.
    fails_at: str | None
    afterwards: Callable[[TaskExecutionResult], Any] | None
    words: tuple[str, ...]
    buttons: tuple[str, ...]
    keys: tuple[str, ...]
    # A PDF may be gone, so no paper has a tick.
    maybe_gone: bool = False


_READY = ("Your backup is ready", "all checked", "Fingerprint", "Open and print at 100% size")
_NO_SECOND_RUN = "Another run would make a second backup."
_FOLDER, _ERROR = "open the folder", "show the error"

_ENDINGS = (
    Ending("done", None, None, _READY, ("Open the PDFs",), (_FOLDER, "home")),
    Ending(
        "done_with_notes",
        None,
        None,
        (*_READY, "1 thing to know", "QR codes hold less than you asked for", "744 bytes"),
        ("Open the PDFs",),
        (_FOLDER, "home"),
    ),
    Ending("done_uncounted", None, _uncounted, _READY, ("Open the PDFs",), (_FOLDER, "home")),
    Ending(
        "partly_done",
        None,
        _one_gone,
        ("Your backup is not complete", "drawn 6.pdf is missing.", _NO_SECOND_RUN),
        ("Open the folder", "Back to the files"),
        (_FOLDER, "back"),
        maybe_gone=True,
    ),
    Ending(
        "save_unknown",
        None,
        _drive_gone,
        ("Your PDFs may be there", "This folder can't be reached.", _NO_SECOND_RUN),
        ("Open the folder", "Back to the files"),
        (_FOLDER, "back"),
        maybe_gone=True,
    ),
    Ending(
        "saved_not_found",
        None,
        _all_gone,
        ("Your PDFs are not where they were saved", "gone or empty", _NO_SECOND_RUN),
        ("Back to the files",),
        ("back",),
        maybe_gone=True,
    ),
    Ending(
        "failed_before_saving",
        "begin 2",
        None,
        ("Your backup was not made", "at PDF 2 of 6", "The disk is full.", "Nothing was saved"),
        ("Choose another folder", "Try again"),
        (_ERROR, "back"),
    ),
    Ending(
        "failed_while_saving",
        "end",
        None,
        ("Your backup was not made", "It failed at 'Save'", "The disk is full.", "all or none"),
        ("Choose another folder", "Try again"),
        (_ERROR, "back"),
    ),
    Ending(
        "saved_not_confirmed",
        None,
        _not_confirmed,
        ("Your PDFs are there, but the save", "It failed at 'Save'", _NO_SECOND_RUN),
        ("Open the folder", "Back to the files"),
        (_FOLDER, _ERROR, "back"),
    ),
    Ending(
        "no_usable_result",
        None,
        _nothing_told,
        ("Your PDFs are there, but the save", _NO_SECOND_RUN),
        ("Open the folder", "Back to the files"),
        (_FOLDER, _ERROR, "back"),
    ),
)


@pytest.mark.parametrize("ending", _ENDINGS, ids=lambda ending: ending.kind)
@on_the_desk
async def test_an_ending_says_why_and_offers_a_way_on(tmp_path: Path, ending: Ending) -> None:
    async with open_run(held_backup(some_records(tmp_path))) as run:
        if ending.kind == "done_with_notes":
            run.run.warnings.append(_SMALLER_CODES)
        if ending.afterwards is not None:
            run.run.afterwards = ending.afterwards
        await run.start()
        if ending.fails_at is not None:
            await run.go_before(ending.fails_at)
            run.run.error = OSError(errno.ENOSPC, "No space left on device")
        await run.go_to_the_end()

        assert run.ending is not None
        assert run.ending.kind == ending.kind
        if ending.maybe_gone:
            assert run.papers == ["inked"] * 6
        # The buttons are there one refresh before the panel has its words.
        await run.desk.until(lambda: run.says(*ending.words), "the words of the ending")
        assert run.buttons == list(ending.buttons)
        assert run.sees("Try again") == ("Try again" in ending.buttons)
        keys = [
            key for key in run.footer if key not in ("up", "down", "go", "read on", "read back")
        ]
        assert keys == [*ending.keys, "help"]


@on_the_desk
async def test_a_stopped_run_says_how_far_it_was(tmp_path: Path) -> None:
    async with open_run(held_backup(some_records(tmp_path))) as run:
        await run.start()
        await run.go_on_to("begin 3", "Inventory, preparing")
        await run.press("escape")
        await run.wait_to_see("Stopping")
        await run.go_to_the_end()
        await run.desk.until(
            lambda: run.says("Stopped", "after 2 of 6 PDFs", "Nothing was saved"),
            "the words of the ending",
        )
        assert run.buttons == ["Back to the files", "Start again"]
        assert run.papers == ["unsaved", "unsaved", *["unmade"] * 4]


@on_the_desk
async def test_success_shows_the_real_totals_the_folder_and_the_fingerprint(
    tmp_path: Path,
) -> None:
    async with open_run(held_backup(some_records(tmp_path))) as run:
        await run.finish("Your backup is ready")
        result = run.host.result
        assert result is not None
        pages = sum(document.pages or 0 for document in result.documents)
        # The parts of the panel come one by one, and the title can be the first.
        await run.desk.until(
            lambda: run.says(f"6 PDFs, {pages} pages, all checked", "backup-0123456789abcdef"),
            "the totals and the folder",
        )
        await run.wait_to_see(
            "5ad0 7c13 e96b 4f22 88c1 d0b7 f3a6 915e", "4c7b e219 0ad8 6f35 b1e4 7092 cd58 a3f6"
        )
        await run.desk.until(lambda: run.papers == ["checked"] * 6, "the papers")


_FAR_AWAY = Path(
    "/visual-fixtures/family-records/long-archive-name-for-responsive-layout-testing"
    "/backup-0123456789abcdef"
)


@in_windows(SMALLEST_WINDOW, USUAL_WINDOW)
@on_the_desk
async def test_all_that_comes_next_is_in_view_also_with_a_long_folder(
    tmp_path: Path, size: tuple[int, int]
) -> None:
    ends = {"folder": _FAR_AWAY}
    state = held_backup(some_records(tmp_path))
    async with open_run(state, size=size, job=lambda state: backup_job(state, ends=ends)) as run:
        await run.finish("Your backup is ready", f"backup-0123456789abcdef{os.sep}")
        assert run.place_lines(f"{os.sep}visual") == [
            f"{os.sep}visual-fixtures{os.sep}family-records{os.sep}",
            "long-archive-name-for-responsive-layout-",
            f"testing{os.sep}",
            f"backup-0123456789abcdef{os.sep}",
        ]
        assert run.sees("Open and print at 100% size", "Test a printed page")
        assert run.sees("Scan a page or a shard, pick the scan")
        assert run.sees("Keep the shards in different places", "With people or in places")
        assert run.sees("4c7b e219 0ad8 6f35 b1e4 7092 cd58 a3f6")


@on_the_desk
async def test_a_scroll_bar_stands_beside_the_keys_of_the_steps(tmp_path: Path) -> None:
    steps = tuple(StoryStep(f"Thing {number}", "To do", act="open_pdfs") for number in range(9))
    state = held_backup(some_records(tmp_path))
    async with open_run(
        state, size=SMALLEST_WINDOW, job=lambda state: backup_job(state, ends={"steps": steps})
    ) as run:
        await run.finish("Your backup is ready", "Thing 0")
        assert not run.sees("Thing 8")
        assert run.covered_by_a_scroll_bar == []


@on_the_desk
async def test_a_result_with_things_to_do_also_shows_its_hint(tmp_path: Path) -> None:
    ends = {"hint": "Older versions stay on the first pages."}
    state = held_backup(some_records(tmp_path))
    async with open_run(state, job=lambda state: backup_job(state, ends=ends)) as run:
        await run.finish("Your backup is ready", "Open and print at 100% size")
        assert run.sees("Older versions stay on the first pages.")


@on_the_desk
async def test_the_keys_say_how_the_rest_of_a_full_result_is_reached(tmp_path: Path) -> None:
    ends = {"hint": "Older versions stay on the first pages.", "folder": _FAR_AWAY}
    state = held_backup(some_records(tmp_path))
    async with open_run(
        state, size=SMALLEST_WINDOW, job=lambda state: backup_job(state, ends=ends)
    ) as run:
        await run.finish("Your backup is ready", "Older versions stay on the first pages.")
        await run.wait_to_see("pgdn read on")
        assert not run.sees("Keep the shards in different places")
        assert not run.sees("pgup")
        while run.sees("pgdn read on"):
            await run.press("pagedown")
            await run.desk.settle()
        assert run.sees("Keep the shards in different places", "pgup read back", "enter go")
        while run.sees("pgup read back"):
            await run.press("pageup")
            await run.desk.settle()
        assert run.sees("Your backup is ready", "pgdn read on")
        assert not run.sees("Keep the shards in different places")


@on_the_desk
async def test_the_whole_pdf_that_failed_is_marked(tmp_path: Path) -> None:
    async with open_run(held_backup(some_records(tmp_path))) as run:
        await run.start()
        await run.go_on_to("drawn 2", "Recovery guide, checking")
        run.run.error = LookupError("no page is named")
        await run.go_to_the_end()
        assert run.papers == ["unsaved", "failed", *["unmade"] * 4]


@on_the_desk
async def test_e_shows_the_error_itself_without_the_passphrase(tmp_path: Path) -> None:
    async with open_run(held_backup(some_records(tmp_path), passphrase=PASSPHRASE)) as run:
        await run.start()
        await run.go_on_to("begin 1", "Backup PDF, preparing")
        run.run.error = OSError(errno.ENOSPC, "No [space] left")
        await run.go_to_the_end()
        await run.press("e")
        await run.wait_to_see("What the error says", "No [space] left")
        assert not run.sees(PASSPHRASE)
        await run.press("escape")
        await run.wait_until_gone("What the error says")
        assert run.sees("Your backup was not made")


def _half(result: TaskExecutionResult) -> TaskExecutionResult:
    return result.model_copy(update={"status": "partially_succeeded"})


@on_the_desk
async def test_a_half_done_run_shows_each_part_and_the_error_of_the_one_that_failed(
    tmp_path: Path,
) -> None:
    ends = {
        "title": "Update 03 is saved,",
        "sentence": "but its new shards were not made",
        "outcomes": (
            StoryText("Update 03", "2 PDFs, 7 pages", state="done"),
            StoryText("3 new shards", "not made", state="failed"),
        ),
        "error": "Not created: No [space] left\non the disk",
        "buttons": (StoryButton("only_sheets", "Make only the shards"),),
        "first_button": "only_sheets",
        "hint": "Don't add the files again.\ne shows the error itself",
    }
    state = held_backup(some_records(tmp_path))
    async with open_run(state, job=lambda state: backup_job(state, ends=ends)) as run:
        run.run.afterwards = _half
        await run.start()
        await run.go_to_the_end()
        await run.wait_to_see("3 new shards", "Don't add the files again.")
        made, not_made = run.place_lines("\u2713 Update 03")
        assert made.split() == ["\u2713", "Update", "03", "2", "PDFs,", "7", "pages"]
        assert not_made.split() == ["\u00d7", "3", "new", "shards", "not", "made"]
        assert len(made) == len(not_made)
        assert run.place_lines("Don't add") == [
            "Don't add the files again.",
            "e shows the error itself",
        ]
        await run.wait_to_see("e show the error", "esc home")
        await run.press("e")
        await run.wait_to_see("What the error says", "No [space] left", "on the disk")


@on_the_desk
async def test_a_good_result_can_ask_for_care(tmp_path: Path) -> None:
    ends = {"title": "Your files are back, not verified", "careful": True}
    state = held_backup(some_records(tmp_path))
    async with open_run(state, job=lambda state: backup_job(state, ends=ends)) as run:
        await run.finish("! Your files are back, not verified")
        assert not run.sees("\u2713 Your files")


async def _fail(run: OpenRun) -> None:
    await run.go_before("begin 1")
    run.run.error = LookupError("something")
    await run.go_to_the_end()


@on_the_desk
async def test_try_again_makes_one_more_run_of_the_same_backup(tmp_path: Path) -> None:
    async with open_run(held_backup(some_records(tmp_path))) as run:
        await run.start()
        await _fail(run)
        run.run.error = None
        await run.desk.press_at_once("enter", "enter")
        await run.desk.until(lambda: len(run.run.states) == 2, "another run")
        await run.go_to_the_end()
        await run.wait_to_see("Your backup is ready")
        assert len(run.run.states) == 2
        assert len(run.host.controls) == 2
        assert [path.name for path in (tmp_path / "paper").iterdir()] == ["backup-0123456789abcdef"]


@on_the_desk
async def test_a_second_run_starts_without_anything_of_the_first(tmp_path: Path) -> None:
    async with open_run(held_backup(some_records(tmp_path))) as run:
        await run.start()
        await run.go_on_to("begin 3", "Inventory, preparing")
        await run.press("escape")
        await run.go_to_the_end()
        run.run.hold()
        await run.press("down", "enter")
        await run.wait_to_see("Making your backup")
        assert not run.sees("Stopped")
        await run.go_on_to("begin 1", "Backup PDF, preparing")
        assert run.number == ["0"]
        assert run.papers == ["preparing", *["empty"] * 5]
        assert run.footer == ["stop"]
