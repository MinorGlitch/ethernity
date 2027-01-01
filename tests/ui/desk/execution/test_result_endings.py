"""Every ending of a run: what it says, what it offers, and what it says about the papers."""

from __future__ import annotations

import errno
import os
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from ethernity.app.desk.execution.endings import StoryStep
from ethernity.jobs.shared.backup_facts import BackupResult
from ethernity.jobs.shared.events import QrReduced
from tests.support.desk import some_records
from tests.support.runs import PASSPHRASE, backup_job, held_backup, open_run
from tests.support.samples import SMALLEST_WINDOW

_SMALLER_CODES = QrReduced(requested=1024, effective=744, encrypted_bytes=9000)


def _one_gone(result: BackupResult) -> BackupResult:
    result.shard_paths[-1].unlink()
    return result


def _all_gone(result: BackupResult) -> BackupResult:
    shutil.rmtree(result.output_paths[0].parent)
    return result


def _drive_gone(result: BackupResult) -> BackupResult:
    shutil.rmtree(result.output_paths[0].parent.parent)
    return result


def _not_confirmed(result: BackupResult) -> BackupResult:
    raise OSError(errno.EIO, "the disk did not answer")


def _nothing_told(result: BackupResult) -> None:
    return None


_READY = ("Your backup is ready", "all checked", "Fingerprint", "Open and print at 100% size")


async def test_the_result_shows_why_the_codes_are_smaller(tmp_path: Path) -> None:
    async with open_run(held_backup(some_records(tmp_path))) as run:
        run.run.warnings.append(_SMALLER_CODES)
        await run.start()
        await run.go_to_the_end()
        assert run.ending is not None and run.ending.kind == "done_with_notes"
        await run.desk.until(
            lambda: run.says(
                *_READY, "1 thing to know", "QR codes hold less than you asked for", "744 bytes"
            ),
            "the warning",
        )
        assert run.buttons == ["Open the PDFs"]


@pytest.mark.parametrize(
    "afterwards,kind,reason",
    [
        (_one_gone, "partly_done", "drawn 6.pdf is missing."),
        (_drive_gone, "save_unknown", "This folder can't be reached."),
        (_all_gone, "saved_not_found", "gone or empty"),
        (_not_confirmed, "saved_not_confirmed", "It failed at 'Save'"),
        (_nothing_told, "no_usable_result", "Your PDFs are there, but the save"),
    ],
)
async def test_uncertain_saves_never_offer_a_second_run(
    tmp_path: Path,
    afterwards: Callable[[BackupResult], BackupResult | None],
    kind: str,
    reason: str,
) -> None:
    async with open_run(held_backup(some_records(tmp_path))) as run:
        run.run.afterwards = afterwards
        await run.start()
        await run.go_to_the_end()
        assert run.ending is not None and run.ending.kind == kind
        await run.desk.until(
            lambda: run.says(reason, "Another run would make a second backup."), "the warning"
        )
        assert not run.sees("Try again")
        if kind in {"partly_done", "save_unknown", "saved_not_found"}:
            assert run.papers == ["inked"] * 6
        if kind == "saved_not_found":
            assert run.buttons == ["Back to the files"]
            assert "open the folder" not in run.footer
        else:
            assert run.buttons == ["Open the folder", "Back to the files"]
            assert "open the folder" in run.footer
        assert ("show the error" in run.footer) == (
            kind in {"saved_not_confirmed", "no_usable_result"}
        )


async def test_stopping_keeps_the_count_until_the_next_run(tmp_path: Path) -> None:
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

        run.run.hold()
        await run.press("down", "enter")
        await run.wait_to_see("Making your backup")
        assert not run.sees("Stopped")
        await run.go_on_to("begin 1", "Backup PDF, preparing")
        assert run.number == ["0"]
        assert run.papers == ["preparing", *["empty"] * 5]
        assert run.footer == ["stop"]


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
        assert run.says(*_READY)
        assert run.buttons == ["Open the PDFs"]
        assert run.footer == ["go", "open the folder", "home", "help"]
        assert not run.host.busy
        assert [path.name for path in (tmp_path / "paper").iterdir()] == ["backup-0123456789abcdef"]
        await run.press("escape")
        ending, act = await run.answer()
        assert ending.task_is_over
        assert (ending.kind, ending.result, act) == ("done", result, None)


