"""Backup reviews use the recovery choices resolved by the job."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.shared.backup_facts import RecoveryMethod, SheetQuorum
from ethernity.run import output
from ethernity.run.commands.backup import _confirm_backup


def _review(request: BackupRequest):
    with patch.object(output, "confirm") as confirm:
        _confirm_backup(request, preview=True, yes=False)
    review = confirm.call_args.kwargs
    sections = {title: (status, words) for title, status, words in review["sections"]}
    return sections, dict(review["items"])


@pytest.mark.parametrize(
    ("method", "expected"),
    [
        ("recommended_shards", SheetQuorum(2, 3)),
        ("custom_shards", SheetQuorum(3, 5)),
        ("single_phrase", None),
    ],
)
def test_selected_policy_drives_the_review(
    method: RecoveryMethod,
    expected: SheetQuorum | None,
) -> None:
    request = BackupRequest(
        input_paths=[Path("records.txt")],
        recovery_method="custom_shards",
        shard_threshold=3,
        shard_count=5,
    )
    request.recovery_method = method
    facts = request.facts()
    sections, items = _review(request)
    assert facts.recovery == expected
    assert facts.recovery_method == method
    if expected is None:
        assert sections["Recovery method"] == ("warning", "One recovery phrase")
        assert "One recovery phrase" in items
    else:
        assert f"any {expected.required} can restore" in sections["Recovery method"][1]
        assert f"{expected.total} shards" in items
    # Switching policies preserves custom values for when the user returns to them.
    assert (request.shard_threshold, request.shard_count) == (3, 5)


@pytest.mark.parametrize(
    ("threshold", "count", "expected"),
    [(None, None, SheetQuorum(3, 5)), (2, 4, SheetQuorum(2, 4)), (3, 5, SheetQuorum(3, 5))],
)
def test_signing_sheet_counts_share_the_resolved_recovery_policy(
    threshold: int | None,
    count: int | None,
    expected: SheetQuorum,
) -> None:
    request = BackupRequest(
        recovery_method="custom_shards",
        shard_threshold=3,
        shard_count=5,
        signing_key_mode="sharded",
        signing_key_shard_threshold=threshold,
        signing_key_shard_count=count,
    )
    sections, items = _review(request)
    assert request.facts().signing_recovery == expected
    assert f"{expected.total} signing-key shards" in items
    assert (
        f"{expected.total} key shards; any {expected.required} can recover the key"
        in sections["Advanced"][1]
    )


def test_document_inventory_follows_the_job() -> None:
    request = BackupRequest(recovery_method="single_phrase")
    _, items = _review(request)
    assert not any("signing-key" in label for label in items)
    assert ("Document inventory" in items) == request.facts().include_inventory


def test_inherited_signing_policy_is_not_reported_as_embedded() -> None:
    sections, _ = _review(BackupRequest(signing_key_mode=None))
    assert sections["Advanced"] == ("optional", "From settings")


def test_invalid_separate_key_choice_is_not_described_as_embedded() -> None:
    request = BackupRequest(recovery_method="single_phrase", signing_key_mode="sharded")
    sections, _ = _review(request)
    assert sections["Advanced"][0] == "blocked"
    assert "key shards" in sections["Advanced"][1]
    assert any(
        issue.code == "BACKUP_SIGNING_KEY_SHARDS_REQUIRE_RECOVERY_DOCS"
        for issue in request.issues()
    )
