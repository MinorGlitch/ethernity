from __future__ import annotations

import asyncio
import hashlib
import json
import os
import stat
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import TypedDict

from pydantic import BaseModel, Field, PrivateAttr

from ethernity.config import resolve_config_snapshot_path
from ethernity.crypto.age_policy import recovery_kdf_budget
from ethernity.encoding.framing import FrameType
from ethernity.tasks.file_summary import display_path
from ethernity.tasks.models import TaskIssue, TaskSection, TaskSectionStatus, TaskValidation
from ethernity.tasks.presentation.recovery import pasted_text_summary
from ethernity.tasks.recovery_inputs import ParsedRecoveryText, has_recovery_source
from ethernity.tasks.source_types import SourceDescription, SourceKind
from ethernity.workflows.execution import (
    WorkflowExecutionError,
    inspect_recovery,
)
from ethernity.workflows.recovery.models import RecoveryInspection
from ethernity.workflows.recovery.session import RecoverySession
from ethernity.workflows.shared import issue_codes
from ethernity.workflows.shared.inspection import BlockingIssue
from ethernity.workflows.shared.requests import RecoveryRequest
from ethernity.workflows.shared.source_files import source_files_version

_UNLOCK_ONLY_BLOCKERS = frozenset(
    {
        issue_codes.PASSPHRASE_REQUIRED,
        issue_codes.PASSPHRASE_SHARDS_UNDER_QUORUM,
        issue_codes.PASSPHRASE_SHARDS_INVALID,
    }
)


def source_freshness_status(
    source_paths: Sequence[Path],
    *,
    expected_head_doc_hash: str | None,
    allow_stale_head: bool,
) -> TaskSectionStatus:
    if not source_paths or expected_head_doc_hash is not None:
        return "ready"
    if allow_stale_head:
        return "warning"
    return "missing"


@dataclass(frozen=True, slots=True)
class SourceSelection:
    """Immutable user selections. Capturing these performs no filesystem reads."""

    source_kind: SourceKind
    source_label: str
    source_summary: str
    issue_section: str
    backup_folder: Path | None = None
    scan_paths: tuple[Path, ...] = ()
    recovery_text: str | None = field(default=None, repr=False)
    recovery_text_file: Path | None = None
    payloads_file: Path | None = None
    auth_text_file: Path | None = None
    auth_payloads_file: Path | None = None
    config_path: Path | None = None
    allow_unsigned: bool = False
    parsed_text: ParsedRecoveryText | None = field(default=None, repr=False)
    session: RecoverySession = field(default_factory=RecoverySession, repr=False, compare=False)

    def snapshot(self) -> SourceAssessmentRequest:
        """Resolve the current disk revision on the calling thread."""
        return SourceAssessmentRequest(
            **{f.name: getattr(self, f.name) for f in fields(SourceSelection)}
        )


@dataclass(frozen=True, slots=True)
class SourceAssessmentRequest(SourceSelection):
    """A source selection pinned to file and configuration revisions."""

    files_version: str = field(init=False)
    config_version: str = field(init=False)
    key: str = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "files_version",
            _files_version(
                (
                    self.backup_folder,
                    *self.scan_paths,
                    self.recovery_text_file,
                    self.payloads_file,
                    self.auth_text_file,
                    self.auth_payloads_file,
                )
            ),
        )
        try:
            config_bytes = resolve_config_snapshot_path(self.config_path).read_bytes()
        except OSError as exc:
            config_bytes = f"{type(exc).__name__}:{exc}".encode()
        object.__setattr__(self, "config_version", hashlib.sha256(config_bytes).hexdigest())
        object.__setattr__(self, "key", self._make_key())

    def _make_key(self) -> str:
        payload = {
            "source_kind": self.source_kind,
            "backup_folder": _path_text(self.backup_folder),
            "scan_paths": [_path_text(path) for path in self.scan_paths],
            "recovery_text": self.recovery_text,
            "recovery_text_file": _path_text(self.recovery_text_file),
            "payloads_file": _path_text(self.payloads_file),
            "auth_text_file": _path_text(self.auth_text_file),
            "auth_payloads_file": _path_text(self.auth_payloads_file),
            "config_version": self.config_version,
            "allow_unsigned": self.allow_unsigned,
            "files_version": self.files_version,
        }
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True, slots=True)
class SourceAssessment(SourceDescription):
    """Decoded source details and errors found without writing any data."""

    issue: TaskIssue | None = None
    document_summary: str = ""
    unlock_summary: str = ""
    unlock_ready: bool = False
    has_updates: bool = False
    document_count: int = 0
    root_doc_hash: str = ""


