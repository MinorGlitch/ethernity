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
from ethernity.jobs.add_files.errors import AddFilesError
from ethernity.jobs.add_files.models import (
    ExtensionOutputSettings,
    ExtensionPublication,
    ExtensionRenderResult,
)
from ethernity.jobs.add_files.prepare import prepare_add_files_run
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.shared import events, issue_codes
from tests.support.backups import frame


@pytest.fixture
def render_stub(
    assessed: execution.AssessedAddFilesRun, monkeypatch: pytest.MonkeyPatch
) -> list[ExtensionPublication]:
    plans: list[ExtensionPublication] = []

    def render(
        plan: ExtensionPublication, *, output_settings: ExtensionOutputSettings, **_kwargs: object
    ) -> ExtensionRenderResult:
        assert output_settings.config is assessed.output_settings.config
        assert output_settings.qr_chunk_size == assessed.output_settings.qr_chunk_size
        plans.append(plan)
        for path in (
            plan.paths.qr_document_path,
            plan.paths.recovery_document_path,
        ):
            path.write_bytes(plan.encrypted.ciphertext)
        return ExtensionRenderResult(
            recovery_document_fallback_frames=(
                frame(plan.encrypted.ciphertext, doc_id=plan.encrypted.doc_id),
            )
        )

    monkeypatch.setattr(execution.add_files_rendering, "render_extension_documents", render)
    monkeypatch.setattr(execution, "validate_staged_extension_documents", lambda *_args: None)
    return plans


def test_execute_publishes_assessed_payload_after_source_is_removed(
    assessed: execution.AssessedAddFilesRun,
    render_stub: list[ExtensionPublication],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    request = assessed.prepared.request
    assert request.inputs.payloads_file is not None
    request.inputs.payloads_file.unlink()
    request.input_paths[0].unlink()
    monkeypatch.setattr(
        execution,
        "encrypt_prepared_extension_document",
        lambda *_args: pytest.fail("execution must retain the assessed ciphertext"),
    )
    result = execution.execute_assessed_add_files(assessed)
    assert result.final_dir == tmp_path / "chosen-output"
    assert render_stub[0].prepared is assessed.prepared
    assert render_stub[0].encrypted is assessed.encrypted
    assert result.qr_document_path.read_bytes() == assessed.encrypted.ciphertext
    assert result.recovery_document_path.read_bytes() == assessed.encrypted.ciphertext
    assert result.doc_hash == assessed.encrypted.doc_hash
    assert sorted(path.name for path in tmp_path.iterdir()) == ["chosen-output"]


@pytest.mark.parametrize("phase", [events.Phase.VALIDATE, events.Phase.SAVE])
def test_update_cancellation_respects_publication_boundary(
    assessed: execution.AssessedAddFilesRun,
    render_stub: list[ExtensionPublication],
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
        else:
            with pytest.raises(OperationCancelled):
                execution.execute_assessed_add_files(assessed)
            assert accepted == [True]
            assert sorted(path.name for path in tmp_path.iterdir()) == ["carrier.txt", "source.txt"]
    assert not render_stub[0].paths.staging_dir.exists()


def test_execute_refuses_output_created_after_assessment(
    assessed: execution.AssessedAddFilesRun,
    render_stub: list[ExtensionPublication],
    tmp_path: Path,
) -> None:
    output = tmp_path / "chosen-output"
    output.mkdir()
    user_file = output / "user.txt"
    user_file.write_bytes(b"keep this")
    with pytest.raises(AddFilesError) as caught:
        execution.execute_assessed_add_files(assessed)
    assert caught.value.code == issue_codes.EXTENSION_PUBLISH_TARGET_INVALID
    assert render_stub == []
    assert user_file.read_bytes() == b"keep this"


def test_execute_rechecks_rebuild_capacity_before_rendering_or_creating_output(
    assessed: execution.AssessedAddFilesRun,
    render_stub: list[ExtensionPublication],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def reject_capacity(*_args: object) -> None:
        raise AddFilesError(
            code=issue_codes.ADD_FILES_NOT_REBUILDABLE,
            message="updated state exceeds standalone capacity",
        )

    monkeypatch.setattr(execution, "require_rebuildable_result", reject_capacity)
    with pytest.raises(AddFilesError) as caught:
        execution.execute_assessed_add_files(assessed)
    assert caught.value.code == issue_codes.ADD_FILES_NOT_REBUILDABLE
    assert render_stub == []
    assert sorted(path.name for path in tmp_path.iterdir()) == ["carrier.txt", "source.txt"]


def test_destination_collision_during_render_preserves_competing_output(
    assessed: execution.AssessedAddFilesRun,
    render_stub: list[ExtensionPublication],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    output = tmp_path / "chosen-output"

    def create_competing_output(*_args: object, **_kwargs: object) -> None:
        output.mkdir()
        (output / "user.txt").write_bytes(b"another publication")

    monkeypatch.setattr(execution, "validate_staged_extension_documents", create_competing_output)
    with pytest.raises(ValueError, match="final directory already exists"):
        execution.execute_assessed_add_files(assessed)
    assert (output / "user.txt").read_bytes() == b"another publication"
    assert not render_stub[0].paths.staging_dir.exists()
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "carrier.txt",
        "chosen-output",
        "source.txt",
    ]


def test_publication_rejects_carrier_change_after_validation_snapshot(
    assessed: execution.AssessedAddFilesRun,
    render_stub: list[ExtensionPublication],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def change_carrier(plan: ExtensionPublication, _rendered: ExtensionRenderResult) -> None:
        plan.paths.qr_document_path.write_bytes(b"changed after snapshot")

    monkeypatch.setattr(execution, "validate_staged_extension_documents", change_carrier)
    with pytest.raises(ValueError, match="staged files changed before promotion"):
        execution.execute_assessed_add_files(assessed)
    assert not (tmp_path / "chosen-output").exists()
    assert not render_stub[0].paths.staging_dir.exists()
    assert sorted(path.name for path in tmp_path.iterdir()) == ["carrier.txt", "source.txt"]


def test_extension_publication_requires_durable_output(
    assessed: execution.AssessedAddFilesRun,
    render_stub: list[ExtensionPublication],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def fail_sync(_fd: int) -> None:
        raise OSError("sync unavailable")

    monkeypatch.setattr(publication.os, "fsync", fail_sync)
    with pytest.raises(OSError, match="sync unavailable"):
        execution.execute_assessed_add_files(assessed)
    assert not (tmp_path / "chosen-output").exists()
    assert not render_stub[0].paths.staging_dir.exists()
    assert sorted(path.name for path in tmp_path.iterdir()) == ["carrier.txt", "source.txt"]


def test_assessment_does_not_create_the_destination_or_parent_directories(
    addition: AddFilesRequest, tmp_path: Path
) -> None:
    addition.output_dir = tmp_path / "new-parent" / "chosen-output"
    prepared = prepare_add_files_run(addition)
    result = execution.assess_prepared_add_files(prepared)
    assert result.prepared is prepared
    assert sorted(path.name for path in tmp_path.iterdir()) == ["carrier.txt", "source.txt"]
