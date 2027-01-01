"""When progress and the worker disagree, a picture must never imply success."""

from __future__ import annotations

import errno
from collections.abc import AsyncIterator
from pathlib import Path
from threading import Event, get_ident

import pytest

from ethernity.app.desk.backup_edits import BackupEdits
from ethernity.app.desk.pictures.press import KeyTestPicture, PageGrid, Press
from ethernity.app.desk.printing.page_plan import DocumentPages
from ethernity.app.desk.screens.run import RunScreen
from ethernity.jobs.backup.request import BackupRequest
from ethernity.render.errors import RenderValidationError
from tests.support.desk import some_records
from tests.support.runs import HeldRun, OpenRun, backup_job, held_backup
from tests.support.samples import USUAL_WINDOW
from tests.support.waiting import wait_for_the_test


@pytest.fixture
def backup(tmp_path: Path) -> BackupRequest:
    return held_backup(some_records(tmp_path))


@pytest.fixture
async def run(backup: BackupRequest) -> AsyncIterator[OpenRun]:
    job = backup_job(backup)
    worker = HeldRun()
    worker.prepare(
        job.plan.documents, needed=job.needed, loaded=(("letter.txt", 1200), ("deed.pdf", 3000))
    )
    async with OpenRun.show(backup, job, USUAL_WINDOW, worker) as opened:
        await opened.start()
        yield opened


async def test_an_extra_sheet_must_be_drawn_before_the_key_test(backup: BackupRequest) -> None:
    actual = backup_job(backup)
    draw = actual.draw
    assert draw is not None
    ready = Event()

    def delayed(document: DocumentPages):
        if document.kind == "sheet" and document.number == 3:
            wait_for_the_test(ready, "the third sheet")
        return draw(document)

    assert BackupEdits().set_sheet_count(backup, 2) is None
    job = backup_job(backup, draw=delayed)
    worker = HeldRun()
    worker.prepare(actual.plan.documents, needed=actual.needed)
    async with OpenRun.show(backup, job, USUAL_WINDOW, worker) as opened:
        try:
            await opened.start()
            await opened.go_before("shard 2")
            screen = opened.host.screen
            assert isinstance(screen, RunScreen)
            await opened.desk.until(lambda: screen.progress.testing, "the key test")
            assert not screen.has_class("-pressing")
        finally:
            ready.set()
        # The PDF grid also ticks the shards. Only the key test shows the Key label.
        await opened.wait_to_see("Key", "✓ Shard 1", "Shard 3")
        assert not opened.sees("✓ Shard 2")


async def test_a_late_file_list_does_not_block_verification(backup: BackupRequest) -> None:
    release = Event()
    asked_in = []

    def slow() -> list[tuple[str, int]]:
        asked_in.append(get_ident())
        wait_for_the_test(release, "the file list")
        return [("deed.pdf", 3000), ("letter.txt", 1200)]

    job = backup_job(backup, tested=slow)
    worker = HeldRun()
    worker.prepare(job.plan.documents, needed=job.needed)
    async with OpenRun.show(backup, job, USUAL_WINDOW, worker) as opened:
        try:
            await opened.start()
            await opened.go_on_to("open", "✓ Backup")
            assert not opened.sees("deed.pdf")
        finally:
            release.set()
        await opened.wait_to_see("✓ 2 files", "deed.pdf")
        assert len(asked_in) == 1 and asked_in[0] != get_ident()


