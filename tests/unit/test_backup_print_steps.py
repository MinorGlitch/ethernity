"""Going to the next design or paper size that a backup can be printed in."""

from __future__ import annotations

import pytest

from ethernity.page_sizes import paper_size_names
from ethernity.tasks import backup
from ethernity.tasks.backup import BackupTaskState

DESIGNS = ("archive", "forge", "ledger", "sentinel")


def _only(monkeypatch: pytest.MonkeyPatch, *pairs: tuple[str, str]) -> None:
    """Let a backup be printed in these designs, each on its paper, and in no others."""

    def require(design: str, paper_size: str, **_kwargs: object) -> None:
        if (design, paper_size) not in pairs:
            raise ValueError("this design has no such page")

    monkeypatch.setattr(backup, "require_workflow_page_size", require)


def test_the_design_goes_round_in_both_directions() -> None:
    state = BackupTaskState(design="ledger")
    seen = []
    for step in (1, 1, 1, -1, -1):
        state.step_design(DESIGNS, step)
        seen.append(state.design)
    assert seen == ["sentinel", "archive", "forge", "archive", "sentinel"]


def test_the_paper_goes_through_every_size_and_back() -> None:
    state = BackupTaskState()
    started, seen = state.paper_size, []
    for _ in paper_size_names():
        state.next_paper()
        seen.append(state.paper_size)
    assert sorted(seen) == sorted(paper_size_names())
    assert seen[-1] == started


def test_what_can_not_be_printed_is_passed_over(monkeypatch: pytest.MonkeyPatch) -> None:
    first, *_, last = paper_size_names()
    _only(monkeypatch, ("archive", first), ("sentinel", first), ("archive", last))
    state = BackupTaskState(design="archive", paper_size=first)
    state.step_design(DESIGNS, 1)
    assert state.design == "sentinel"
    state.next_paper()
    assert state.paper_size == first
    state.step_design(DESIGNS, -1)
    assert state.design == "archive"
    state.next_paper()
    assert state.paper_size == last


def test_with_nowhere_to_go_nothing_counts_as_chosen(monkeypatch: pytest.MonkeyPatch) -> None:
    usual = BackupTaskState()
    _only(monkeypatch, (usual.design, usual.paper_size))
    state = BackupTaskState()
    state.step_design(DESIGNS, 1)
    state.next_paper()
    assert state == usual
    assert not state.model_fields_set


def test_a_design_that_is_no_longer_there_leads_to_the_first() -> None:
    state = BackupTaskState(design="sentinel")
    state.step_design(("archive", "forge"), 1)
    assert state.design == "archive"


def test_the_other_choices_stay_as_they_are() -> None:
    state = BackupTaskState(passphrase="kiwi", recovery_method="custom_shards", shard_count=5)
    state.step_design(DESIGNS, 1)
    state.next_paper()
    assert (state.passphrase, state.shard_count) == ("kiwi", 5)