@dataclass(frozen=True, slots=True)
class _SourceAssessmentCache:
    key: str
    assessment: SourceAssessment


class SourceAssessableTaskState(BaseModel):
    """Base for task states that expose a derived, source-only assessment."""

    _source_assessment_cache: _SourceAssessmentCache | None = PrivateAttr(default=None)
    _recovery_session: RecoverySession = PrivateAttr(default_factory=RecoverySession)
    _presentation_request: tuple[SourceAssessmentRequest | None] | None = PrivateAttr(default=None)

    @contextmanager
    def presentation_snapshot(
        self, request: SourceAssessmentRequest | None = None
    ) -> Iterator[None]:
        """Read the source revision once while synchronously building one view."""
        if self._presentation_request is not None:
            yield
            return
        self._presentation_request = (request or self._build_source_assessment_request(),)
        try:
            yield
        finally:
            self._presentation_request = None

    @property
    def recovery_session(self) -> RecoverySession:
        return self._recovery_session

    def use_recovery_session(self, session: RecoverySession) -> None:
        self._recovery_session = session

    def source_assessment_request(self) -> SourceAssessmentRequest | None:
        if self._presentation_request is not None:
            return self._presentation_request[0]
        return self._build_source_assessment_request()

    def source_selection(self) -> SourceSelection | None:
        raise NotImplementedError

    def _build_source_assessment_request(self) -> SourceAssessmentRequest | None:
        selection = self.source_selection()
        return selection.snapshot() if selection is not None else None

    async def read_source_request(self) -> SourceAssessmentRequest | None:
        """Resolve immutable inputs off the event loop, retrying if the selection changed."""
        while (selection := self.source_selection()) is not None:
            request = await asyncio.to_thread(selection.snapshot)
            if selection == self.source_selection() and selection.session is self.recovery_session:
                return request
        return None

    async def store_current_assessment(
        self, request: SourceAssessmentRequest, assessment: SourceAssessment
    ) -> bool:
        """Recheck the disk revision before updating the cache on the owning thread."""
        return self._publish_assessment(request, assessment, await self.read_source_request())

    def current_source_assessment(self) -> SourceAssessment | None:
        request = self.source_assessment_request()
        cache = self._source_assessment_cache
        if request is None or cache is None or cache.key != request.key:
            return None
        return cache.assessment

    def assess_source(self) -> SourceAssessment | None:
        """Assess the current source and publish the result only if the source is unchanged."""

        request = self._build_source_assessment_request()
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

        return self._publish_assessment(
            request, assessment, self._build_source_assessment_request()
        )

    def _publish_assessment(
        self,
        request: SourceAssessmentRequest,
        assessment: SourceAssessment,
        current_request: SourceAssessmentRequest | None,
    ) -> bool:
        if current_request is not None and current_request.key == request.key:
            self._source_assessment_cache = _SourceAssessmentCache(
                key=request.key,
                assessment=assessment,
            )
            return True
        return False

    def source_assessment_issues(
        self,
        issues: tuple[TaskIssue, ...] | list[TaskIssue],
    ) -> tuple[TaskIssue, ...]:
        """Append the current source issue without duplicating an existing task issue."""

        merged = list(issues)
        assessment = self.current_source_assessment()
        issue = assessment.issue if assessment is not None else None
        if issue is not None and not any(existing.code == issue.code for existing in merged):
            merged.insert(0, issue)
        return tuple(merged)


class RecoveryUnlockRequestFields(TypedDict):
    passphrase: str | None
    shard_scan_paths: tuple[Path, ...]
    shard_payload_files: tuple[Path, ...]
    auth_text_file: Path | None
    auth_payloads_file: Path | None


