from __future__ import annotations

import hashlib
import os
import stat
from collections.abc import Iterable
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Literal, Self, TypedDict

from pydantic import BaseModel, Field, PrivateAttr

from ethernity.config import resolve_config_snapshot_path
from ethernity.crypto.age_policy import recovery_kdf_budget
from ethernity.encoding.framing import FrameType
from ethernity.jobs.shared import issue_codes
from ethernity.jobs.shared.file_summary import display_path
from ethernity.jobs.shared.inspection import BlockingIssue
from ethernity.jobs.shared.issues import TaskIssue
from ethernity.jobs.shared.recovery.models import RecoveryInspection
from ethernity.jobs.shared.recovery.planning import inspect_from_request as inspect_recovery
from ethernity.jobs.shared.recovery.recovery_inputs import ParsedRecoveryText
from ethernity.jobs.shared.recovery.session import RecoverySession
from ethernity.jobs.shared.requests import RecoveryRequest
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
    """Immutable user selections. Capturing these performs no filesystem reads."""

    source_kind: SourceKind
    backup_folder: Path | None = None
    scan_paths: tuple[Path, ...] = ()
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

    key: str = field(init=False)

    def __post_init__(self) -> None:
        # Distinguish the role of each path, including an empty slot. Identical reviewed
        # configuration files at different temporary paths must still share a revision.
        paths = (
            self.backup_folder,
            *self.scan_paths,
            self.recovery_text_file,
            self.payloads_file,
            self.auth_text_file,
            self.auth_payloads_file,
        )
        try:
            config = resolve_config_snapshot_path(self.config_path).read_bytes()
        except OSError as exc:
            config = f"{type(exc).__name__}:{exc}".encode()
        selected = (
            self.source_kind,
            paths,
            self.parsed_text.text if self.parsed_text else None,
            self.allow_unsigned,
            _files_version(paths),
            hashlib.sha256(config).digest(),
        )
        object.__setattr__(self, "key", hashlib.sha256(repr(selected).encode()).hexdigest())


@dataclass(frozen=True, slots=True)
class SourceAssessment:
    """Decoded source details and errors found without writing any data."""

    issue: TaskIssue | None = None
    unlock_ready: bool = False
    has_updates: bool = False


@dataclass(frozen=True, slots=True)
class _SourceAssessmentCache:
    key: str
    assessment: SourceAssessment


class RecoveryUnlockRequestFields(TypedDict):
    passphrase: str | None
    shard_scan_paths: tuple[Path, ...]
    shard_payload_files: tuple[Path, ...]
    auth_text_file: Path | None
    auth_payloads_file: Path | None


class RecoveryTaskState(BaseModel):
    """Input selections shared by tasks that read and unlock an existing backup."""

    source_paths: list[Path] = Field(default_factory=list)
    config_path: Path | None = None
    passphrase: str | None = Field(default=None, repr=False)
    recovery_documents: list[Path] = Field(default_factory=list)
    recovery_payload_files: list[Path] = Field(default_factory=list)
    expected_head_doc_hash: str | None = None
    auth_text_file: Path | None = None
    auth_payloads_file: Path | None = None

    _source_assessment_cache: _SourceAssessmentCache | None = PrivateAttr(default=None)
    _recovery_session: RecoverySession = PrivateAttr(default_factory=RecoverySession)

    def follow_backup(self, number: int) -> None:
        """Drop what was chosen for another backup. Each one that is opened has its own number."""

    def unlock_request_fields(self) -> RecoveryUnlockRequestFields:
        return RecoveryUnlockRequestFields(
            passphrase=self.passphrase,
            shard_scan_paths=tuple(self.recovery_documents),
            shard_payload_files=tuple(self.recovery_payload_files),
            auth_text_file=self.auth_text_file,
            auth_payloads_file=self.auth_payloads_file,
        )

    @property
    def recovery_session(self) -> RecoverySession:
        return self._recovery_session

    def use_recovery_session(self, session: RecoverySession) -> None:
        self._recovery_session = session

    def validated_snapshot(self) -> Self:
        """Check mutable fields once and keep them independent of later progress callbacks."""

        snapshot = self.model_validate(self.model_dump(warnings=False), strict=True)
        snapshot._recovery_session = self._recovery_session
        snapshot._source_assessment_cache = self._source_assessment_cache
        return snapshot

    def source_selection(self) -> SourceSelection | None:
        raise NotImplementedError

    def source_assessment_request(self) -> SourceAssessmentRequest | None:
        selection = self.source_selection()
        return selection.snapshot() if selection is not None else None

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
        issues: tuple[TaskIssue, ...] | list[TaskIssue],
    ) -> tuple[TaskIssue, ...]:
        """Append the current source issue without duplicating an existing task issue."""

        merged = list(issues)
        assessment = self.current_source_assessment()
        issue = assessment.issue if assessment is not None else None
        if issue is not None and not any(existing.code == issue.code for existing in merged):
            merged.insert(0, issue)
        return tuple(merged)


