from __future__ import annotations

import hashlib
import os
import stat
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, Field, PrivateAttr

from ethernity.config import resolve_config_snapshot_path
from ethernity.crypto.age_policy import recovery_kdf_budget
from ethernity.encoding.framing import FrameType
from ethernity.jobs.shared import issue_codes
from ethernity.jobs.shared.file_summary import display_path
from ethernity.jobs.shared.inspection import BlockingIssue
from ethernity.jobs.shared.issues import JobIssue
from ethernity.jobs.shared.recovery.inputs import RecoveryInputs
from ethernity.jobs.shared.recovery.models import RecoveryInspection
from ethernity.jobs.shared.recovery.planning import inspect_from_request as inspect_recovery
from ethernity.jobs.shared.recovery.session import RecoverySession
from ethernity.jobs.shared.source_files import source_files_version

_UNLOCK_ONLY_BLOCKERS = frozenset(
    {
        issue_codes.PASSPHRASE_REQUIRED,
        issue_codes.PASSPHRASE_SHARDS_UNDER_QUORUM,
        issue_codes.PASSPHRASE_SHARDS_INVALID,
    }
)


SourceKind = Literal[
    "backup_folder", "scanned_pages", "recovery_text", "payload_files", "recovery_inputs"
]


@dataclass(frozen=True, slots=True)
class SourceSelection:
    """Detached source inputs without any separately supplied unlock credentials."""

    source_kind: SourceKind
    inputs: RecoveryInputs = field(repr=False)
    config_path: Path | None
    allow_unsigned: bool
    session: RecoverySession = field(repr=False, compare=False)

    def snapshot(self) -> SourceAssessmentRequest:
        """Pin the source to the current file and configuration revisions."""
        paths = self.inputs.source_files_by_role
        # Identical reviewed configuration files at different temporary paths share a revision.
        try:
            config = resolve_config_snapshot_path(self.config_path).read_bytes()
        except OSError as exc:
            config = f"{type(exc).__name__}:{exc}".encode()
        selected = (
            self.source_kind,
            paths,
            self.inputs.recovery_text,
            self.allow_unsigned,
            _files_version(paths),
            hashlib.sha256(config).digest(),
        )
        return SourceAssessmentRequest(self, hashlib.sha256(repr(selected).encode()).hexdigest())


@dataclass(frozen=True, slots=True)
class SourceAssessmentRequest:
    selection: SourceSelection
    key: str


@dataclass(frozen=True, slots=True)
class SourceAssessment:
    """Decoded source details and errors found without writing any data."""

    issue: JobIssue | None = None
    unlock_ready: bool = False
    has_updates: bool = False


@dataclass(frozen=True, slots=True)
class _SourceAssessmentCache:
    key: str
    assessment: SourceAssessment


class RecoveryJobRequest(BaseModel):
    """Input selections shared by tasks that read and unlock an existing backup."""

    inputs: RecoveryInputs = Field(default_factory=RecoveryInputs)
    config_path: Path | None = None
    expected_head_doc_hash: str | None = None

    _source_assessment_cache: _SourceAssessmentCache | None = PrivateAttr(default=None)
    _recovery_session: RecoverySession = PrivateAttr(default_factory=RecoverySession)

    @property
    def recovery_session(self) -> RecoverySession:
        return self._recovery_session

    def use_recovery_session(self, session: RecoverySession) -> None:
        self._recovery_session = session

    def validated_snapshot(self) -> Self:
        """Check mutable fields once and keep them independent of later progress callbacks."""

        snapshot = self.model_validate(self.model_dump(warnings=False), strict=True)
        snapshot.inputs._parsed_text = self.inputs._parsed_text
        snapshot._recovery_session = self._recovery_session
        snapshot._source_assessment_cache = self._source_assessment_cache
        return snapshot

    def source_selection(self) -> SourceSelection | None:
        raise NotImplementedError

    def selected_source(
        self, kind: SourceKind, *, allow_unsigned: bool = False, folder: Path | None = None
    ) -> SourceSelection:
        self.inputs.parsed_recovery_text(allow_unsigned=allow_unsigned)
        inputs = self.inputs.model_copy(
            update={
                "source_paths": [folder] if folder is not None else self.inputs.source_paths.copy(),
                "passphrase": None,
                "recovery_documents": [],
                "recovery_payload_files": [],
            }
        )
        return SourceSelection(
            kind, inputs, self.config_path, allow_unsigned, self.recovery_session
        )

    def source_assessment_request(self) -> SourceAssessmentRequest | None:
        selection = self.source_selection()
        return selection.snapshot() if selection is not None else None

    @property
    def has_unlock_inputs(self) -> bool:
        inputs = self.inputs
        if inputs.passphrase or inputs.recovery_documents or inputs.recovery_payload_files:
            return True
        assessment = self.current_source_assessment()
        return assessment is not None and assessment.unlock_ready

    def current_source_assessment(self) -> SourceAssessment | None:
        cache = self._source_assessment_cache
        if cache is None:
            # Nothing was assessed, so the source need not be looked at to say so.
            return None
        request = self.source_assessment_request()
        if request is None or cache.key != request.key:
            return None
        return cache.assessment

    def assess_source(self) -> SourceAssessment | None:
        """Assess the current source and publish the result only if the source is unchanged."""

        request = self.source_assessment_request()
        if request is None:
            self._source_assessment_cache = None
            return None
        assessment = assess_source_request(request)
        self.store_source_assessment(request, assessment)
        return assessment

    def store_source_assessment(
        self,
        request: SourceAssessmentRequest,
        assessment: SourceAssessment,
    ) -> bool:
        """Store an assessment only while its exact source request remains current."""

        current_request = self.source_assessment_request()
        if current_request is not None and current_request.key == request.key:
            self._source_assessment_cache = _SourceAssessmentCache(
                key=request.key,
                assessment=assessment,
            )
            return True
        return False

    def source_assessment_issues(
        self,
        issues: tuple[JobIssue, ...] | list[JobIssue],
    ) -> tuple[JobIssue, ...]:
        """Append the current source issue without duplicating an existing task issue."""

        merged = list(issues)
        assessment = self.current_source_assessment()
        issue = assessment.issue if assessment is not None else None
        if issue is not None and not any(existing.code == issue.code for existing in merged):
            merged.insert(0, issue)
        return tuple(merged)