class RecoveryTaskState(SourceAssessableTaskState):
    """Input selections shared by tasks that read and unlock an existing backup."""

    source_paths: list[Path] = Field(default_factory=list)
    config_path: Path | None = None
    passphrase: str | None = Field(default=None, repr=False)
    recovery_documents: list[Path] = Field(default_factory=list)
    recovery_payload_files: list[Path] = Field(default_factory=list)
    expected_head_doc_hash: str | None = None
    auth_text_file: Path | None = None
    auth_payloads_file: Path | None = None

    def unlock_request_fields(self) -> RecoveryUnlockRequestFields:
        return RecoveryUnlockRequestFields(
            passphrase=self.passphrase,
            shard_scan_paths=tuple(self.recovery_documents),
            shard_payload_files=tuple(self.recovery_payload_files),
            auth_text_file=self.auth_text_file,
            auth_payloads_file=self.auth_payloads_file,
        )

    def validation_with_source_issues(self, issues: list[TaskIssue]) -> TaskValidation:
        return TaskValidation(
            sections=self.sections(), issues=self.source_assessment_issues(issues)
        )

    def sections(self) -> tuple[TaskSection, ...]:
        raise NotImplementedError

    def recovery_read_paths(
        self, *, content_paths: Sequence[Path] = (), trailing_paths: Sequence[Path | None] = ()
    ) -> tuple[Path, ...]:
        return (
            *self.source_paths,
            *content_paths,
            *self.recovery_documents,
            *self.recovery_payload_files,
            *(path for path in trailing_paths if path is not None),
        )


class ContentRecoveryTaskState(RecoveryTaskState):
    """Recovery tasks supporting scanned pages, fallback text, and exported payloads."""

    recovery_text: str | None = Field(default=None, repr=False)
    recovery_text_file: Path | None = None
    payloads_file: Path | None = None
    _parsed_text: ParsedRecoveryText | None = PrivateAttr(default=None)

    def parsed_recovery_text(self, *, allow_unsigned: bool = False) -> ParsedRecoveryText:
        parsed = self._parsed_text
        if parsed is None or (parsed.text, parsed.allow_unsigned) != (
            self.recovery_text,
            allow_unsigned,
        ):
            parsed = ParsedRecoveryText.parse(self.recovery_text, allow_unsigned=allow_unsigned)
            self._parsed_text = parsed
        return parsed

    @property
    def external_recovery_text_file(self) -> Path | None:
        return self.recovery_text_file if not self.recovery_text else None

    def content_read_paths(
        self,
        *,
        auth_text_file: Path | None,
        auth_payloads_file: Path | None,
        content_paths: Sequence[Path] = (),
    ) -> tuple[Path, ...]:
        return self.recovery_read_paths(
            content_paths=content_paths,
            trailing_paths=(
                self.recovery_text_file,
                self.payloads_file,
                auth_text_file,
                auth_payloads_file,
            ),
        )

    def source_section(self, title: str, source_error: str | None, summary: str) -> TaskSection:
        status = (
            "blocked"
            if source_error is not None
            else "ready"
            if has_recovery_source(self)
            else "missing"
        )
        return TaskSection(
            key="source",
            title=title,
            status=status,
            summary="Pasted recovery text is not valid recovery text."
            if source_error is not None
            else summary,
            action_label="Load backup...",
        )

    def recovery_text_issues(
        self, code: str, *, allow_unsigned: bool = False
    ) -> tuple[TaskIssue, ...]:
        if (
            not self.recovery_text
            or self.parsed_recovery_text(allow_unsigned=allow_unsigned).error is None
        ):
            return ()
        return (
            TaskIssue(
                code=code,
                message="Pasted recovery text is not valid recovery text.",
                section="source",
            ),
        )

    def content_source_selection(
        self,
        *,
        auth_text_file: Path | None = None,
        auth_payloads_file: Path | None = None,
        allow_unsigned: bool = False,
    ) -> SourceSelection | None:
        return recovery_source_selection(
            issue_section="source",
            scan_paths=self.source_paths,
            recovery_text=self.recovery_text,
            recovery_text_file=self.recovery_text_file,
            payloads_file=self.payloads_file,
            auth_text_file=auth_text_file,
            auth_payloads_file=auth_payloads_file,
            config_path=self.config_path,
            allow_unsigned=allow_unsigned,
            parsed_text=self.parsed_recovery_text(allow_unsigned=allow_unsigned),
            session=self.recovery_session,
        )


