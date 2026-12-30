from __future__ import annotations

import pytest
from pydantic import BaseModel, ValidationError

from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.kit.service import KitRequest
from ethernity.jobs.rebuild.request import RebuildRequest
from ethernity.jobs.replace.request import ReplacementRecoveryRequest

_TASK_STATE_TYPES: tuple[type[BaseModel], ...] = (
    BackupRequest,
    AddFilesRequest,
    RebuildRequest,
    ReplacementRecoveryRequest,
    KitRequest,
)


@pytest.mark.parametrize("state_type", _TASK_STATE_TYPES)
def test_task_paper_sizes_normalize_on_load_assignment_and_json_round_trip(
    state_type: type[BaseModel],
) -> None:
    state = state_type.model_validate({"paper_size": " letter "})

    assert state.model_dump()["paper_size"] == "LETTER"
    state.paper_size = " a4 "
    assert state.model_dump()["paper_size"] == "A4"

    restored = state_type.model_validate_json(state.model_dump_json())
    assert restored.model_dump()["paper_size"] == "A4"


def test_task_paper_sizes_reject_unregistered_names() -> None:
    with pytest.raises(ValidationError, match="unknown paper size"):
        AddFilesRequest.model_validate({"paper_size": "TABLOID"})


def test_add_files_preserves_unspecified_paper_size() -> None:
    assert AddFilesRequest(paper_size=None).paper_size is None
