"""Going to the next design or paper size that a backup can be printed in."""

from __future__ import annotations

import pytest

from ethernity.app.desk.preferences import SettingsTaskState
from ethernity.app.desk.printing.choices import step_print_choice
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.shared import page_layout
from ethernity.page_sizes import paper_size_names

SETTINGS = SettingsTaskState(options={"render_styles": ("archive", "forge", "ledger", "sentinel")})


def _only(monkeypatch: pytest.MonkeyPatch, *pairs: tuple[str, str]) -> None:
    """Let a backup be printed in these designs, each on its paper, and in no others."""

    def require(design: str, paper_size: str, **_kwargs: object) -> None:
        if (design, paper_size) not in pairs:
            raise ValueError("this design has no such page")

    monkeypatch.setattr(page_layout, "require_workflow_page_size", require)


def test_the_design_goes_round_in_both_directions() -> None:
    state = BackupRequest(design="ledger")
    seen = []
    for step in (1, 1, 1, -1, -1):
        step_print_choice(state, SETTINGS, "design", step)
        seen.append(state.design)
    assert seen == ["sentinel", "archive", "forge", "archive", "sentinel"]


def test_the_paper_goes_through_every_size_and_back() -> None:
    state = BackupRequest()
    started, seen = state.paper_size, []
    for _ in paper_size_names():
        step_print_choice(state, SETTINGS, "paper_size", 1)
        seen.append(state.paper_size)
    assert sorted(seen) == sorted(paper_size_names())
    assert seen[-1] == started


def test_what_can_not_be_printed_is_passed_over(monkeypatch: pytest.MonkeyPatch) -> None:
    first, *_, last = paper_size_names()
    _only(monkeypatch, ("archive", first), ("sentinel", first), ("archive", last))
    state = BackupRequest(design="archive", paper_size=first)
    step_print_choice(state, SETTINGS, "design", 1)
    assert state.design == "sentinel"
    step_print_choice(state, SETTINGS, "paper_size", 1)
    assert state.paper_size == first
    step_print_choice(state, SETTINGS, "design", -1)
    assert state.design == "archive"
    step_print_choice(state, SETTINGS, "paper_size", 1)
    assert state.paper_size == last


def test_with_nowhere_to_go_nothing_counts_as_chosen(monkeypatch: pytest.MonkeyPatch) -> None:
    usual = BackupRequest()
    _only(monkeypatch, (usual.design, usual.paper_size))
    state = BackupRequest()
    step_print_choice(state, SETTINGS, "design", 1)
    step_print_choice(state, SETTINGS, "paper_size", 1)
    assert state == usual
    assert not state.model_fields_set


def test_a_design_that_is_no_longer_there_leads_to_the_first() -> None:
    state = BackupRequest(design="sentinel")
    settings = SettingsTaskState(options={"render_styles": ("archive", "forge")})
    step_print_choice(state, settings, "design", 1)
    assert state.design == "archive"


def test_the_other_choices_stay_as_they_are() -> None:
    state = BackupRequest(passphrase="kiwi", recovery_method="custom_shards", shard_count=5)
    step_print_choice(state, SETTINGS, "design", 1)
    step_print_choice(state, SETTINGS, "paper_size", 1)
    assert (state.passphrase, state.shard_count) == ("kiwi", 5)
