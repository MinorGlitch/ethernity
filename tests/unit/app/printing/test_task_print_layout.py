from __future__ import annotations

from pathlib import Path

import pytest

from ethernity.app.desk.preferences import SettingsTaskState
from ethernity.app.desk.printing.choices import step_print_choice
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.rebuild.request import RebuildRequest
from ethernity.jobs.shared import page_layout
from ethernity.jobs.shared.recovery.inputs import RecoveryInputs
from ethernity.jobs.shared.recovery.source_assessment import SourceAssessment


def test_print_layout_changes_are_validated_as_a_pair(monkeypatch: pytest.MonkeyPatch) -> None:
    def require_pair(design: str, paper: str, **_kwargs: object) -> None:
        if (paper, design) not in {("A4", "archive"), ("LETTER", "forge")}:
            raise ValueError("Unsupported paper and design combination")

    monkeypatch.setattr(page_layout, "require_workflow_page_size", require_pair)
    for paper, design in (("LETTER", "forge"), ("A4", "archive")):
        state = BackupRequest(paper_size=paper, design=design)
        assert (state.paper_size, state.design) == (paper, design)
    with pytest.raises(ValueError, match="Unsupported paper and design"):
        BackupRequest(paper_size="LETTER", design="archive")


def test_paper_override_keeps_design_inherited() -> None:
    state = BackupRequest()
    step_print_choice(state, SettingsTaskState(), "paper_size", 1)
    assert state.model_fields_set == {"paper_size"}


def test_print_edit_preserves_current_decoded_source_details() -> None:
    state = RebuildRequest(inputs=RecoveryInputs(source_paths=[Path("backup.pdf")]))
    request = state.source_assessment_request()
    assert request is not None
    assessment = SourceAssessment(
        has_updates=True,
    )
    assert state.store_source_assessment(request, assessment)
    step_print_choice(state, SettingsTaskState(), "paper_size", 1)
    assert state.paper_size == "LETTER"
    assert state.current_source_assessment() is assessment
