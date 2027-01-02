"""A look at the folder to save in holds the task, so the panel must not keep it when it ends."""

import gc
import weakref
from pathlib import Path

import pytest

from ethernity.app.desk.opening.backup_snapshot import BackupSource, OpenTask
from ethernity.extensions.recovery import ChainRecoveryResult
from ethernity.jobs.shared.recovery.session import RecoverySession
from tests.support.backups import PASSPHRASE, small_backup, write_scans
from tests.support.opened_backup import open_backup


@pytest.mark.parametrize(
    "task,goes_on",
    [
        pytest.param("restore", True, marks=pytest.mark.portability),
        ("restore", False),
        ("rebuild", True),
        ("rebuild", False),
    ],
)
async def test_opening_another_backup_releases_the_previous_inputs_and_recovery(
    task: OpenTask, goes_on: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In another task no look of the first one takes the place of its last."""

    recovered: list[weakref.ReferenceType[ChainRecoveryResult]] = []
    recover = RecoverySession.recover_chain

    def observe(session, plan, *, debug=False):
        result = recover(session, plan, debug=debug)
        recovered.append(weakref.ref(result))
        return result

    monkeypatch.setattr(RecoverySession, "recover_chain", observe)
    pages = write_scans(tmp_path / "will", page=small_backup().original.signed)
    write_scans(tmp_path / "other", page=small_backup(seed=b"o" * 32).original.signed)

    async with open_backup(tmp_path, task=task, source=BackupSource("folder", (pages,))) as opened:
        await opened.wait_to_see("signed, locked")
        await opened.type_passphrase()
        await opened.wait_to_see("signed, unlocked")
        await opened.nothing_at_work()
        request = opened.tasks.for_open_backup(task)
        assert request.inputs.passphrase == PASSPHRASE
        inputs = weakref.ref(request.inputs)
        session = weakref.ref(request.recovery_session)
        assert recovered and recovered[-1]() is not None
        if goes_on:
            await opened.go_to("3", "replace_recovery_docs")

        await opened.open("other")
        await opened.wait_to_see("signed, locked")
        await opened.nothing_at_work()

        assert opened.host.opened_backup.passphrase is None
        assert request.inputs.passphrase is None
        gc.collect()
        assert inputs() is None and session() is None
        assert all(result() is None for result in recovered)
