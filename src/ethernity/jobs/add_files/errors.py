"""Typed Add Files workflow failures independent of adapter serialization."""

from __future__ import annotations

from ethernity.jobs.shared import issue_codes
from ethernity.jobs.shared.issues import JobIssue


class AddFilesError(Exception):
    """Raised when Add Files cannot produce a valid result."""

    def __init__(
        self,
        *,
        code: str,
        message: str,
        details: dict[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}

    @property
    def issue(self) -> JobIssue:
        return JobIssue(
            code=self.code,
            message=self.message,
            section=_assessment_issue_section(self.code, self.details),
        )


def _assessment_issue_section(code: str, details: dict[str, object]) -> str:
    if code in {
        issue_codes.DELETE_NOT_SUPPORTED,
        issue_codes.ADD_FILES_INPUT_REQUIRED,
        issue_codes.ADD_FILES_NO_CHANGES,
        issue_codes.ADD_FILES_NOT_REBUILDABLE,
        issue_codes.EXTENSION_TOO_LARGE,
    }:
        return "files"
    if code in {issue_codes.EXTENSION_PUBLISH_TARGET_INVALID, issue_codes.OUTPUT_REQUIRED}:
        return "output"
    if code == issue_codes.RECOVERY_HEAD_UNTRUSTED and (
        "expected_head_doc_hash" in details or "freshness_scope" in details
    ):
        return "freshness"
    return "source"
