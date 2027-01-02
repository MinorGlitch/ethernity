from __future__ import annotations

import pytest
from pydantic import ValidationError

from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.backup.request import BackupRequest


@pytest.mark.parametrize("state_type", [BackupRequest, AddFilesRequest])
def test_explicit_and_inherited_paper_sizes_normalize_on_load_and_edit(state_type) -> None:
    state = state_type(paper_size=" letter ")
    assert state.paper_size == "LETTER"
    state.paper_size = " a4 "
    assert state.paper_size == "A4"


def test_task_paper_sizes_reject_unregistered_names() -> None:
    with pytest.raises(ValidationError, match="unknown paper size"):
        AddFilesRequest.model_validate({"paper_size": "TABLOID"})


def test_add_files_preserves_unspecified_paper_size() -> None:
    assert AddFilesRequest(paper_size=None).paper_size is None
