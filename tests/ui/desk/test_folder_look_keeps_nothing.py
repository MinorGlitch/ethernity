"""A look at the folder to save in holds the task, so the panel must not keep it when it ends."""

import gc
from pathlib import Path

import pytest

from ethernity.app.desk.opening.backup_snapshot import BackupSource
from ethernity.extensions.recovery import ChainRecoveryResult
from ethernity.jobs.shared.recovery.source_assessment import RecoveryTaskState
from tests.support.backups import PASSPHRASE, small_backup, write_scans
from tests.support.desk import on_the_desk
from tests.support.opened_backup import open_backup


def _kept() -> tuple[int, int]:
    """How many tasks with the passphrase are alive, and how many decrypted backups."""

    gc.collect()
    alive = gc.get_objects()
    tasks = [
        task
        for task in alive
        if isinstance(task, RecoveryTaskState) and task.passphrase == PASSPHRASE
    ]
    return len(tasks), sum(1 for found in alive if type(found) is ChainRecoveryResult)


@pytest.mark.parametrize("goes_on", [False, True], ids=["same task", "another task"])
@pytest.mark.parametrize("task", ["restore", "rebuild"])
@on_the_desk
async def test_nothing_of_a_backup_stays_when_another_one_is_opened(
    task: str, goes_on: bool, tmp_path: Path
) -> None:
    """In another task no look of the first one takes the place of its last."""

    pages = write_scans(tmp_path / "will", page=small_backup().original.signed)
    write_scans(tmp_path / "other", page=small_backup(seed=b"o" * 32).original.signed)

    async with open_backup(tmp_path, task=task, source=BackupSource("folder", (pages,))) as opened:
        await opened.wait_to_see("signed, locked")
        await opened.type_passphrase()
        await opened.wait_to_see("signed, unlocked")
        await opened.nothing_at_work()
        assert _kept()[0] > 0
        if goes_on:
            await opened.go_to("3", "replace_recovery_docs")

        await opened.open("other")
        await opened.wait_to_see("signed, locked")
        await opened.nothing_at_work()

        assert _kept() == (0, 0)
