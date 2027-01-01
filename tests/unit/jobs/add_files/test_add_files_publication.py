# Copyright (C) 2026 Alex Stoyanov
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License along with this program.
# If not, see <https://www.gnu.org/licenses/>.

from __future__ import annotations

from pathlib import Path

import pytest

from ethernity import publication
from ethernity.core.execution_control import (
    ExecutionControl,
    OperationCancelled,
    execution_session,
)
from ethernity.jobs.add_files import execution
from ethernity.jobs.add_files.document_validation import validate_main_document
from ethernity.jobs.add_files.errors import AddFilesError
from ethernity.jobs.add_files.models import (
    ExtensionPublication,
    ExtensionRenderResult,
)
from ethernity.jobs.shared import events, issue_codes

pytestmark = pytest.mark.slow


def test_execute_publishes_assessed_payload_after_source_is_removed(
    assessed: execution.AssessedAddFilesRun, tmp_path: Path
) -> None:
    request = assessed.prepared.request
    assert request.inputs.payloads_file is not None
    request.inputs.payloads_file.unlink()
    request.input_paths[0].unlink()
    result = execution.execute_assessed_add_files(assessed)
    assert result.final_dir == tmp_path / "chosen-output"
    assert result.doc_hash == assessed.encrypted.doc_hash
    validate_main_document(
        path=result.qr_document_path,
        expected_doc_id=assessed.encrypted.doc_id,
        expected_doc_hash=assessed.encrypted.doc_hash,
        expected_sign_pub=assessed.prepared.source.trust.sign_pub,
        require_auth=True,
    )
    assert result.recovery_document_path.is_file()
    assert sorted(path.name for path in tmp_path.iterdir()) == ["chosen-output"]


@pytest.mark.parametrize("phase", [events.Phase.VALIDATE, events.Phase.SAVE])
def test_update_cancellation_respects_publication_boundary(
    assessed: execution.AssessedAddFilesRun,
    tmp_path: Path,
    phase: events.Phase,
) -> None:
    control = ExecutionControl()
    accepted = []

    def cancel_at_phase(event: events.Event) -> None:
        if event is phase:
            accepted.append(control.request_cancel())

    with execution_session(control), events.event_session(cancel_at_phase):
        if phase is events.Phase.SAVE:
            result = execution.execute_assessed_add_files(assessed)
            assert result.qr_document_path.is_file()
            assert accepted == [False]
            assert sorted(path.name for path in tmp_path.iterdir()) == [
                "carrier.txt",
                "chosen-output",
                "source.txt",
            ]
        else:
            with pytest.raises(OperationCancelled):
                execution.execute_assessed_add_files(assessed)
            assert accepted == [True]
            assert sorted(path.name for path in tmp_path.iterdir()) == ["carrier.txt", "source.txt"]


def test_execute_refuses_output_created_after_assessment(
    assessed: execution.AssessedAddFilesRun,
    tmp_path: Path,
) -> None:
    output = tmp_path / "chosen-output"
    output.mkdir()
    user_file = output / "user.txt"
    user_file.write_bytes(b"keep this")
    heard: list[events.Event] = []
    with events.event_session(heard.append), pytest.raises(AddFilesError) as caught:
        execution.execute_assessed_add_files(assessed)
    assert caught.value.code == issue_codes.EXTENSION_PUBLISH_TARGET_INVALID
    assert events.Phase.RENDER not in heard
    assert user_file.read_bytes() == b"keep this"


def test_execute_rechecks_rebuild_capacity_before_rendering_or_creating_output(
    assessed: execution.AssessedAddFilesRun,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def reject_capacity(*_args: object) -> None:
        raise AddFilesError(
            code=issue_codes.ADD_FILES_NOT_REBUILDABLE,
            message="updated state exceeds standalone capacity",
        )

    monkeypatch.setattr(execution, "require_rebuildable_result", reject_capacity)
    heard: list[events.Event] = []
    with events.event_session(heard.append), pytest.raises(AddFilesError) as caught:
        execution.execute_assessed_add_files(assessed)
    assert caught.value.code == issue_codes.ADD_FILES_NOT_REBUILDABLE
    assert events.Phase.RENDER not in heard
    assert sorted(path.name for path in tmp_path.iterdir()) == ["carrier.txt", "source.txt"]


def test_destination_collision_during_render_preserves_competing_output(
    assessed: execution.AssessedAddFilesRun,
    tmp_path: Path,
) -> None:
    output = tmp_path / "chosen-output"

    def create_competing_output(event: events.Event) -> None:
        if event is not events.Phase.PUBLISH:
            return
        output.mkdir()
        (output / "user.txt").write_bytes(b"another publication")

    with (
        events.event_session(create_competing_output),
        pytest.raises(ValueError, match="final directory already exists"),
    ):
        execution.execute_assessed_add_files(assessed)
    assert (output / "user.txt").read_bytes() == b"another publication"
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "carrier.txt",
        "chosen-output",
        "source.txt",
    ]


def test_publication_rejects_carrier_change_after_validation_snapshot(
    assessed: execution.AssessedAddFilesRun,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    validate = execution.validate_staged_extension_documents

    def change_carrier(plan: ExtensionPublication, rendered: ExtensionRenderResult) -> None:
        validate(plan, rendered)
        plan.paths.qr_document_path.write_bytes(b"changed after snapshot")

    monkeypatch.setattr(execution, "validate_staged_extension_documents", change_carrier)
    with pytest.raises(ValueError, match="staged files changed before promotion"):
        execution.execute_assessed_add_files(assessed)
    assert not (tmp_path / "chosen-output").exists()
    assert sorted(path.name for path in tmp_path.iterdir()) == ["carrier.txt", "source.txt"]


def test_extension_publication_requires_durable_output(
    assessed: execution.AssessedAddFilesRun,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def fail_sync(_fd: int) -> None:
        raise OSError("sync unavailable")

    monkeypatch.setattr(publication.os, "fsync", fail_sync)
    with pytest.raises(OSError, match="sync unavailable"):
        execution.execute_assessed_add_files(assessed)
    assert not (tmp_path / "chosen-output").exists()
    assert sorted(path.name for path in tmp_path.iterdir()) == ["carrier.txt", "source.txt"]
