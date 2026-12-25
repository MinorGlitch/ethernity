"""The task and settings a person approved, kept unchanged until they run."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory

from ethernity.config import get_config_snapshot, resolve_config_snapshot_path
from ethernity.tasks.models import (
    TaskExecutionPlan,
    TaskExecutionResult,
    TaskPreview,
    TaskValidation,
)
from ethernity.tasks.presentation.models import ReviewDetail
from ethernity.tasks.presentation.registry import build_review_details
from ethernity.tasks.task_types import TaskKey, TaskState


@dataclass(frozen=True, slots=True)
class ReviewedConfig:
    """Exact validated config contents approved during final review."""

    source_path: Path
    contents: bytes = field(repr=False)

    @classmethod
    def capture(cls, path: Path | None) -> ReviewedConfig:
        source_path = resolve_config_snapshot_path(path)
        contents = source_path.read_bytes()
        with _temporary_config(
            contents,
            prefix="ethernity-config-validation-",
        ) as validation_path:
            snapshot = get_config_snapshot(validation_path)
            if snapshot.status != "valid":
                raise ValueError(f"Ethernity could not load the configuration ({snapshot.status}).")
        return cls(source_path=source_path, contents=contents)

    @contextmanager
    def temporary_path(self) -> Iterator[Path]:
        """Expose the captured bytes at a private path for path-based task APIs."""

        with _temporary_config(
            self.contents,
            prefix="ethernity-reviewed-config-",
        ) as config_path:
            yield config_path


@dataclass(frozen=True, slots=True)
class ReviewedTask:
    """The exact task state and plan approved for one execution attempt."""

    task: TaskKey
    state_snapshot: TaskState = field(repr=False)
    validation: TaskValidation = field(repr=False)
    preview: TaskPreview = field(repr=False)
    plan: TaskExecutionPlan = field(repr=False)
    review_details: tuple[ReviewDetail, ...] = field(repr=False)
    reviewed_config: ReviewedConfig = field(repr=False)

    @classmethod
    def capture(cls, task: TaskKey, state: TaskState) -> ReviewedTask:
        snapshot = state.model_copy(deep=True)
        reviewed_config = ReviewedConfig.capture(snapshot.config_path)
        with reviewed_config.temporary_path() as config_path:
            snapshot.config_path = config_path
            prepare_review = getattr(snapshot, "prepare_review", None)
            if callable(prepare_review):
                prepare_review()
            validation = snapshot.validate_task()
            preview = snapshot.preview()
            plan = snapshot.execution_plan()
        snapshot.config_path = reviewed_config.source_path
        review_details = build_review_details(task, snapshot, plan)
        return cls(
            task=task,
            state_snapshot=snapshot,
            validation=validation,
            preview=preview,
            plan=plan,
            review_details=review_details,
            reviewed_config=reviewed_config,
        )

    def execution_state(self) -> TaskState:
        """Return an isolated copy so retries preserve the reviewed snapshot."""

        return self.state_snapshot.model_copy(deep=True)

    def execute(self) -> TaskExecutionResult:
        """Execute with the reviewed state and config, never their live counterparts."""

        state = self.execution_state()
        with self.reviewed_config.temporary_path() as config_path:
            state.config_path = config_path
            return state.execute()


@contextmanager
def _temporary_config(contents: bytes, *, prefix: str) -> Iterator[Path]:
    with TemporaryDirectory(prefix=prefix) as directory:
        config_path = Path(directory) / "config.toml"
        config_path.write_bytes(contents)
        yield config_path
