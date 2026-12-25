"""Real terminal session whose staged write can be interrupted by shutdown signals."""

from __future__ import annotations

import sys
import time
from pathlib import Path

from ethernity.app import bootstrap
from ethernity.app.application import EthernityApp
from ethernity.app.execution import ReviewedTask
from ethernity.core.execution_control import begin_final_write
from ethernity.publication import (
    create_sibling_staging_dir,
    discard_staging_directory,
    promote_staged_directory,
)
from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.models import TaskExecutionResult
from ethernity.workflows.shared.events import emit_phase

DIRECTORY = Path(sys.argv[1])
PHASE = sys.argv[2]


class StagedBackup(BackupTaskState):
    def execute(self) -> TaskExecutionResult:
        final = DIRECTORY / "out" / "backup-test"
        staging = create_sibling_staging_dir(final)
        try:
            (staging / "sheet.pdf").write_text("recovery sheet", encoding="utf-8")
            if PHASE == "saving":
                begin_final_write()
            self.wait_for_release()
            promote_staged_directory(staging, final)
        except BaseException:
            discard_staging_directory(staging)
            raise
        return TaskExecutionResult(status="succeeded", message="Backup complete.")

    def wait_for_release(self) -> None:
        (DIRECTORY / "started").touch()
        deadline = time.monotonic() + 30
        while not (DIRECTORY / "release").exists():
            if time.monotonic() > deadline:
                raise TimeoutError("Test did not release the write")
            # Alternate stages so every report redraws the screen, as real work does.
            for phase in ("render", "verify"):
                emit_phase(phase=phase, label="")
                time.sleep(0.02)


class WriteApp(EthernityApp):
    def __init__(self) -> None:
        super().__init__(
            backup_state=StagedBackup(
                input_paths=[DIRECTORY / "input.txt"], output_dir=DIRECTORY / "out"
            )
        )

    def on_ready(self) -> None:
        if PHASE == "idle":
            (DIRECTORY / "started").touch()
        else:
            self.call_after_refresh(self.start_backup)

    def start_backup(self) -> None:
        self.execution_controller.start(ReviewedTask.capture("backup", self.backup_state))


bootstrap.EthernityApp = WriteApp
bootstrap.run_app()
