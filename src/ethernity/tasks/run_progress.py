"""How far a running task is, worked out from what the core reports.

``RunEvents`` runs in the thread that does the work. Once saving has started, an error in here would
turn a good run into a failed one. So it checks every value before it uses it, and leaves out what
it does not understand.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from ethernity.core.execution_control import ExecutionControl
from ethernity.tasks.models import DocumentKind, TaskIssue
from ethernity.tasks.page_plan import DocumentPages
from ethernity.tasks.task_types import TaskKey
from ethernity.workflows.shared import issue_codes

StageState = Literal["waiting", "running", "done"]


@dataclass(frozen=True, slots=True)
class StageProgress:
    name: str
    state: StageState


@dataclass(frozen=True, slots=True, kw_only=True)
class RunProgress:
    """What is known about a run at one moment.

    - ``stages`` only ever move forward.
    - ``document`` is being made or checked now, or comes next. ``document_number`` says which of
      the sheets it is.
    - ``page`` of ``pages`` is drawn. ``pages`` is None until the document is begun. When all are
      drawn, the document is being checked.
    - ``finished`` are made and checked.
    - ``pdfs`` is how many there will be in all. None while that is not known.
    - ``folder`` is where the result goes.
    - ``files_done`` of ``files_total`` are written. Only when files are restored.
    """

    stages: tuple[StageProgress, ...]
    document: DocumentKind | None = None
    document_number: int | None = None
    page: int = 0
    pages: int | None = None
    finished: tuple[DocumentPages, ...] = ()
    pdfs: int | None = None
    warnings: tuple[TaskIssue, ...] = ()
    folder: Path | None = None
    can_stop: bool = True
    stopping: bool = False
    files_done: int = 0
    files_total: int | None = None

    @property
    def stage(self) -> str | None:
        """The stage that is running. None before the first one."""

        return next((stage.name for stage in self.stages if stage.state == "running"), None)

    def as_stopping(self) -> RunProgress:
        """The same moment after a stop was accepted. The core sends nothing more until it ends."""

        return replace(self, can_stop=False, stopping=True)


# Hands progress over to the screen, from the thread that does the work. It must not wait and must
# not raise. It may refuse, for instance while the app closes: what it returns is not looked at.
Publish = Callable[[RunProgress], object]


@dataclass(frozen=True, slots=True)
class _Stage:
    """A stage and the phases of the core that belong to it.

    ``makes`` is True when PDFs are made in it. ``checks`` is True when it checks the PDF of the
    stage before, which is not finished until then.
    """

    name: str
    phases: frozenset[str]
    makes: bool = False
    checks: bool = False


def _stage(name: str, *phases: str, makes: bool = False, checks: bool = False) -> _Stage:
    return _Stage(name, frozenset(phases), makes=makes, checks=checks)


_READING = ("plan", "configuration", "source", "scan", "authentication")

_MAKE_BACKUP = (
    _stage("Encrypt backup", "prepare", "encrypt", "shard"),
    _stage("Create and check PDFs", "output", "render", makes=True),
    _stage("Test the key", "verify"),
    _stage("Save", "save"),
)

# One phase can belong to several stages of a task. A phase moves a run to the first stage that has
# it, from the running one on, so it never goes back.
_STAGES: Mapping[TaskKey, tuple[_Stage, ...]] = {
    "backup": (_stage("Read files", "configuration", "input"), *_MAKE_BACKUP),
    "rebuild": (_stage("Open backup", *_READING, "unlock", "decrypt", "output"), *_MAKE_BACKUP),
    "add_files": (
        _stage("Prepare", *_READING, "unlock", "decrypt", "input", "prepare", "encrypt", "output"),
        _stage("Create and check PDFs", "render", makes=True),
        _stage("Read them back", "validate", "scan"),
        _stage("Save update", "publish", "save"),
    ),
    "replace_recovery_docs": (
        _stage("Read backup", *_READING, "unlock"),
        _stage("Prepare sheets", "generate", "output"),
        _stage("Create and check sheets", "render", makes=True),
        _stage("Save", "save"),
    ),
    "kit": (
        _stage("Prepare", "prepare", "output"),
        _stage("Create PDF", "render", makes=True),
        _stage("Check document", "verify", checks=True),
        _stage("Save", "save"),
    ),
    "restore": (
        _stage("Read and verify pages", *_READING),
        _stage("Unlock backup", "unlock", "decrypt"),
        _stage("Prepare files", "write"),
        _stage("Save files", "save"),
    ),
}
_NEW_SHEETS = _stage("Make new sheets", "output", "generate", "render", "save", makes=True)

_DRAWN: Mapping[str, DocumentKind] = {
    "main": "backup",
    "recovery": "guide",
    "kit_index": "inventory",
    "shard": "sheet",
    "signing_key_shard": "signing_sheet",
    "kit": "kit",
}
_CHECKED: Mapping[str, DocumentKind] = {
    "qr_document": "backup",
    "recovery_document": "guide",
    "recovery_kit_index": "inventory",
    "shard_document": "sheet",
    "signing_key_shard_document": "signing_sheet",
}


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
        self._on_folder = on_folder
        self._planned = planned
        self._stage_index = -1
        self._made_before = 0
        self._encrypted_bytes: int | None = None
        self._progress = RunProgress(
            stages=tuple(StageProgress(stage.name, "waiting") for stage in self._stages),
            pdfs=len(planned) or None,
        )
        self._published = self._progress

    @property
    def progress(self) -> RunProgress:
        """The newest progress, also when the screen refused it."""

        return self._progress

    def emit(self, event_type: str, **payload: object) -> None:
        now = self._after(event_type, payload)
        self._progress = replace(
            now, can_stop=self._control.can_cancel, stopping=self._control.cancel_requested
        )
        if self._is_news():
            self._published = self._progress
            self._publish(self._progress)

    def _is_news(self) -> bool:
        """Whether more changed than a page in the middle of a document."""

        now = self._progress
        if now.page in (0, now.pages):
            return now != self._published
        return replace(now, page=self._published.page) != self._published

    def _after(self, event_type: str, payload: Mapping[str, object]) -> RunProgress:
        if event_type == "phase":
            return self._after_phase(payload.get("id"))
        if event_type == "progress":
            return self._after_progress(payload)
        if event_type == "destination":
            return self._after_folder(payload.get("path"))
        if event_type == "warning":
            issue = _warning(payload, self._encrypted_bytes)
            return replace(self._progress, warnings=(*self._progress.warnings, issue))
        return self._progress

    def _after_phase(self, phase: object) -> RunProgress:
        progress = self._progress
        if not isinstance(phase, str):
            return progress
        first = max(self._stage_index, 0)
        stages = enumerate(self._stages[first:], first)
        reached = next((index for index, stage in stages if phase in stage.phases), None)
        if reached is None:
            return progress

        stage = self._stages[reached]
        if reached != self._stage_index:
            self._stage_index = reached
            if not stage.checks:
                progress = self._close_document(progress)
            self._made_before = len(progress.finished)
            progress = replace(progress, stages=self._stage_states())
        if phase == "render" and stage.makes:
            progress = self._name_next(progress)
        return progress

    def _stage_states(self) -> tuple[StageProgress, ...]:
        def state(index: int) -> StageState:
            if index == self._stage_index:
                return "running"
            return "done" if index < self._stage_index else "waiting"

        return tuple(
            StageProgress(stage.name, state(index)) for index, stage in enumerate(self._stages)
        )

    def _after_folder(self, path: object) -> RunProgress:
        if not isinstance(path, str) or not path:
            return self._progress
        folder = Path(path)
        if self._on_folder is not None:
            self._on_folder(folder)
        return replace(self._progress, folder=folder)

    def _after_progress(self, payload: Mapping[str, object]) -> RunProgress:
        details = payload.get("details")
        if not isinstance(details, Mapping):
            return self._progress
        phase = payload.get("phase")
        if phase == "encrypt":
            self._encrypted_bytes = _whole_number(details.get("ciphertext_bytes"))
        done = _whole_number(payload.get("current"))
        total = _whole_number(payload.get("total"))
        if done is None or total is None or done > total:
            return self._progress

        match phase, payload.get("unit"):
            case "render", "pages":
                return self._after_page(_kind(_DRAWN, details.get("document_type")), done, total)
            case "render", "documents":
                return self._after_document(_kind(_CHECKED, details.get("kind")), done, total)
            case "write", "files":
                # The core counts the files again while it saves them.
                files_done = max(done, self._progress.files_done)
                return replace(self._progress, files_done=files_done, files_total=total)
        return self._progress

    def _after_page(self, kind: DocumentKind | None, page: int, pages: int) -> RunProgress:
        progress = self._progress
        if kind is None or pages == 0:
            return progress
        all_drawn = progress.pages is not None and progress.page == progress.pages
        is_open = progress.document == kind and progress.pages in (None, pages)
        if is_open and not (all_drawn and page == 0):
            return replace(progress, page=max(page, progress.page), pages=pages)
        progress = self._name(self._close_document(progress), kind)
        return replace(progress, page=page, pages=pages)

    def _after_document(self, kind: DocumentKind | None, done: int, total: int) -> RunProgress:
        progress = self._progress
        if done > 0:
            if kind is None or done <= len(progress.finished) - self._made_before:
                return progress
            if progress.document != kind:
                progress = self._name(self._close_document(progress), kind)
            progress = self._name_next(self._finish(progress))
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

    def _finish(self, progress: RunProgress) -> RunProgress:
        if progress.document is None:
            return progress
        slot = self._planned_after(progress)
        made = DocumentPages(
            kind=progress.document,
            pages=progress.pages,
            number=progress.document_number,
            total=slot.total if slot is not None else None,
            codes=slot.codes if slot is not None else None,
        )
        return _without_document(replace(progress, finished=(*progress.finished, made)))

    def _name(self, progress: RunProgress, kind: DocumentKind) -> RunProgress:
        slot = self._planned_after(progress)
        if slot is not None and slot.kind != kind:
            self._planned = ()
        number = None
        if kind in ("sheet", "signing_sheet"):
            number = 1 + sum(made.kind == kind for made in progress.finished)
        return replace(progress, document=kind, document_number=number)

    def _name_next(self, progress: RunProgress) -> RunProgress:
        slot = self._planned_after(progress)
        return progress if slot is None else self._name(progress, slot.kind)

    def _planned_after(self, progress: RunProgress) -> DocumentPages | None:
        """The planned document that follows the finished ones."""

        made = len(progress.finished)
        return self._planned[made] if made < len(self._planned) else None


def _without_document(progress: RunProgress) -> RunProgress:
    return replace(progress, document=None, document_number=None, page=0, pages=None)


def _whole_number(value: object) -> int | None:
    """The value if it is a count. ``True`` is an int in Python, but not a count."""

    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _kind(names: Mapping[str, DocumentKind], name: object) -> DocumentKind | None:
    return names.get(name) if isinstance(name, str) else None


def _warning(payload: Mapping[str, object], encrypted_bytes: int | None) -> TaskIssue:
    """Say it in our own words. The words of the core can hold paths and the text of errors."""

    code = payload.get("code")
    if code == issue_codes.BACKUP_QR_CHUNK_SIZE_REDUCED:
        return _smaller_codes(code, payload.get("details"), encrypted_bytes)
    if code == issue_codes.BACKUP_SIGNING_KEY_SHARDING_DISABLED:
        message = "There are no signing-key sheets, because nothing can be added to this backup."
        return TaskIssue(code=code, message=message, severity="warning")
    if not isinstance(code, str) or code not in issue_codes.__all__:
        code = issue_codes.WARNING
    return TaskIssue(code=code, message="Something was noted during the run.", severity="warning")


def _smaller_codes(code: str, details: object, encrypted_bytes: int | None) -> TaskIssue:
    sizes = details if isinstance(details, Mapping) else {}
    asked = _whole_number(sizes.get("requested_chunk_size"))
    used = _whole_number(sizes.get("effective_chunk_size"))
    if used is not None and encrypted_bytes is not None and used >= encrypted_bytes:
        # The core also reports this when the whole backup is smaller than one code.
        return TaskIssue(code=code, message="Everything fits in one QR code.", severity="info")
    numbers = "" if asked is None or used is None else f"{used} bytes, not {asked}. "
    return TaskIssue(
        code=code, message=f"{numbers}More doesn't fit. It takes more pages.", severity="warning"
    )


__all__ = ["Publish", "RunEvents", "RunProgress", "StageProgress", "StageState"]
