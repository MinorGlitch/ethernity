"""Test all the new PDFs: the backup is opened with them, one test at a time."""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.recovery_check import (
    GeneratedRecoveryCheckRequest,
    GeneratedRecoveryPassphraseRefused,
    GeneratedRecoveryPassphraseRequired,
)
from tests.support.desk_backup import on_the_desk
from tests.support.desk_check import OTHER_BACKUP, Check, closed, open_check, saved_pdfs
from tests.support.desk_dialogs import some_records
from tests.support.desk_run import PASSPHRASE, held_backup, open_run

_WITHOUT_SHEETS = GeneratedRecoveryCheckRequest(documents=())


@pytest.fixture
def check() -> Iterator[Check]:
    with Check.in_place_of_the_real_one() as stand_in:
        yield stand_in


@on_the_desk
async def test_it_asks_what_to_test_and_starts_nothing_by_itself(check: Check) -> None:
    async with open_check() as dialog:
        await dialog.wait_to_see("What do you want to test?", "A printed page or a sheet")
        assert dialog.keys == "↑↓ choose enter test esc close"
        await dialog.press("escape")
        assert await dialog.answer() is False
        assert not check.requests


@on_the_desk
async def test_the_saved_pdfs_open_the_backup() -> None:
    async with open_check(lambda: saved_pdfs(sheets=2)) as dialog:
        await dialog.test_the_pdfs()
        await dialog.wait_to_see("The PDFs open the backup", "with 2 recovery sheets")
        await dialog.press("escape")
        assert await dialog.answer() is True


@on_the_desk
async def test_with_too_few_sheets_it_says_how_many_it_takes() -> None:
    async with open_check(lambda: saved_pdfs(sheets=1)) as dialog:
        await dialog.test_the_pdfs()
        await dialog.wait_to_see("The test failed", "It takes 2 recovery sheets")
        assert not dialog.sees("shard")
        assert dialog.keys == "↑↓ choose enter test e show the error esc close"
        await dialog.press("e")
        await dialog.wait_to_see("What the error says", "need at least 2 shard(s)")
        await dialog.press("escape")
        await dialog.wait_until_gone("What the error says")
        await dialog.press("escape")
        assert await dialog.answer() is False


@on_the_desk
async def test_one_test_runs_at_a_time(check: Check) -> None:
    check.error = ValueError("A page is missing.")
    async with open_check() as dialog:
        await dialog.test_the_pdfs()
        await dialog.wait_to_see("The test failed")
        check.answer.clear()
        await dialog.press("enter", "enter", "enter")
        await dialog.wait_to_see("Testing the PDFs")
        await dialog.desk.until(lambda: len(check.requests) == 2, "the second test")
        check.error = None
        check.answer.set()
        await dialog.wait_to_see("The PDFs open the backup")
        assert len(check.requests) == 2


@on_the_desk
async def test_escape_stops_the_test_and_closes_when_it_has_ended(check: Check) -> None:
    check.answer.clear()
    async with open_check() as dialog:
        await dialog.test_the_pdfs()
        await dialog.desk.until(lambda: bool(check.requests), "the test")
        await dialog.press("escape")
        await dialog.wait_to_see("Stopping")
        await dialog.press("escape", "enter")
        assert not dialog.answers
        check.answer.set()
        assert await dialog.answer() is False
        assert check.ended.is_set()


@on_the_desk
async def test_a_typed_passphrase_is_used_and_shown_nowhere(check: Check) -> None:
    check.error = GeneratedRecoveryPassphraseRequired("Enter it")
    async with open_check(lambda: _WITHOUT_SHEETS) as dialog:
        await dialog.test_the_pdfs()
        await dialog.wait_to_see("The test needs the passphrase")
        check.error = ValueError(f"{PASSPHRASE} is wrong")
        check.answer.clear()
        await dialog.type_passphrase(PASSPHRASE)
        await dialog.desk.until(lambda: len(check.requests) == 2, "the second test")
        assert check.requests[-1].passphrase == PASSPHRASE
        workers = [f"{worker.name} {worker.description}" for worker in dialog.host.workers]
        assert "Test what was saved" in " ".join(workers)
        assert PASSPHRASE not in " ".join(workers)
        check.answer.set()
        await dialog.wait_to_see("The test failed", "can't be opened with these PDFs")
        assert not dialog.sees(PASSPHRASE)
        assert "show the error" not in dialog.keys
        assert not dialog.host.overheard


@on_the_desk
async def test_a_typed_passphrase_is_kept_when_something_else_failed(check: Check) -> None:
    check.error = GeneratedRecoveryPassphraseRequired("Enter it")
    async with open_check(lambda: _WITHOUT_SHEETS) as dialog:
        await dialog.test_the_pdfs()
        await dialog.wait_to_see("The test needs the passphrase")
        check.error = OSError("The drive is gone")
        await dialog.type_passphrase(PASSPHRASE)
        await dialog.wait_to_see("The test failed")
        check.error = None
        await dialog.press("enter")
        await dialog.wait_to_see("The PDFs open the backup")
        assert [request.passphrase for request in check.requests] == [None, PASSPHRASE, PASSPHRASE]


