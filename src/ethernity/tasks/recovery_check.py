"""Check generated documents by recovering their scanned data into temporary storage."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from tempfile import TemporaryDirectory

from ethernity.core.execution_control import cancellation_point
from ethernity.crypto.sharding import recover_passphrase
from ethernity.tasks.run_ending import error_words
from ethernity.tasks.run_progress import KeyTest, TellKeyTest
from ethernity.tasks.shown_text import shown_text
from ethernity.workflows.execution import WorkflowExecutionError, inspect_recovery
from ethernity.workflows.recovery.models import RecoveryInspection
from ethernity.workflows.recovery.planning import plan_from_inspection
from ethernity.workflows.recovery.service import execute_recover_plan
from ethernity.workflows.recovery.session import RecoverySession
from ethernity.workflows.shared import issue_codes
from ethernity.workflows.shared.inspection import BlockingIssue
from ethernity.workflows.shared.requests import RecoveryRequest

__all__ = [
    "FailedCheck",
    "GeneratedRecoveryCheckError",
    "GeneratedRecoveryCheckRequest",
    "GeneratedRecoveryCheckResult",
    "GeneratedRecoveryPassphraseRefused",
    "GeneratedRecoveryPassphraseRequired",
    "check_generated_recovery",
    "explain_failed_check",
]

# What reading and opening a backup raises on purpose. Only the words of these can be shown.
_EXPECTED = (OSError, LookupError, RuntimeError, TypeError, ValueError, WorkflowExecutionError)
# The core has no type for this one, and says it alone or for each part of a backup with updates.
_WRONG_PASSPHRASE = "decryption failed"
_WRONG_SHEETS = "A shard among the PDFs can't be used with this backup."


@dataclass(frozen=True, slots=True)
class GeneratedRecoveryCheckRequest:
    documents: tuple[Path, ...]
    passphrase: str | None = field(default=None, repr=False)
    config_path: Path | None = None
    expected_head_doc_hash: str | None = None
    # It can hold a passphrase as well.
    base_request: RecoveryRequest | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class GeneratedRecoveryCheckResult:
    """What came out. ``files`` has the path and the size of each file."""

    file_count: int
    total_bytes: int
    recovery_sheet_count: int
    files: tuple[tuple[str, int], ...] = field(default=(), repr=False)


class GeneratedRecoveryPassphraseRequired(ValueError):
    """The supplied documents require the passphrase printed in the recovery document."""


class GeneratedRecoveryPassphraseRefused(ValueError):
    """The documents are whole, and the passphrase does not open them."""


class GeneratedRecoveryCheckError(ValueError):
    """The documents do not open the backup. ``words`` say why, for the user."""

    def __init__(self, message: str, words: str) -> None:
        super().__init__(message)
        self.words = words


@dataclass(frozen=True, slots=True)
class FailedCheck:
    """Why a check failed, for the user. ``detail`` is what the error says, if it can be shown.

    ``not_tested`` is True when the check could not do its work. Then nobody knows more about the
    documents than before.
    """

    words: str
    detail: str | None = None
    not_tested: bool = False


def explain_failed_check(
    error: BaseException | None,
    request: GeneratedRecoveryCheckRequest | None = None,
    *,
    typed: str | None = None,
) -> FailedCheck:
    """Say in plain words why ``check_generated_recovery`` raised ``error``.

    ``request`` is what was checked, and None when making it failed. ``typed`` is a passphrase that
    can be in the error as well. A detail with a passphrase in it is left out.
    """

    detail = None
    if isinstance(error, _EXPECTED):
        used = (request.passphrase, _earlier(request).passphrase) if request is not None else ()
        detail = error_words(error, (typed, *used))
    if (obstacle := _obstacle(error, request)) is not None:
        return FailedCheck(obstacle, detail, not_tested=True)
    return FailedCheck(_reason(error), detail)


def _obstacle(
    error: BaseException | None, request: GeneratedRecoveryCheckRequest | None
) -> str | None:
    """What kept the check from its work. None when it is the documents that failed."""

    if request is not None:
        # Unlike the checks of Path, this one answers also when the access to a folder was lost.
        lost = [path.name for path in request.documents if not os.access(path, os.R_OK)]
        if lost:
            what = shown_text(lost[0]) if len(lost) == 1 else f"{len(lost)} of the PDFs"
            return f"{what} can't be read any more. Is the drive still connected?"
        if not all(os.access(path, os.R_OK) for path in _earlier(request).scan_paths):
            return (
                "The PDFs of the backup before this update are needed too, "
                "and some can't be read any more."
            )
    if isinstance(error, OSError):
        return "The computer couldn't read or write a file, so this says nothing about the PDFs."
    return None


def _reason(error: BaseException | None) -> str:
    if isinstance(error, GeneratedRecoveryCheckError):
        return error.words
    if isinstance(error, GeneratedRecoveryPassphraseRefused):
        return "The passphrase of this backup doesn't open the PDFs."
    if getattr(error, "code", None) == issue_codes.RECOVERY_HEAD_UNTRUSTED:
        return "The PDFs hold another version than the one that was just saved."
    return "The backup can't be opened with these PDFs."


def _earlier(request: GeneratedRecoveryCheckRequest) -> RecoveryRequest:
    return request.base_request or RecoveryRequest()


def _tell_nobody(_: KeyTest) -> None:
    """For a check that nobody watches."""


def check_generated_recovery(
    request: GeneratedRecoveryCheckRequest,
    *,
    session: RecoverySession | None = None,
    tell: TellKeyTest = _tell_nobody,
) -> GeneratedRecoveryCheckResult:
    """Scan and recover supplied documents without retaining recovered plaintext.

    ``tell`` hears of each part of the check that has passed. A sheet has passed once the
    passphrase was put together from it, so one that was only read is not told.
    """

    if not request.documents:
        raise ValueError("Choose backup documents to check.")
    cancellation_point()
    session = session or RecoverySession()
    base = _earlier(request)
    config_path = request.config_path if request.config_path is not None else base.config_path
    expected_head = (
        request.expected_head_doc_hash
        if request.expected_head_doc_hash is not None
        else base.expected_head_doc_hash
    )
    inspection_request = replace(
        base,
        config_path=config_path,
        scan_paths=(*base.scan_paths, *request.documents),
        passphrase=None,
        expected_head_doc_hash=expected_head,
        output_path=None,
        allow_unsigned=False,
    )
    inspection = inspect_recovery(inspection_request, session=session)
    has_sheets = inspection.unlock.mode == "shards"
    passphrase = request.passphrase if request.passphrase is not None else base.passphrase
    if not has_sheets and passphrase:
        with _telling_a_wrong_passphrase():
            inspection = inspect_recovery(
                replace(inspection_request, passphrase=passphrase), session=session
            )
            _require_ready_inspection(inspection)
    else:
        _require_ready_inspection(inspection)
    test = KeyTest()
    if has_sheets:
        inspection = _minimum_root_sheet_quorum(inspection)
        for sheet in inspection.unlock.validated_shards:
            test = replace(test, sheets=(*test.sheets, sheet.payload.share_index))
            tell(test)
        test = replace(test, key_is_back=True)
        tell(test)
    cancellation_point()

    with TemporaryDirectory(prefix="ethernity-recovery-check-") as temporary_directory:
        plan = plan_from_inspection(
            inspection,
            replace(inspection_request, output_path=Path(temporary_directory) / "recovered"),
        )
        with _telling_a_wrong_passphrase():
            recovered = execute_recover_plan(plan, session=session)
        cancellation_point()
        if not recovered.written_paths:
            raise GeneratedRecoveryCheckError(
                "No files were recovered from the supplied documents.",
                "The backup opens, but no files come out of it.",
            )
        tell(replace(test, backup_is_open=True))
        return GeneratedRecoveryCheckResult(
            file_count=len(recovered.written_paths),
            total_bytes=sum(Path(path).stat().st_size for path in recovered.written_paths),
            recovery_sheet_count=len(inspection.source.shard_frames) if has_sheets else 0,
            files=tuple((entry.path, len(data)) for entry, data in recovered.extracted),
        )


@contextmanager
def _telling_a_wrong_passphrase() -> Iterator[None]:
    try:
        yield
    except ValueError as error:
        if _WRONG_PASSPHRASE not in str(error):
            raise
        raise GeneratedRecoveryPassphraseRefused(str(error)) from error


def _require_ready_inspection(inspection: RecoveryInspection) -> None:
    other_issues = [
        issue
        for issue in inspection.blocking_issues
        if issue.code != issue_codes.PASSPHRASE_REQUIRED
    ]
    if other_issues:
        raise _issue_error(other_issues[0], inspection.unlock.required_shard_threshold)
    if inspection.unlock.mode == "missing":
        raise GeneratedRecoveryPassphraseRequired(
            "Enter the passphrase printed in the recovery document to check these PDFs."
        )
    if not inspection.unlock.satisfied:
        raise GeneratedRecoveryCheckError(
            "The supplied shards cannot unlock this backup.", _WRONG_SHEETS
        )


def _issue_error(issue: BlockingIssue, needed: int | None) -> ValueError:
    match issue.code:
        case issue_codes.PASSPHRASE_SHARDS_UNDER_QUORUM:
            return GeneratedRecoveryCheckError(issue.message, _too_few_sheets(needed))
        case issue_codes.PASSPHRASE_SHARDS_INVALID:
            return GeneratedRecoveryCheckError(issue.message, _WRONG_SHEETS)
    return ValueError(issue.message)


def _too_few_sheets(needed: int | None) -> str:
    if needed is None:
        return "There are not enough shards among the PDFs to open the backup."
    return f"It takes {needed} shards to open the backup, and there are not that many."


def _minimum_root_sheet_quorum(inspection: RecoveryInspection) -> RecoveryInspection:
    threshold = inspection.unlock.required_shard_threshold
    if threshold is None:
        raise ValueError("The shard quorum could not be determined.")
    sheets = sorted(
        (
            item
            for item in inspection.unlock.validated_shards
            if item.frame.doc_id == inspection.doc_id
            and item.payload.doc_hash == inspection.doc_hash
        ),
        key=lambda item: item.payload.share_index,
    )
    if len(sheets) < threshold:
        raise GeneratedRecoveryCheckError(
            f"Need at least {threshold} shards bound to the root backup.",
            _too_few_sheets(threshold),
        )
    selected = sheets[:threshold]
    # Every supplied sheet was checked above. Actually reconstruct with only the
    # minimum quorum, so a saved phrase or extra sheets cannot mask a failed check.
    passphrase = recover_passphrase([item.payload for item in selected], verify_signatures=False)
    if passphrase != inspection.unlock.resolved_passphrase:
        raise GeneratedRecoveryCheckError(
            "The minimum shard quorum recovered a different passphrase.", _WRONG_SHEETS
        )
    return replace(
        inspection,
        source=replace(inspection.source, shard_frames=tuple(item.frame for item in selected)),
        unlock=replace(
            inspection.unlock,
            validated_shards=tuple(selected),
            validated_shard_count=len(selected),
            resolved_passphrase=passphrase,
        ),
    )
