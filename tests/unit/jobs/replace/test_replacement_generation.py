"""Replacement rendering reports validated work and publishes complete output only."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from unittest.mock import Mock

import pytest

from ethernity.core.execution_control import ExecutionControl, OperationCancelled, execution_session
from ethernity.crypto import sharding
from ethernity.crypto.signing import derive_public_key
from ethernity.encoding.framing import decode_frame, encode_frame
from ethernity.jobs.replace import service
from ethernity.jobs.replace.request import ReplacementRecoveryRequest
from ethernity.jobs.shared import events, recovery_sheets, shard_rendering
from ethernity.jobs.shared.recovery.inputs import RecoveryInputs
from ethernity.jobs.shared.recovery.keys import RecoveryTrust
from ethernity.jobs.shared.recovery_sheets import SheetCredentials
from ethernity.render.errors import RenderValidationError
from ethernity.render.types import RenderInputs, RenderResult
from tests.support.backups import PASSPHRASE, SETTINGS, small_backup, write_codes


@dataclass
class ReplacementRun:
    request: ReplacementRecoveryRequest
    parent: Path
    rendered: list[RenderInputs]
    validator: Mock
    heard: list[events.Event]

    def execute(self):
        with events.event_session(self.heard.append):
            return service.replace_recovery_docs(self.request)

    def progress(self) -> list[events.DocumentDone]:
        return [event for event in self.heard if isinstance(event, events.DocumentDone)]

    def assert_unpublished(self):
        assert list(self.parent.iterdir()) == [self.parent / "keep.txt"]
        assert (self.parent / "keep.txt").read_text() == "unrelated output"


@pytest.fixture
def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, remember_decryption) -> ReplacementRun:
    parent = tmp_path / "outputs"
    parent.mkdir()
    (parent / "keep.txt").write_text("unrelated output")
    backup = small_backup(updates=2)
    request = ReplacementRecoveryRequest(
        inputs=RecoveryInputs(
            payloads_file=write_codes(tmp_path / "codes.txt", backup.signed),
            passphrase=PASSPHRASE,
        ),
        config_path=SETTINGS,
        output_dir=parent / "replacement",
        expected_head_doc_hash=backup.updates[-1].fingerprint,
        signing_key_recovery_threshold=1,
        signing_key_recovery_count=2,
    )
    rendered = []
    validator = Mock()

    def render(inputs: RenderInputs) -> RenderResult:
        rendered.append(inputs)
        (frame,) = inputs.frames
        Path(inputs.output_path).write_bytes(encode_frame(frame))
        return RenderResult()

    monkeypatch.setattr(shard_rendering.backend_dispatch, "render_frames_to_pdf", render)
    monkeypatch.setattr(shard_rendering, "validate_rendered_pdf_document", validator)
    return ReplacementRun(request, parent, rendered, validator, [])


@pytest.mark.parametrize("passphrase,signing", [(True, True), (True, False), (False, True)])
def test_replacement_publishes_both_or_either_document_group(
    run: ReplacementRun, passphrase: bool, signing: bool
) -> None:
    run.request.create_passphrase_recovery = passphrase
    if not signing:
        run.request.set_signing_key_sheets(False)
    result = run.execute()
    recovery, keys = result.shard_paths, result.signing_key_shard_paths
    assert (len(recovery), len(keys)) == (3 if passphrase else 0, 2 if signing else 0)
    paths = recovery + keys
    total = len(paths)
    assert result.output_dir == run.parent / "replacement"
    assert set(result.output_dir.iterdir()) == set(paths)
    assert [(doc.path, doc.kind) for doc in result.documents] == [
        *((path, "sheet") for path in recovery),
        *((path, "signing_sheet") for path in keys),
    ]
    assert not list(run.parent.glob(".staging-*"))
    backup = small_backup(updates=2)
    assert result.doc_id == backup.original.signature.doc_id
    assert result.doc_hash == backup.original.doc_hash
    assert result.selected_extension_index == 2
    assert result.selected_extension_doc_hash == backup.updates[-1].fingerprint
    assert result.signing_key_source == "embedded signing seed"
    assert [call.kwargs["inputs"] for call in run.validator.call_args_list] == run.rendered
    assert [Path(inputs.output_path).name for inputs in run.rendered] == [
        path.name for path in paths
    ]
    for group, role, threshold in (
        (recovery, sharding.KEY_TYPE_PASSPHRASE, 2),
        (keys, sharding.KEY_TYPE_SIGNING_SEED, 1),
    ):
        for index, path in enumerate(group, start=1):
            frame = decode_frame(path.read_bytes())
            assert frame.doc_id == result.doc_id
            shard = sharding.decode_shard_payload(frame.data)
            assert shard.doc_hash == result.doc_hash
            assert shard.key_type == role
            assert (shard.share_index, shard.threshold, shard.share_count) == (
                index,
                threshold,
                len(group),
            )
    assert all(inputs.origin.kind == "replacement_recovery" for inputs in run.rendered)
    progress = run.progress()
    assert [event.current for event in progress] == list(range(1, total + 1))
    assert all(event.total == total for event in progress)
    assert [(event.kind, event.number, event.share_count) for event in progress] == (
        ([("sheet", i, 3) for i in (1, 2, 3)] if passphrase else [])
        + ([("signing_sheet", i, 2) for i in (1, 2)] if signing else [])
    )


@pytest.mark.parametrize("failure_index", [1, 4])
def test_validation_failure_discards_all_staged_documents(
    run: ReplacementRun, failure_index: int
) -> None:
    error = RenderValidationError("invalid replacement document")
    run.validator.side_effect = [None] * (failure_index - 1) + [error]
    with pytest.raises(RenderValidationError) as caught:
        run.execute()
    assert caught.value is error
    assert len(run.rendered) == failure_index
    assert len(run.progress()) == failure_index - 1
    run.assert_unpublished()


@pytest.mark.parametrize("cancel_index", [1, 4])
def test_cancellation_between_documents_discards_all_staged_output(
    run: ReplacementRun, cancel_index: int
) -> None:
    control = ExecutionControl()

    def cancel_after_validation(**_kwargs: object) -> None:
        if len(run.rendered) == cancel_index:
            assert control.request_cancel()

    run.validator.side_effect = cancel_after_validation
    with execution_session(control), pytest.raises(OperationCancelled):
        run.execute()
    assert len(run.rendered) == cancel_index
    assert len(run.progress()) == cancel_index - 1
    run.assert_unpublished()


def test_publication_failure_discards_staging(
    run: ReplacementRun, monkeypatch: pytest.MonkeyPatch
) -> None:
    error = OSError("publication failed")
    monkeypatch.setattr(recovery_sheets, "commit_prepared_output_dir", Mock(side_effect=error))
    with pytest.raises(OSError) as caught:
        run.execute()
    assert caught.value is error
    assert len(run.rendered) == 5
    run.assert_unpublished()


def test_replacement_rejects_manifest_seed_that_does_not_match_root_auth(
    run: ReplacementRun, monkeypatch
) -> None:
    recover = service._recover_replacement_chain

    def inconsistent_manifest(*args, **kwargs):
        chain = recover(*args, **kwargs)
        return replace(chain, manifest=replace(chain.manifest, signing_seed=b"x" * 32))

    monkeypatch.setattr(service, "_recover_replacement_chain", inconsistent_manifest)
    with pytest.raises(ValueError, match="signing key does not match the authenticated backup"):
        run.execute()
    assert not run.rendered
    run.assert_unpublished()


def test_sealed_manifest_requires_signing_key_shards(run: ReplacementRun) -> None:
    run.request.inputs = RecoveryInputs(
        recovery_text=small_backup(sealed=True).original.text, passphrase=PASSPHRASE
    )
    run.request.expected_head_doc_hash = None
    with pytest.raises(events.CommandError) as caught:
        run.execute()
    assert caught.value.code == "SIGNING_KEY_SHARDS_REQUIRED"
    assert not run.rendered
    run.assert_unpublished()


@pytest.mark.parametrize("invalid_trust", ["wrong_key", "unsigned", "missing_key"])
def test_sheet_generator_checks_retained_signing_authority(invalid_trust):
    backup = small_backup()
    seed = backup.seed
    sign_pub = None if invalid_trust == "missing_key" else derive_public_key(seed)
    if invalid_trust == "wrong_key":
        sign_pub = derive_public_key(b"x" * 32)
    with pytest.raises(ValueError, match="signing key does not match"):
        SheetCredentials(
            trust=RecoveryTrust(
                backup.original.signature.doc_id,
                backup.original.doc_hash,
                sign_pub,
                allow_unsigned=invalid_trust == "unsigned",
            ),
            passphrase=PASSPHRASE,
            signing_seed=seed,
        )
