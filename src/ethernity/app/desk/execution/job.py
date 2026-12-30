"""The approved job and its execution in a worker thread."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from time import monotonic
from typing import Protocol

from ethernity.app.desk.execution.attempt import Attempt
from ethernity.app.desk.execution.endings import RunStory
from ethernity.app.desk.execution.outcome import (
    RunEnding,
    RunStories,
    SaveWatch,
    ending_from_error,
    ending_from_result,
    ending_from_stop,
)
from ethernity.app.desk.execution.progress import Publish, RunEvents, RunProgress
from ethernity.app.desk.execution.review import ReviewedTask
from ethernity.app.desk.printing.drawing import DrawPage
from ethernity.app.desk.printing.page_plan import PagePlan
from ethernity.app.desk.task_types import JobRequest, TaskKey
from ethernity.core.execution_control import ExecutionControl, OperationCancelled, execution_session
from ethernity.jobs.shared.documents import DocumentKind
from ethernity.jobs.shared.events import event_session
from ethernity.jobs.shared.recovery.recovery_inputs import SheetCount


class TaskStories(RunStories, Protocol):
    """All that one task says, from the last look to the end."""

    def confirm(self) -> RunStory: ...

    def running(self, progress: RunProgress) -> RunStory: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class RunJob:
    """What a task brings to the run screen.

    - ``folder`` is where the user is, for the second line of the screen.
    - ``secrets`` are the passphrases in use. No error text may show them.
    - ``plan`` has the PDFs, and ``draw`` tells how one of them looks. It reads files, so it is
      called in a thread, also during the run. It must not raise, which would close the app, and it
      needs its own copy of the task, or the papers can differ from what runs.
    - ``restored`` has the path and the size of every file that is restored, in the order in which
      the run writes them. None for tasks that create PDFs instead.
    - ``told`` are the codes of warnings that the last look leaves out, because its story has them
      in its own words or the user has answered them before.
    - ``names`` has the kinds of PDF that this task calls something else. Below a narrow paper
      stands only the first word of a name.
    - ``places`` is where the task saves, as far as that is known before the run.
    - ``new_sheets`` is True when an update also makes new recovery sheets.
    - ``here`` is what the first line of the screen names, for example "backup 8d44f129". Without
      it that is the name of the task.
    - ``needed`` is how many of the sheets that this task makes open the backup. 0 without sheets.
    - ``older_sheets`` are the sheets of the original that open an update without sheets of its
      own. None when that takes the passphrase.
    - ``tested`` gives the name and the size of each file that goes into the backup, for the
      picture of the test that opens it. They come from what the task already knows, and not from
      another look at the disk. There can be many, so it is called in a thread. It must not raise.
    """

    task: TaskKey
    folder: Path
    state: JobRequest = field(repr=False)
    stories: TaskStories = field(repr=False)
    secrets: tuple[str | None, ...] = field(repr=False)
    plan: PagePlan = PagePlan(documents=(), exact=True)
    draw: DrawPage | None = field(default=None, repr=False)
    restored: tuple[tuple[str, int], ...] | None = None
    told: frozenset[str] = frozenset()
    names: Mapping[DocumentKind, str] = field(default_factory=dict)
    places: tuple[Path, ...] = ()
    new_sheets: bool = False
    here: str = ""
    needed: int = 0
    older_sheets: SheetCount | None = None
    tested: Callable[[], Sequence[tuple[str, int]]] | None = field(default=None, repr=False)


def run_to_ending(
    job: RunJob,
    reviewed: ReviewedTask,
    control: ExecutionControl,
    publish: Publish,
    *,
    clock: Callable[[], float] = monotonic,
) -> RunEnding:
    """Run the approved task and tell how it ended. It looks at the disk, so call it in a thread.

    An error of ``publish`` is raised once the task has cleaned up.
    """

    watch = SaveWatch(*job.places)
    events = RunEvents(
        job.task,
        control,
        publish,
        clock=clock,
        planned=job.plan.documents,
        new_sheets=job.new_sheets,
        on_folder=watch.expect,
    )
    # The stages are known now. How many PDFs there are is only a plan, until the task reports.
    publish(replace(events.progress, pdfs=None))

    result: object = None
    attempt = Attempt()
    with attempt, execution_session(control), event_session(events):
        result = reviewed.execute()
    if attempt.error is not None and events.publish_failed:
        raise attempt.error

    progress, stories = events.progress, job.stories
    if isinstance(attempt.error, OperationCancelled):
        return ending_from_stop(progress=progress, stories=stories)
    saved = watch.after()
    if attempt.error is not None:
        return ending_from_error(
            attempt.error, progress=progress, saved=saved, stories=stories, secrets=job.secrets
        )
    return ending_from_result(
        result, progress=progress, saved=saved, stories=stories, secrets=job.secrets
    )