@on_the_desk
async def test_a_wrong_passphrase_is_forgotten_and_asked_for_again(check: Check) -> None:
    check.error = GeneratedRecoveryPassphraseRequired("Enter it")
    async with open_check(lambda: _WITHOUT_SHEETS) as dialog:
        await dialog.test_the_pdfs()
        await dialog.wait_to_see("The test needs the passphrase")
        check.error = GeneratedRecoveryPassphraseRefused("decryption failed")
        await dialog.type_passphrase("plum orbit")
        await dialog.wait_to_see("This passphrase doesn't open the backup")
        assert dialog.keys == "enter type the passphrase esc back"
        check.error = None
        await dialog.press("escape")
        await dialog.test_the_pdfs()
        await dialog.wait_to_see("The PDFs open the backup")
        assert check.requests[-1].passphrase is None


@on_the_desk
async def test_the_question_for_the_passphrase_can_be_left_and_asked_again(check: Check) -> None:
    check.error = GeneratedRecoveryPassphraseRequired("Enter it")
    async with open_check(lambda: _WITHOUT_SHEETS) as dialog:
        await dialog.test_the_pdfs()
        await dialog.wait_to_see("The test needs the passphrase")
        await dialog.press("enter")
        await dialog.wait_to_see("The passphrase of this backup")
        await dialog.press("escape")
        await dialog.wait_until_gone("The passphrase of this backup")
        assert len(check.requests) == 1
        check.error = None
        await dialog.type_passphrase(PASSPHRASE)
        await dialog.wait_to_see("The PDFs open the backup")


@pytest.mark.parametrize("quoted", [r"plum\u3000orbit\tcandle", "plum orbit candle"])
@on_the_desk
async def test_a_passphrase_is_noticed_also_when_the_error_spells_it_another_way(
    check: Check, quoted: str
) -> None:
    check.error = ValueError(f"{quoted} is wrong")
    request = replace(_WITHOUT_SHEETS, passphrase="plum\u3000orbit\tcandle")
    async with open_check(lambda: request) as dialog:
        await dialog.test_the_pdfs()
        await dialog.wait_to_see("The test failed", "can't be opened with these PDFs")
        assert "show the error" not in dialog.keys
        assert not dialog.sees("orbit")


@on_the_desk
async def test_refused_values_are_never_repeated(check: Check) -> None:
    with pytest.raises(ValueError) as refused:
        BackupTaskState.model_validate({"shard_count": "something typed"})
    check.error = refused.value
    async with open_check() as dialog:
        await dialog.test_the_pdfs()
        await dialog.wait_to_see("The test failed")
        assert "show the error" not in dialog.keys
        assert not dialog.sees("something typed")


@on_the_desk
async def test_an_unexpected_error_fails_the_test_and_not_the_app(check: Check) -> None:
    check.error = EOFError(f"after {PASSPHRASE}")
    async with open_check() as dialog:
        await dialog.test_the_pdfs()
        await dialog.wait_to_see("The test failed", "can't be opened with these PDFs")
        assert "show the error" not in dialog.keys
        assert not dialog.sees(PASSPHRASE)
        await dialog.press("escape")
        assert await dialog.answer() is False


@on_the_desk
async def test_when_the_access_to_the_pdfs_is_lost_it_asks_for_the_drive(tmp_path: Path) -> None:
    drive = tmp_path / "drive"
    drive.mkdir()
    request = GeneratedRecoveryCheckRequest((shutil.copy(OTHER_BACKUP, drive / "backup.pdf"),))
    async with open_check(lambda: request) as dialog:
        await dialog.test_the_pdfs()
        await dialog.wait_to_see("The test needs the passphrase")
        with closed(drive):
            await dialog.type_passphrase(PASSPHRASE)
            await dialog.wait_to_see("The test failed", "backup.pdf can't be read any more")
            assert dialog.sees("Is the drive still connected?")
            assert not dialog.sees(PASSPHRASE)


@on_the_desk
async def test_the_result_opens_it_and_gets_a_tick_when_a_test_passed(
    tmp_path: Path, check: Check
) -> None:
    async with open_run(held_backup(some_records(tmp_path), passphrase=PASSPHRASE)) as run:
        await run.finish("Your backup is ready")
        assert run.host.result is not None
        assert run.ticks == []
        await run.press("t")
        await run.wait_to_see("What do you want to test?")
        await run.press("down", "enter")
        await run.wait_to_see("The PDFs open the backup")
        assert not run.sees(PASSPHRASE)
        (request,) = check.requests
        assert request.documents == run.host.result.recovery_check_paths
        await run.press("escape")
        await run.desk.until(lambda: len(run.ticks) == 1, "the tick")
