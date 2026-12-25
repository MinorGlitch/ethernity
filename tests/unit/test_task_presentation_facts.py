from __future__ import annotations

from pathlib import Path

import pytest

from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.backup_facts import RecoveryMethod, SheetQuorum


@pytest.mark.parametrize(
    ("method", "expected"),
    [
        ("recommended_shards", SheetQuorum(2, 3)),
        ("custom_shards", SheetQuorum(3, 5)),
        ("single_phrase", None),
    ],
)
def test_selected_policy_drives_request_preview_workspace_and_review(
    method: RecoveryMethod,
    expected: SheetQuorum | None,
) -> None:
    state = BackupTaskState(
        input_paths=[Path("records.txt")],
        recovery_method="custom_shards",
        shard_threshold=3,
        shard_count=5,
    )
    state.recovery_method = method
    facts = state.facts()
    request = state.to_backup_request()
    assert facts.recovery == expected
    assert (request.shard_threshold, request.shard_count) == (
        (expected.required, expected.total) if expected is not None else (None, None)
    )
    assert facts.recovery_method == method
    if expected is None:
        assert facts.recovery_summary == "One recovery phrase"
        assert any(item.label == "One recovery phrase" for item in state.preview().items)
    else:
        assert f"any {expected.required} can restore" in facts.recovery_summary
        assert any(
            item.label == f"{expected.total} recovery sheets" for item in state.preview().items
        )
    # Switching policies preserves custom values for when the user returns to them.
    assert (state.shard_threshold, state.shard_count) == (3, 5)


@pytest.mark.parametrize(
    ("threshold", "count", "expected"),
    [(None, None, SheetQuorum(3, 5)), (2, 4, SheetQuorum(2, 4))],
)
def test_signing_sheet_counts_share_the_resolved_recovery_policy(
    threshold: int | None,
    count: int | None,
    expected: SheetQuorum,
) -> None:
    state = BackupTaskState(
        recovery_method="custom_shards",
        shard_threshold=3,
        shard_count=5,
        signing_key_mode="sharded",
        signing_key_shard_threshold=threshold,
        signing_key_shard_count=count,
    )
    facts = state.facts()
    assert facts.signing_recovery == expected
    assert any(
        item.label == f"{expected.total} signing-key recovery sheets"
        for item in state.preview().items
    )
    assert f"{expected.total} key sheets" in facts.signing_summary


def test_document_inventory_has_one_owner_for_all_presentations() -> None:
    state = BackupTaskState(recovery_method="single_phrase")
    facts = state.facts()
    expected = {doc.label for doc in facts.documents}
    assert expected <= {item.label for item in state.preview().items}
    assert not any("signing-key" in doc.label for doc in facts.documents)
    assert ("Document inventory" in expected) == facts.include_inventory


def test_inherited_signing_policy_is_not_reported_as_embedded() -> None:
    state = BackupTaskState(signing_key_mode=None)
    assert state.facts().signing_summary == "From settings"
    assert "From settings" in next(
        section.summary for section in state.sections() if section.key == "advanced"
    )


def test_invalid_separate_key_choice_is_not_described_as_embedded() -> None:
    state = BackupTaskState(recovery_method="single_phrase", signing_key_mode="sharded")
    assert "key sheets" in state.facts().signing_summary
    assert any(
        issue.code == "BACKUP_SIGNING_KEY_SHARDS_REQUIRE_RECOVERY_DOCS"
        for issue in state.validate_task().issues
    )
