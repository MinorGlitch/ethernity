"""The task and settings a person approved, kept unchanged until they run."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory

from ethernity.app.desk.execution.outcome import RunResult
from ethernity.app.desk.task_types import JobRequest
from ethernity.config import get_config_snapshot, resolve_config_snapshot_path
from ethernity.jobs.add_files import service as update
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.backup import service as backup
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.kit import service as kit
from ethernity.jobs.rebuild import service as rebuild_job
from ethernity.jobs.replace import service as replacement
from ethernity.jobs.replace.request import ReplacementRecoveryRequest
from ethernity.jobs.restore import service as restore_job
from ethernity.jobs.shared.issues import JobIssue


@dataclass(frozen=True, slots=True)
class ReviewedTask:
    """The exact task state approved for one execution attempt."""

    state_snapshot: JobRequest = field(repr=False)
    issues: tuple[JobIssue, ...] = field(repr=False)
    config: bytes = field(repr=False)

    @classmethod
    def capture(cls, state: JobRequest) -> ReviewedTask:
        snapshot = state.model_copy(deep=True)
        source = resolve_config_snapshot_path(snapshot.config_path)
        config = source.read_bytes()
        with _temporary_config(config) as config_path:
            settings = get_config_snapshot(config_path)
            if settings.status != "valid":
                raise ValueError(f"Ethernity could not load the configuration ({settings.status}).")
            snapshot.config_path = config_path
            if isinstance(snapshot, AddFilesRequest):
                issues = update.prepare_review(snapshot) + snapshot.warnings()
            elif isinstance(snapshot, kit.KitRequest):
                issue = kit.check_kit(snapshot)
                issues = ((issue,) if issue else ()) + snapshot.output_warnings(issue)
            else:
                issues = snapshot.issues() + snapshot.warnings()
        snapshot.config_path = source
        return cls(snapshot, issues, config)

    def execution_state(self) -> JobRequest:
        """Return an isolated copy so retries preserve the reviewed snapshot."""

        return self.state_snapshot.model_copy(deep=True)

    def execute(self) -> RunResult:
        """Execute with the reviewed state and config, never their live counterparts."""

        state = self.execution_state()
        with _temporary_config(self.config) as config_path:
            state.config_path = config_path
            if isinstance(state, BackupRequest):
                return backup.create_backup(state)
            if isinstance(state, kit.KitRequest):
                return kit.create_kit(state)
            if isinstance(state, restore_job.RestoreRequest):
                return restore_job.restore(state)
            if isinstance(state, AddFilesRequest):
                return update.add_files(state)
            if isinstance(state, ReplacementRecoveryRequest):
                return replacement.replace_recovery_docs(state)
            return rebuild_job.rebuild(state).backup


@contextmanager
def _temporary_config(contents: bytes) -> Iterator[Path]:
    with TemporaryDirectory(prefix="ethernity-reviewed-config-") as directory:
        config_path = Path(directory) / "config.toml"
        config_path.write_bytes(contents)
        yield config_path
