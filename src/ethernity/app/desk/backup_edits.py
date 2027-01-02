"""New backup choices that change several request fields together."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from ethernity.app.desk import file_scan
from ethernity.crypto.passphrases import MNEMONIC_WORD_COUNTS
from ethernity.crypto.sharding import MAX_SHARES
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.shared.backup_facts import RECOMMENDED_RECOVERY, SheetQuorum, SigningKeyMode
from ethernity.jobs.shared.file_summary import absolute_path
from ethernity.jobs.shared.issues import JobIssue

_SIGNING_FIELDS = frozenset(
    {"signing_key_mode", "signing_key_shard_threshold", "signing_key_shard_count"}
)


def edit_files(
    request: BackupRequest, paths: tuple[Path, ...], include: bool | None
) -> JobIssue | None:
    """Apply picker additions, exclusions or tree toggles in order, preserving known file kinds."""
    for path in paths:
        marks = request.marked
        add = include if include is not None else file_scan.mark_state(path, marks) != "yes"
        try:
            marked = file_scan.add_mark(marks, path) if add else file_scan.remove_mark(marks, path)
        except (OSError, ValueError):
            return JobIssue(
                code="BACKUP_FOLDER_UNREADABLE",
                message="The folder around it can't be opened. Leave out the whole folder.",
                section="files",
            )
        files = set(map(absolute_path, request.input_paths))
        folders = set(map(absolute_path, request.input_dirs))
        folders.update(item for item in marked if item not in files and os.path.isdir(item))
        request.input_paths = [item for item in marked if item not in folders]
        request.input_dirs = [item for item in marked if item in folders]
    return None


def _refused(message: str) -> JobIssue:
    return JobIssue(code="BACKUP_CHOICE_REFUSED", message=message, section="recovery")


def _store(state: BackupRequest, message: str, **changes: object) -> JobIssue | None:
    """Check the whole choice before changing the live request. Errors may contain secrets."""
    try:
        checked = BackupRequest.model_validate({**state.model_dump(), **changes})
    except ValidationError:
        return _refused(message)
    # A sequence of validated assignments would expose invalid intermediate combinations.
    vars(state).update({name: getattr(checked, name) for name in changes})
    state.model_fields_set.update(changes)
    return None


def passphrase_problem(value: str) -> str | None:
    if not value:
        return "Type a passphrase first."
    try:
        value.encode()
    except UnicodeEncodeError:
        return "This passphrase has a character that can't be used."
    return None


def set_own_passphrase(state: BackupRequest, value: str | None) -> JobIssue | None:
    if value is not None and (problem := passphrase_problem(value)):
        return _refused(problem)
    return _store(
        state,
        "This passphrase has something in it that can't be printed. Change it, or make shards.",
        passphrase=value,
        passphrase_words=None,
    )


def set_passphrase_words(state: BackupRequest, words: int) -> JobIssue | None:
    *shorter, longest = MNEMONIC_WORD_COUNTS
    return _store(
        state,
        f"A passphrase has {', '.join(map(str, shorter))} or {longest} words.",
        passphrase=None,
        passphrase_words=words,
    )


def _quorum(needed: int, count: int) -> dict[str, object]:
    recommended = SheetQuorum(needed, count) == RECOMMENDED_RECOVERY
    return dict(
        recovery_method="recommended_shards" if recommended else "custom_shards",
        shard_threshold=needed,
        shard_count=count,
    )


def _signing(mode: SigningKeyMode, needed: int | None, count: int | None) -> dict[str, object]:
    return dict(
        signing_key_mode=mode,
        signing_key_shard_threshold=needed,
        signing_key_shard_count=count,
    )


@dataclass(slots=True)
class BackupEdits:
    """Remember choices temporarily unavailable while the desk has too few sheets.

    These belong to unfinished work on Home. Neither a worker nor the job needs them.
    """

    _needed: int | None = None
    _signing_needed: int | None = None
    _own_sheets: tuple[int | None, int | None] | None = None
    # When removing all sheets forces the key into the backup, restore its mode and
    # which fields were explicit so the others still follow changes to saved settings.
    _suspended: tuple[bool, frozenset[str]] | None = None

    def set_sheet_count(self, state: BackupRequest, count: int) -> JobIssue | None:
        if not 0 <= count <= MAX_SHARES:
            return _refused(f"Choose between 0 and {MAX_SHARES} shards.")
        recovery = state.facts().recovery
        needed = self._needed or (recovery.required if recovery else state.shard_threshold)
        if count == 0:
            suspended = self._suspended or (
                state.signing_key_mode == "sharded",
                _SIGNING_FIELDS & state.model_fields_set,
            )
            numbers = self._own_sheets or (
                state.signing_key_shard_threshold,
                state.signing_key_shard_count,
            )
            issue = _store(
                state,
                "Your own passphrase can't be printed as it is, so it needs shards.",
                recovery_method="single_phrase",
                shard_threshold=state.shard_threshold,
                shard_count=state.shard_count,
                **_signing("embedded", None, None),
            )
            if issue:
                return issue
            self._suspended = suspended
            self._own_sheets = numbers
        else:
            changes = _quorum(min(needed, count), count)
            if self._suspended and self._suspended[0]:
                changes.update(_signing("sharded", *(self._own_sheets or (None, None))))
            if issue := _store(state, "These shards can't be made.", **changes):
                return issue
            if self._suspended:
                restore, chosen = self._suspended
                state.model_fields_set.difference_update(_SIGNING_FIELDS - chosen)
                self._suspended = None
                if restore:
                    self._own_sheets = None
        self._needed = needed if needed > count else None
        return None

    def set_needed(self, state: BackupRequest, needed: int) -> JobIssue | None:
        recovery = state.facts().recovery
        if recovery is None:
            return _refused("Without shards there is nothing to choose.")
        if not 1 <= needed <= recovery.total:
            return _refused(f"Choose between 1 and {recovery.total} shards.")
        issue = _store(state, "These shards can't be made.", **_quorum(needed, recovery.total))
        if issue is None:
            self._needed = None
        return issue

    def set_signing_key(self, state: BackupRequest, mode: SigningKeyMode) -> JobIssue | None:
        if mode == "sharded" and state.facts().recovery is None:
            return _refused("Own shards for the signing key need passphrase shards too.")
        numbers = self._own_sheets or (
            state.signing_key_shard_threshold,
            state.signing_key_shard_count,
        )
        own = mode == "sharded"
        issue = _store(
            state,
            "These shards for the signing key can't be made.",
            **_signing(mode, *(numbers if own else (None, None))),
        )
        if issue is None:
            self._own_sheets = None if own else numbers
            self._suspended = None
        return issue

    def set_signing_sheet_count(self, state: BackupRequest, count: int) -> JobIssue | None:
        needed = self._signing_needed or state.facts().signing_quorum.required
        issue = _store(
            state,
            "These shards for the signing key can't be made.",
            **_signing("sharded", min(needed, count), count),
        )
        if issue is None:
            self._signing_needed = needed if needed > count else None
        return issue

    def set_signing_needed(self, state: BackupRequest, needed: int) -> JobIssue | None:
        issue = _store(
            state,
            "These shards for the signing key can't be made.",
            **_signing("sharded", needed, state.facts().signing_quorum.total),
        )
        if issue is None:
            self._signing_needed = None
        return issue