def recovery_source_selection(
    *,
    issue_section: str,
    scan_paths: list[Path] | tuple[Path, ...] = (),
    recovery_text: str | None = None,
    recovery_text_file: Path | None = None,
    payloads_file: Path | None = None,
    auth_text_file: Path | None = None,
    auth_payloads_file: Path | None = None,
    config_path: Path | None = None,
    allow_unsigned: bool = False,
    parsed_text: ParsedRecoveryText | None = None,
    session: RecoverySession | None = None,
) -> SourceSelection | None:
    """Describe selected backup documents, payloads, and fallback text."""

    paths = tuple(scan_paths)
    sources: list[tuple[SourceKind, str, str]] = []
    if paths:
        sources.append(("scanned_pages", "Backup documents", _paths_source_summary(paths)))
    if recovery_text:
        sources.append(("recovery_text", "Recovery text", pasted_text_summary(recovery_text)))
    if recovery_text_file is not None:
        sources.append(("recovery_text", "Recovery text", display_path(recovery_text_file)))
    if payloads_file is not None:
        sources.append(("payload_files", "Backup payload file", display_path(payloads_file)))
    if not sources:
        return None
    source_kind, source_label, source_summary = sources[0]
    if len(sources) > 1:
        source_kind = "recovery_inputs"
        source_label = "Backup documents"
        source_summary = "; ".join(source[2] for source in sources)
    return SourceSelection(
        source_kind=source_kind,
        source_label=source_label,
        source_summary=source_summary,
        issue_section=issue_section,
        scan_paths=paths,
        recovery_text=recovery_text,
        recovery_text_file=recovery_text_file,
        payloads_file=payloads_file,
        auth_text_file=auth_text_file,
        auth_payloads_file=auth_payloads_file,
        config_path=config_path,
        allow_unsigned=allow_unsigned,
        parsed_text=parsed_text,
        session=session or RecoverySession(),
    )


def folder_or_scans_source_selection(
    *,
    issue_section: str,
    backup_folder: Path | None,
    scan_paths: list[Path] | tuple[Path, ...],
    config_path: Path | None = None,
    auth_text_file: Path | None = None,
    auth_payloads_file: Path | None = None,
    session: RecoverySession | None = None,
) -> SourceSelection | None:
    """Normalize the folder-or-scans source shape used by maintenance tasks."""

    paths = tuple(scan_paths)
    if (backup_folder is not None) == bool(paths):
        return None
    if backup_folder is not None:
        return SourceSelection(
            source_kind="backup_folder",
            source_label="Backup folder",
            source_summary=display_path(backup_folder),
            issue_section=issue_section,
            backup_folder=backup_folder,
            auth_text_file=auth_text_file,
            auth_payloads_file=auth_payloads_file,
            config_path=config_path,
            session=session or RecoverySession(),
        )
    return SourceSelection(
        source_kind="scanned_pages",
        source_label="Backup documents",
        source_summary=_paths_source_summary(paths),
        issue_section=issue_section,
        scan_paths=paths,
        auth_text_file=auth_text_file,
        auth_payloads_file=auth_payloads_file,
        config_path=config_path,
        session=session or RecoverySession(),
    )


