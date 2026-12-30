"""Track a run from typed job events, then project its papers for the wall and the press."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from time import monotonic
from typing import Literal

from ethernity.app.desk.printing.page_plan import DocumentPages, PagePlan
from ethernity.app.desk.task_types import TaskKey
from ethernity.core.execution_control import ExecutionControl
from ethernity.jobs.shared import events, issue_codes
from ethernity.jobs.shared.documents import DocumentKind
from ethernity.jobs.shared.events import Phase
from ethernity.jobs.shared.issues import TaskIssue
from ethernity.jobs.shared.notices import WorkflowNotice

# What a recovery sheet has to do with the test of the key: it was read back, it is one of those
# that will be, or the test does without it.
SheetPart = Literal["read", "awaited", "spare"]

# Leave the screen time to paint between updates that only count more files.
_BETWEEN_FILES = 0.08


@dataclass(frozen=True, slots=True)
class PdfPages:
    """One PDF during a run: how many of its pages are drawn, and how many were read back
    from the PDF without a fault."""

    document: DocumentPages
    drawn: int = 0
    checked: int = 0


@dataclass(frozen=True, slots=True)
class RunPapers:
    """The wall shows every PDF. Only a counted, matching plan can animate each page."""

    ordered: tuple[PdfPages, ...]
    follows_plan: bool


@dataclass(frozen=True, slots=True)
class KeyTest:
    """How far the test with the new pages is. Nothing in here is ahead of the run.

    - ``sheets`` are the numbers of the recovery sheets that were read back from their PDFs and
      belong to the new backup, in the order they were read.
    - ``key_is_back`` is True once those sheets gave the passphrase of the backup. A backup
      without sheets has nothing to give it back, so it stays False.
    - ``backup_is_open`` is True once the backup was opened and its signature was right.
    """

    sheets: tuple[int, ...] = ()
    key_is_back: bool = False
    backup_is_open: bool = False

    def after(self, event: events.SheetRead | events.KeyCheck) -> KeyTest:
        if isinstance(event, events.SheetRead):
            if (
                self.key_is_back
                or event.number < 1
                or event.number in self.sheets
                or not 0 < event.current <= event.total
            ):
                return self
            return replace(self, sheets=(*self.sheets, event.number))
        if event is events.KeyCheck.KEY:
            return replace(self, key_is_back=bool(self.sheets))
        return replace(self, backup_is_open=True)

    def parts(self, sheets: int, needed: int) -> tuple[SheetPart, ...]:
        """What each of ``sheets`` sheets has to do with the test, when ``needed`` open the backup.

        The run reads them in their order until it has enough, so those not read yet with the
        lowest numbers are awaited.
        """

        return self.parts_of(range(1, sheets + 1), needed)

    def parts_of(self, numbers: Sequence[int], needed: int) -> tuple[SheetPart, ...]:
        """The same for the sheets with these numbers. They go up, but some can be left out."""

        awaited = max(0, needed - len(self.sheets))
        parts: list[SheetPart] = []
        for number in numbers:
            if number in self.sheets:
                parts.append("read")
            elif awaited:
                awaited -= 1
                parts.append("awaited")
            else:
                parts.append("spare")
        return tuple(parts)


@dataclass(frozen=True, slots=True, kw_only=True)
class RunProgress:
    """What is known about a run at one moment.

    - ``stage_index`` starts at -1 and only ever moves forward through ``stages``.
    - ``document`` is being made or checked now, or comes next. ``document_number`` says which of
      the sheets it is.
    - ``page`` of ``pages`` is drawn. ``pages`` is None until the document is begun. When all are
      drawn, the document is being checked. ``checked`` of them were read back from the PDF
      without a fault.
    - ``testing`` is True from the stage on that tests the key, also after the run failed there.
      ``test`` says how far that test is.
    - ``finished`` are made and checked.
    - ``pdfs`` is how many there will be in all. None while that is not known.
    - ``folder`` is where the result goes.
    - ``files_done`` of ``files_total`` are written. Only when files are restored.
    - ``loaded`` are the name and the size of each file that the run has loaded to put into a
      new backup, the largest first. Empty until it has, and for the other tasks.
    """

    stages: tuple[str, ...] = ()
    stage_index: int = -1
    document: DocumentKind | None = None
    document_number: int | None = None
    page: int = 0
    pages: int | None = None
    checked: int = 0
    testing: bool = False
    test: KeyTest = KeyTest()
    finished: tuple[DocumentPages, ...] = ()
    pdfs: int | None = None
    warnings: tuple[TaskIssue, ...] = ()
    folder: Path | None = None
    can_stop: bool = True
    stopping: bool = False
    files_done: int = 0
    files_total: int | None = None
    loaded: tuple[tuple[str, int], ...] = ()

    @property
    def stage(self) -> str | None:
        """The stage that is running. None before the first one."""

        return self.stages[self.stage_index] if self.stage_index >= 0 else None

    def as_stopping(self) -> RunProgress:
        """The same moment after a stop was accepted. The core sends nothing more until it ends."""

        return replace(self, can_stop=False, stopping=True)

    def papers(self, plan: PagePlan, *, stopped: bool = False) -> RunPapers:
        """Combine completed, active and expected PDFs for the wall and the printing animation.

        A different page count changes the size of one pile. A different set of documents
        removes the places for individual pages. After a stop the unfinished PDF is unmade.
        """

        planned = plan.documents if self.pdfs in (None, plan.pdfs) else ()
        follows = bool(planned) and all(item.pages for item in planned)
        actual = self.finished
        if self.document is not None and not stopped:
            current = DocumentPages(
                kind=self.document, pages=self.pages, number=self.document_number
            )
            actual = (*actual, current)

        ordered = []
        for index, paper in enumerate(actual):
            slot = planned[index] if index < len(planned) else None
            if slot is not None and (slot.kind, slot.number) == (paper.kind, paper.number):
                paper = replace(
                    paper,
                    pages=paper.pages or slot.pages,
                    total=paper.total or slot.total,
                    codes=paper.codes or slot.codes,
                )
            else:
                follows = False
            pages = paper.pages or 0
            if index < len(self.finished):
                ordered.append(PdfPages(paper, pages, pages))
            else:
                ordered.append(PdfPages(paper, min(self.page, pages), min(self.checked, pages)))
        ordered.extend(PdfPages(paper) for paper in planned[len(actual) :])
        return RunPapers(tuple(ordered), follows)


# Hands progress over to the screen, from the thread that does the work. It must not wait and must
# not raise. It may refuse, for instance while the app closes: what it returns is not looked at.
Publish = Callable[[RunProgress], object]

# The same for a test of the key alone, step by step. It must not wait and must not raise either:
# an error in here would turn a good test into a failed one.
TellKeyTest = Callable[[KeyTest], object]


@dataclass(frozen=True, slots=True)
class _Stage:
    """A stage and the phases of the core that belong to it.

    ``makes`` is True when PDFs are made in it. ``checks`` is True when it checks the PDF of the
    stage before, which is not finished until then.
    """

    name: str
    phases: frozenset[Phase]
    makes: bool = False
    checks: bool = False
    tests_key: bool = False


def _stage(
    name: str, *phases: Phase, makes: bool = False, checks: bool = False, tests_key: bool = False
) -> _Stage:
    return _Stage(name, frozenset(phases), makes=makes, checks=checks, tests_key=tests_key)


_READING = (Phase.PLAN, Phase.CONFIGURATION, Phase.SOURCE, Phase.SCAN, Phase.AUTHENTICATION)

_MAKE_BACKUP = (
    _stage("Encrypt backup", Phase.PREPARE, Phase.ENCRYPT, Phase.SHARD),
    _stage("Create and check PDFs", Phase.OUTPUT, Phase.RENDER, makes=True),
    _stage("Test the key", Phase.VERIFY, tests_key=True),
    _stage("Save", Phase.SAVE),
)

# One phase can belong to several stages of a task. A phase moves a run to the first stage that has
# it, from the running one on, so it never goes back.
_STAGES: Mapping[TaskKey, tuple[_Stage, ...]] = {
    "backup": (_stage("Read files", Phase.CONFIGURATION, Phase.INPUT), *_MAKE_BACKUP),
    "rebuild": (
        _stage("Open backup", *_READING, Phase.UNLOCK, Phase.DECRYPT, Phase.OUTPUT),
        *_MAKE_BACKUP,
    ),
    "add_files": (
        _stage(
            "Prepare",
            *_READING,
            Phase.UNLOCK,
            Phase.DECRYPT,
            Phase.INPUT,
            Phase.PREPARE,
            Phase.ENCRYPT,
            Phase.OUTPUT,
        ),
        _stage("Create and check PDFs", Phase.RENDER, makes=True),
        _stage("Read them back", Phase.VALIDATE, Phase.SCAN),
        _stage("Save update", Phase.PUBLISH, Phase.SAVE),
    ),
    "replace_recovery_docs": (
        _stage("Read backup", *_READING, Phase.UNLOCK),
        _stage("Prepare shards", Phase.GENERATE, Phase.OUTPUT),
        _stage("Create and check shards", Phase.RENDER, makes=True),
        _stage("Save", Phase.SAVE),
    ),
    "kit": (
        _stage("Prepare", Phase.PREPARE, Phase.OUTPUT),
        _stage("Create PDF", Phase.RENDER, makes=True),
        _stage("Check document", Phase.VERIFY, checks=True),
        _stage("Save", Phase.SAVE),
    ),
    "restore": (
        _stage("Read and verify pages", *_READING),
        _stage("Unlock backup", Phase.UNLOCK, Phase.DECRYPT),
        _stage("Prepare files", Phase.WRITE),
        _stage("Save files", Phase.SAVE),
    ),
}
_NEW_SHEETS = _stage(
    "Make new shards", Phase.OUTPUT, Phase.GENERATE, Phase.RENDER, Phase.SAVE, makes=True
)


class RunEvents:
    """Turns the events of one run into ``RunProgress``. Use it as the event sink of that run.

    ``planned`` are the PDFs that will be made, in order, when that is known. It is dropped as soon
    as the core makes something else. ``on_folder`` gets the folder that is saved to, before that
    happens. It must not raise.
    """

    def __init__(
        self,
        task: TaskKey,
        control: ExecutionControl,
        publish: Publish,
        *,
        clock: Callable[[], float] = monotonic,
        planned: tuple[DocumentPages, ...] = (),
        new_sheets: bool = False,
        on_folder: Callable[[Path], None] | None = None,
    ) -> None:
        stages = _STAGES.get(task)
        if stages is None:
            raise ValueError(f"{task} can't be run")
        self._stages = (*stages, _NEW_SHEETS) if new_sheets else stages
        self._control = control
        self._publish = publish
        self._clock = clock
        self.publish_failed = False
        self._on_folder = on_folder
        self._planned = planned
        self._made_before = 0
        self._progress = RunProgress(
            stages=tuple(stage.name for stage in self._stages),
            pdfs=len(planned) or None,
        )
        self._last_change = self._published = self._progress
        self._published_at = 0.0

    @property
    def progress(self) -> RunProgress:
        """The newest progress, also when the screen refused it."""

        return self._progress

    def __call__(self, event: events.Event) -> None:
        now = self._after(event)
        self._progress = replace(
            now, can_stop=self._control.can_cancel, stopping=self._control.cancel_requested
        )
        if not self._is_news():
            return
        self._last_change = self._progress

        # A fault of the screen must propagate after the job cleans up, even if cleanup
        # publishes another report successfully.
        completed = False
        try:
            stamp = self._clock()
            if stamp - self._published_at >= _BETWEEN_FILES or not self._only_counts_files():
                self._published, self._published_at = self._progress, stamp
                self._publish(self._progress)
            completed = True
        finally:
            self.publish_failed = self.publish_failed or not completed

    def _is_news(self) -> bool:
        """Whether more changed than a page in the middle of a document."""

        now = self._progress
        if now.page in (0, now.pages):
            return now != self._last_change
        return replace(now, page=self._last_change.page) != self._last_change

    def _only_counts_files(self) -> bool:
        """Always deliver the final count and any other change, including a stop."""

        now = self._progress
        if now.files_done in (self._published.files_done, now.files_total):
            return False
        return now == replace(self._published, files_done=now.files_done)

    def _after(self, event: events.Event) -> RunProgress:
        progress = self._progress
        match event:
            case Phase():
                return self._after_phase(event)
            case events.Destination(path):
                if self._on_folder is not None:
                    self._on_folder(path)
                return replace(progress, folder=path)
            case events.QrReduced() | WorkflowNotice():
                return replace(progress, warnings=(*progress.warnings, _warning(event)))
            case events.LoadedFiles(files):
                ordered = sorted(files, key=lambda file: (-file[1], file[0]))
                return replace(progress, loaded=tuple(ordered))
            case events.FilesWritten(done, total) if 0 <= done <= total:
                return replace(progress, files_done=done, files_total=total)
            case events.SheetRead() | events.KeyCheck() if progress.testing:
                return replace(progress, test=progress.test.after(event))
            case (
                events.Documents()
                | events.DocumentDone()
                | events.PageDrawn()
                | events.PageChecked()
            ):
                return self._rendered(event)
        return progress

    def _rendered(
        self, event: events.Documents | events.DocumentDone | events.PageDrawn | events.PageChecked
    ) -> RunProgress:
        progress = self._progress
        match event:
            case events.Documents(total) if total >= 0:
                return self._with_total(progress, total)
            case events.DocumentDone() if 0 < event.current <= event.total:
                return self._after_document(event)
            case events.PageDrawn(kind, page, total) if 0 <= page <= total and total:
                return self._after_page(kind, page, total)
            case events.PageChecked(kind, page, total) if 0 < page <= total:
                if progress.document == kind and progress.pages == total:
                    return replace(progress, checked=max(page, progress.checked))
        return progress

    def _after_phase(self, phase: Phase) -> RunProgress:
        progress = self._progress
        first = max(progress.stage_index, 0)
        stages = enumerate(self._stages[first:], first)
        reached = next((index for index, stage in stages if phase in stage.phases), None)
        if reached is None:
            return progress

        stage = self._stages[reached]
        if reached != progress.stage_index:
            if not stage.checks:
                progress = self._close_document(progress)
            self._made_before = len(progress.finished)
            testing = progress.testing or stage.tests_key
            progress = replace(progress, stage_index=reached, testing=testing)
        if phase is Phase.RENDER and stage.makes:
            progress = self._name_next(progress)
        return progress

    def _after_page(self, kind: DocumentKind, page: int, pages: int) -> RunProgress:
        progress = self._progress
        all_drawn = progress.pages is not None and progress.page == progress.pages
        is_open = progress.document == kind and progress.pages in (None, pages)
        if is_open and not (all_drawn and page == 0):
            return replace(progress, page=max(page, progress.page), pages=pages)
        progress = self._name(self._close_document(progress), kind)
        return replace(progress, page=page, pages=pages)

    def _after_document(self, event: events.DocumentDone) -> RunProgress:
        progress = self._progress
        if event.current <= len(progress.finished) - self._made_before:
            return progress
        if progress.document != event.kind:
            progress = self._name(self._close_document(progress), event.kind)
        if event.number is not None and event.number != progress.document_number:
            self._planned = ()
            progress = replace(progress, document_number=event.number)
        progress = self._name_next(self._finish(progress, event.share_count))
        return self._with_total(progress, event.total)

    def _with_total(self, progress: RunProgress, total: int) -> RunProgress:
        pdfs = self._made_before + total
        if self._planned and pdfs != len(self._planned):
            self._planned = ()
            progress = _without_document(progress)
        return replace(progress, pdfs=pdfs)

    def _close_document(self, progress: RunProgress) -> RunProgress:
        """Finish a document that the core did not count, or leave out one that was not begun."""

        if progress.pages is not None and progress.page == progress.pages:
            return self._finish(progress)
        return _without_document(progress)

    def _finish(self, progress: RunProgress, share_count: int | None = None) -> RunProgress:
        if progress.document is None:
            return progress
        slot = self._planned_after(progress)
        made = DocumentPages(
            kind=progress.document,
            pages=progress.pages,
            number=progress.document_number,
            total=share_count or (slot.total if slot is not None else None),
            codes=slot.codes if slot is not None else None,
        )
        return _without_document(replace(progress, finished=(*progress.finished, made)))

    def _name(self, progress: RunProgress, kind: DocumentKind) -> RunProgress:
        slot = self._planned_after(progress)
        if slot is not None and slot.kind != kind:
            self._planned = ()
        number = None
        if kind in ("sheet", "signing_sheet"):
            before = (made.number or 0 for made in progress.finished if made.kind == kind)
            number = 1 + max(before, default=0)
            if slot is not None and slot.kind == kind and slot.number is not None:
                # Sheets that are printed again keep their old numbers, for example 3 and 5.
                number = slot.number
        return replace(progress, document=kind, document_number=number)

    def _name_next(self, progress: RunProgress) -> RunProgress:
        slot = self._planned_after(progress)
        return progress if slot is None else self._name(progress, slot.kind)

    def _planned_after(self, progress: RunProgress) -> DocumentPages | None:
        """The planned document that follows the finished ones."""

        made = len(progress.finished)
        return self._planned[made] if made < len(self._planned) else None


def _without_document(progress: RunProgress) -> RunProgress:
    return replace(progress, document=None, document_number=None, page=0, pages=None, checked=0)


def _warning(event: events.QrReduced | WorkflowNotice) -> TaskIssue:
    """Never repeat raw notices, which can include paths or text copied from an error."""

    if isinstance(event, WorkflowNotice):
        code = event.code if event.code in issue_codes.__all__ else issue_codes.WARNING
        return TaskIssue(
            code=code, message="Something was noted during the run.", severity="warning"
        )
    code = issue_codes.BACKUP_QR_CHUNK_SIZE_REDUCED
    if event.effective >= event.encrypted_bytes:
        return TaskIssue(code=code, message="Everything fits in one QR code.", severity="info")
    return TaskIssue(
        code=code,
        message=(
            f"{event.effective} bytes, not {event.requested}. "
            "More doesn't fit. It takes more pages."
        ),
        severity="warning",
    )


__all__ = [
    "KeyTest",
    "PdfPages",
    "Publish",
    "RunEvents",
    "RunPapers",
    "RunProgress",
    "SheetPart",
    "TellKeyTest",
]