class ContentRecoveryJobRequest(RecoveryJobRequest):
    """Recovery tasks supporting scanned pages, fallback text, and exported payloads."""

    def recovery_text_issues(
        self, code: str, *, allow_unsigned: bool = False
    ) -> tuple[JobIssue, ...]:
        if (
            not self.inputs.recovery_text
            or self.inputs.parsed_recovery_text(allow_unsigned=allow_unsigned).error is None
        ):
            return ()
        return (
            JobIssue(
                code=code,
                message="Pasted recovery text is not valid recovery text.",
                section="source",
            ),
        )

    def source_selection(self) -> SourceSelection | None:
        return self.content_source_selection(allow_unsigned=False)

    def content_source_selection(self, *, allow_unsigned: bool) -> SourceSelection | None:
        kinds: list[SourceKind] = []
        if self.inputs.source_paths:
            kinds.append("scanned_pages")
        if self.inputs.recovery_text:
            kinds.append("recovery_text")
        if self.inputs.recovery_text_file is not None:
            kinds.append("recovery_text")
        if self.inputs.payloads_file is not None:
            kinds.append("payload_files")
        if not kinds:
            return None
        return self.selected_source(
            kinds[0] if len(kinds) == 1 else "recovery_inputs", allow_unsigned=allow_unsigned
        )


def assess_source_request(request: SourceAssessmentRequest) -> SourceAssessment:
    """Inspect source documents through the existing recovery and extension planners."""

    try:
        selection = request.selection
        parsed = selection.inputs._parsed_text
        if parsed is not None and parsed.allow_unsigned != selection.allow_unsigned:
            raise ValueError("Parsed recovery text does not match the current policy.")
        _require_permission(selection.inputs)
        with recovery_kdf_budget():
            inspection = inspect_recovery(
                selection.inputs,
                config_path=selection.config_path,
                allow_unsigned=selection.allow_unsigned,
                session=selection.session,
            )
            return _assessment_from_recovery(inspection)
    except PermissionError as exc:
        name = display_path(exc.filename) if exc.filename else "these files"
        return _failed_assessment(
            code="SOURCE_NOT_ALLOWED",
            message=f"Ethernity isn't allowed to read {name}. "
            "Allow it in your system, or copy the pages to another folder.",
        )
    except (OSError, RuntimeError, ValueError) as exc:
        return _failed_assessment(
            code="SOURCE_ASSESSMENT_FAILED",
            message=str(exc),
        )


def _files_version(paths: Iterable[Path | None]) -> str:
    """Name the revision of the files. Reading them later says that it is not allowed."""

    try:
        return source_files_version(paths)
    except PermissionError:
        return "not allowed"


def require_access(*paths: Path | None) -> None:
    """Open every file and folder once. The core passes over what it may not read."""

    for path in filter(None, paths):
        path = path.expanduser()
        if stat.S_ISDIR(path.stat().st_mode):
            os.scandir(path).close()
        else:
            path.open("rb").close()


def _require_permission(inputs: RecoveryInputs) -> None:
    try:
        require_access(*inputs.source_paths)
    except PermissionError:
        raise
    except OSError:
        return  # The core has its own words for a file that is gone or damaged.


def _assessment_from_recovery(inspection: RecoveryInspection) -> SourceAssessment:
    source_frames = inspection.loaded_source.recovery_frames
    document_ids = {
        frame.doc_id for frame in source_frames if frame.frame_type == FrameType.MAIN_DOCUMENT
    }
    return SourceAssessment(
        issue=_first_source_issue(inspection.blocking_issues),
        unlock_ready=inspection.unlock.satisfied,
        has_updates=len(document_ids) > 1,
    )


def _first_source_issue(blockers: tuple[BlockingIssue, ...]) -> JobIssue | None:
    blocker = next((item for item in blockers if item.code not in _UNLOCK_ONLY_BLOCKERS), None)
    if blocker is None:
        return None
    return JobIssue(
        code=blocker.code or "SOURCE_ASSESSMENT_FAILED",
        message=blocker.message or "The selected backup source is not usable.",
        section="source",
    )


def _failed_assessment(*, code: str, message: str) -> SourceAssessment:
    return SourceAssessment(
        issue=JobIssue(
            code=code,
            message=message or "The selected backup source could not be assessed.",
            section="source",
        ),
    )