def assess_source_request(request: SourceAssessmentRequest) -> SourceAssessment:
    """Inspect source documents through the existing recovery and extension planners."""

    try:
        _require_permission(request)
        with recovery_kdf_budget():
            inspection = inspect_recovery(_recovery_request(request), session=request.session)
            return _assessment_from_recovery(request, inspection)
    except WorkflowExecutionError as exc:
        return _failed_assessment(request, code=exc.code, message=exc.message)
    except PermissionError as exc:
        name = display_path(exc.filename) if exc.filename else "these files"
        return _failed_assessment(
            request,
            code="SOURCE_NOT_ALLOWED",
            message=f"Ethernity isn't allowed to read {name}. "
            "Allow it in your system, or copy the pages to another folder.",
        )
    except (OSError, RuntimeError, ValueError) as exc:
        return _failed_assessment(
            request,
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


def _require_permission(request: SourceAssessmentRequest) -> None:
    try:
        require_access(request.backup_folder, *request.scan_paths)
    except PermissionError:
        raise
    except OSError:
        return  # The core has its own words for a file that is gone or damaged.


def _recovery_request(request: SourceAssessmentRequest) -> RecoveryRequest:
    frames = ()
    if request.recovery_text:
        parsed = request.parsed_text or ParsedRecoveryText.parse(
            request.recovery_text, allow_unsigned=request.allow_unsigned
        )
        if parsed.text != request.recovery_text or parsed.allow_unsigned != request.allow_unsigned:
            raise ValueError("Parsed recovery text does not match the current source and policy.")
        frames = parsed.require_frames()
    return RecoveryRequest(
        config_path=request.config_path,
        frames=frames,
        recovery_text_file=request.recovery_text_file,
        payloads_file=request.payloads_file,
        scan_paths=(request.backup_folder,) if request.backup_folder else request.scan_paths,
        auth_text_file=request.auth_text_file,
        auth_payloads_file=request.auth_payloads_file,
        allow_unsigned=request.allow_unsigned,
    )


def _assessment_from_recovery(
    request: SourceAssessmentRequest,
    inspection: RecoveryInspection,
) -> SourceAssessment:
    source_frames = inspection.loaded_source.recovery_frames
    document_ids = {
        frame.doc_id for frame in source_frames if frame.frame_type == FrameType.MAIN_DOCUMENT
    }
    document_count = len(document_ids)
    issue = _first_source_issue(request, inspection.blocking_issues)
    root_known = document_count == 1 or inspection.decoded_import_session is not None
    identity = inspection.doc_id.hex() if root_known else ""
    noun = "document" if document_count == 1 else "documents"
    version_summary = f"{document_count} backup {noun} found"
    unlock = inspection.unlock
    auth_count = len(
        {
            frame.doc_id
            for frame in (*source_frames, *inspection.auth_frames)
            if frame.frame_type == FrameType.AUTH
        }
    )
    document_summary = (
        f"{document_count} complete backup {noun}; authentication found for {auth_count}"
    )
    return SourceAssessment(
        source_kind=request.source_kind,
        source_label=request.source_label,
        source_summary=request.source_summary,
        backup_identity=identity,
        version_summary=version_summary,
        issue=issue,
        document_summary=document_summary,
        unlock_summary=_source_unlock_summary(inspection),
        unlock_ready=unlock.satisfied,
        has_updates=document_count > 1,
        document_count=document_count,
        root_doc_hash=inspection.doc_hash.hex() if root_known else "",
    )


def _source_unlock_summary(inspection: RecoveryInspection) -> str:
    unlock = inspection.unlock
    count = unlock.validated_shard_count
    if unlock.mode != "shards":
        return "Enter a passphrase or load recovery sheets to unlock."
    threshold = unlock.required_shard_threshold
    if unlock.satisfied:
        return f"Recovery sheets ready: {count} validated."
    if threshold is not None:
        missing = max(0, threshold - count)
        if missing == 0:
            return "Recovery sheets found; resolve the document error before unlocking."
        noun = "sheet" if missing == 1 else "sheets"
        return f"Recovery sheets: {count} of {threshold} required. Load {missing} more {noun}."
    return "The loaded recovery sheets cannot unlock this backup."


def _first_source_issue(
    request: SourceAssessmentRequest,
    blockers: tuple[BlockingIssue, ...],
) -> TaskIssue | None:
    blocker = next((item for item in blockers if item.code not in _UNLOCK_ONLY_BLOCKERS), None)
    if blocker is None:
        return None
    return TaskIssue(
        code=blocker.code or "SOURCE_ASSESSMENT_FAILED",
        message=blocker.message or "The selected backup source is not usable.",
        section=request.issue_section,
    )


def _failed_assessment(
    request: SourceAssessmentRequest,
    *,
    code: str,
    message: str,
) -> SourceAssessment:
    return SourceAssessment(
        source_kind=request.source_kind,
        source_label=request.source_label,
        source_summary=request.source_summary,
        issue=TaskIssue(
            code=code,
            message=message or "The selected backup source could not be assessed.",
            section=request.issue_section,
        ),
    )


def _paths_source_summary(paths: tuple[Path, ...]) -> str:
    first_path = display_path(paths[0])
    if len(paths) == 1:
        return first_path
    return f"{len(paths)} items: {first_path} and {len(paths) - 1} more"


def _path_text(path: Path | None) -> str | None:
    return str(path) if path is not None else None