_FAR_AWAY = Path(
    "/visual-fixtures/family-records/long-archive-name-for-responsive-layout-testing"
    "/backup-0123456789abcdef"
)


async def test_all_that_comes_next_is_in_view_also_with_a_long_folder(tmp_path: Path) -> None:
    ends = {"folder": _FAR_AWAY}
    state = held_backup(some_records(tmp_path))
    async with open_run(
        state, size=SMALLEST_WINDOW, job=lambda state: backup_job(state, ends=ends)
    ) as run:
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


async def test_a_scroll_bar_stands_beside_the_keys_of_the_steps(tmp_path: Path) -> None:
    steps = tuple(StoryStep(f"Thing {number}", "To do", act="open_pdfs") for number in range(9))
    state = held_backup(some_records(tmp_path))
    async with open_run(
        state, size=SMALLEST_WINDOW, job=lambda state: backup_job(state, ends={"steps": steps})
    ) as run:
        await run.finish("Your backup is ready", "Thing 0")
        assert not run.sees("Thing 8")
        assert run.covered_by_a_scroll_bar == []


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
        seen: set[str] = set()
        while run.sees("pgdn read on"):
            assert run.desk.text not in seen, "pagedown stopped making progress"
            seen.add(run.desk.text)
            await run.press("pagedown")
            await run.desk.settle()
        assert run.sees("Keep the shards in different places", "pgup read back", "enter go")
        seen.clear()
        while run.sees("pgup read back"):
            assert run.desk.text not in seen, "pageup stopped making progress"
            seen.add(run.desk.text)
            await run.press("pageup")
            await run.desk.settle()
        assert run.sees("Your backup is ready", "pgdn read on")
        assert not run.sees("Keep the shards in different places")


async def test_the_whole_pdf_that_failed_is_marked(tmp_path: Path) -> None:
    async with open_run(held_backup(some_records(tmp_path))) as run:
        await run.start()
        await run.go_on_to("drawn 2", "Recovery guide, checking")
        run.run.error = LookupError("no page is named")
        await run.go_to_the_end()
        assert run.papers == ["unsaved", "failed", *["unmade"] * 4]


async def test_e_shows_the_error_itself_without_the_passphrase(tmp_path: Path) -> None:
    async with open_run(held_backup(some_records(tmp_path), passphrase=PASSPHRASE)) as run:
        await run.start()
        await run.go_before("begin 2")
        run.run.error = OSError(errno.ENOSPC, "No [space] left")
        await run.go_to_the_end()
        assert run.ending is not None and run.ending.kind == "failed_before_saving"
        await run.desk.until(
            lambda: run.says("The disk is full.", "at PDF 2 of 6", "Nothing was saved"),
            "the disk warning",
        )
        assert run.buttons == ["Choose another folder", "Try again"]
        await run.press("e")
        await run.wait_to_see("What the error says", "No [space] left")
        assert not run.sees(PASSPHRASE)
        await run.press("escape")
        await run.wait_until_gone("What the error says")
        assert run.sees("Your backup was not made")


async def test_try_again_makes_one_more_run_of_the_same_backup(tmp_path: Path) -> None:
    async with open_run(held_backup(some_records(tmp_path))) as run:
        await run.start()
        await run.go_before("begin 1")
        run.run.error = LookupError("something")
        await run.go_to_the_end()
        run.run.error = None
        await run.desk.press_at_once("enter", "enter")
        await run.desk.until(lambda: len(run.run.states) == 2, "another run")
        await run.go_to_the_end()
        await run.wait_to_see("Your backup is ready")
        # A queued retry from the earlier failure must not repeat a successful save.
        run.host.screen.action_do("try_again")
        assert len(run.run.states) == 2
        assert len(run.host.controls) == 2
        assert [path.name for path in (tmp_path / "paper").iterdir()] == ["backup-0123456789abcdef"]
