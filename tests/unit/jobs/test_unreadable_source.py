"""A folder that may not be read is something to tell the user, not a crash."""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.rebuild.request import RebuildRequest
from ethernity.jobs.restore.service import RestoreRequest
from ethernity.jobs.shared.recovery.inputs import RecoveryInputs

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="needs a folder that can be closed"
)


@pytest.fixture
def page(tmp_path: Path) -> Iterator[Path]:
    """A page of a backup in a folder that nobody may open."""

    folder = tmp_path / "locked"
    folder.mkdir()
    page = folder / "page.png"
    page.write_bytes(b"page")
    folder.chmod(0o000)
    yield page
    folder.chmod(0o700)


@pytest.mark.parametrize("make", [RestoreRequest, AddFilesRequest, RebuildRequest])
def test_a_page_in_a_closed_folder_becomes_an_issue(page: Path, make) -> None:
    state = make(inputs=RecoveryInputs(source_paths=[page]))

    assessment = state.assess_source()

    assert assessment is not None
    assert assessment.issue is not None
    assert assessment.issue.code == "SOURCE_NOT_ALLOWED"
    assert assessment.issue.message.startswith("Ethernity isn't allowed to read ")
    assert "Errno" not in assessment.issue.message
    assert assessment.issue in state.issues()


def test_a_closed_backup_folder_becomes_an_issue(page: Path) -> None:
    assessment = RebuildRequest(backup_folder=page.parent).assess_source()

    assert assessment is not None
    assert assessment.issue is not None
    assert assessment.issue.code == "SOURCE_NOT_ALLOWED"


def test_it_is_read_again_once_the_folder_is_open(page: Path) -> None:
    state = RestoreRequest(inputs=RecoveryInputs(source_paths=[page]))
    state.assess_source()

    page.parent.chmod(0o700)

    assert state.current_source_assessment() is None