async def test_failed_verification_and_retry_start_with_no_false_ticks(run: OpenRun) -> None:
    run.host.animation_level = "full"
    screen = run.host.screen
    picture = screen.query_one(KeyTestPicture)
    await run.go_before("open")
    run.run.error = ValueError("these pages don't open it")
    await run.go_to_the_end()
    await run.wait_to_see("Your backup was not made")
    await run.desk.until(lambda: picture.facts.failed, "failed verification")
    run.clock.now += 3
    await run.wait_to_see("✓ Shard 2", "✓ Key")
    assert picture.facts.failed and not picture.facts.files
    assert not run.sees("✓ Backup") and not run.sees("deed.pdf")

    run.run.error = None
    run.run.hold()
    await run.click("Try again")
    await run.go_on_to("testing", "Do shards 1 and 2 open the backup?")
    await run.desk.until(lambda: not picture.facts.failed, "reset after failure")
    run.clock.now += 1
    await run.desk.until(lambda: picture.is_on_screen, "a fresh test")
    assert not picture.facts.key_is_back
    assert not run.sees("✓ Shard 1") and not run.sees("✓ Key")
    run.run.go_on_to("open")
    await run.desk.until(lambda: picture.facts.backup_is_open, "successful verification")
    assert not run.sees("✓ 2 files")
    run.clock.now += 3
    await run.wait_to_see("✓ 2 files", "deed.pdf", "letter.txt")
    assert run.desk.text.index("deed.pdf") < run.desk.text.index("letter.txt")
    await run.go_to_the_end()
    await run.wait_to_see("Your backup is ready")
    assert len(run.run.states) == 2
    run.clock.now += 6
    await run.desk.until(lambda: not screen.has_class("-pressing"), "checked PDFs")
    assert run.papers == ["checked"] * 6


async def test_failed_readback_never_marks_a_pdf_checked(run: OpenRun) -> None:
    await run.go_before("page 2 of 1")
    grid = run.host.screen.query_one(PageGrid)
    await run.desk.until(lambda: bool(grid.pdfs) and grid.pdfs[0].checked == 1, "one page read")
    run.run.error = RenderValidationError("Page 2 can't be read back")
    await run.go_to_the_end()
    await run.wait_to_see("Your backup was not made")
    assert run.papers == ["failed", *["unmade"] * 5]


async def test_a_late_animation_from_a_failed_save_cannot_finish_the_retry(run: OpenRun) -> None:
    await run.go_on_to("open", "✓ 2 files")
    await run.go_before("end")
    run.run.error = OSError(errno.ENOSPC, "No space left")
    await run.go_to_the_end()
    await run.wait_to_see("Your backup was not made", "It failed at 'Save'")
    assert run.ending is not None and run.ending.kind == "failed_while_saving"
    assert not run.host.screen.has_class("-pressing")
    assert run.papers == ["unsaved"] * 6
    assert run.buttons == ["Choose another folder", "Try again"]

    run.run.error = None
    run.run.hold()
    await run.click("Try again")
    await run.go_on_to("begin 1", "Backup PDF, preparing")
    run.host.screen.query_one(Press).post_message(Press.Through())
    await run.go_on_to("testing", "Do shards 1 and 2 open the backup?", "Key")
    assert not run.sees("✓ Shard 1") and not run.sees("✓ Shard 2")
    await run.go_on_to("shard 1", "✓ Shard 1")
    assert not run.sees("✓ Shard 2")


@pytest.mark.parametrize("point", ["page 1 of 1", "key", "open"])
async def test_stopping_does_not_leave_a_success_picture(run: OpenRun, point: str) -> None:
    run.run.go_on_to(point)
    screen = run.host.screen
    if point == "page 1 of 1":
        grid = screen.query_one(PageGrid)
        await run.desk.until(lambda: bool(grid.pdfs) and grid.pdfs[0].checked == 1, "readback")
    else:
        await run.wait_to_see("✓ Key" if point == "key" else "✓ 2 files")
    await run.press("escape")
    await run.wait_to_see("Stopping", "Nothing will be saved.")
    if point == "page 1 of 1":
        assert screen.query_one(PageGrid).pdfs[0].pile.state == "given up"
    await run.go_to_the_end()
    await run.wait_to_see("Stopped")
    assert not screen.has_class("-pressing")
    assert run.papers == (["unmade"] * 6 if point == "page 1 of 1" else ["unsaved"] * 6)