class ContentRecoveryTaskState(RecoveryTaskState):
    """Recovery tasks supporting scanned pages, fallback text, and exported payloads."""

    recovery_text: str | None = Field(default=None, repr=False)
    recovery_text_file: Path | None = None
    payloads_file: Path | None = None
    _parsed_text: ParsedRecoveryText | None = PrivateAttr(default=None)

    def validated_snapshot(self) -> Self:
        snapshot = super().validated_snapshot()
        snapshot._parsed_text = self._parsed_text
        return snapshot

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

    def source_selection(self) -> SourceSelection | None:
        return self.content_source_selection(allow_unsigned=False)

    def content_source_selection(self, *, allow_unsigned: bool) -> SourceSelection | None:
        kinds: list[SourceKind] = []
        if self.source_paths:
            kinds.append("scanned_pages")
        if self.recovery_text:
            kinds.append("recovery_text")
        if self.recovery_text_file is not None:
            kinds.append("recovery_text")
        if self.payloads_file is not None:
            kinds.append("payload_files")
        if not kinds:
            return None
        return SourceSelection(
            source_kind=kinds[0] if len(kinds) == 1 else "recovery_inputs",
            scan_paths=tuple(self.source_paths),
            recovery_text_file=self.recovery_text_file,
            payloads_file=self.payloads_file,
            auth_text_file=self.auth_text_file,
            auth_payloads_file=self.auth_payloads_file,
            config_path=self.config_path,
            allow_unsigned=allow_unsigned,
            parsed_text=self.parsed_recovery_text(allow_unsigned=allow_unsigned),
            session=self.recovery_session,
        )


def folder_or_scans_source_selection(
    *,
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
    return SourceSelection(
        source_kind="backup_folder" if backup_folder is not None else "scanned_pages",
        backup_folder=backup_folder,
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


def _require_permission(request: SourceAssessmentRequest) -> None:
    try:
        require_access(request.backup_folder, *request.scan_paths)
    except PermissionError:
        raise
    except OSError:
        return  # The core has its own words for a file that is gone or damaged.


def _recovery_request(request: SourceAssessmentRequest) -> RecoveryRequest:
    frames = ()
    if parsed := request.parsed_text:
        if parsed.allow_unsigned != request.allow_unsigned:
            raise ValueError("Parsed recovery text does not match the current policy.")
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


def _first_source_issue(blockers: tuple[BlockingIssue, ...]) -> TaskIssue | None:
    blocker = next((item for item in blockers if item.code not in _UNLOCK_ONLY_BLOCKERS), None)
    if blocker is None:
        return None
    return TaskIssue(
        code=blocker.code or "SOURCE_ASSESSMENT_FAILED",
        message=blocker.message or "The selected backup source is not usable.",
        section="source",
    )


def _failed_assessment(*, code: str, message: str) -> SourceAssessment:
    return SourceAssessment(
        issue=TaskIssue(
            code=code,
            message=message or "The selected backup source could not be assessed.",
            section="source",
        ),
    )
