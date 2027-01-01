"""Replacement rendering reports validated work and publishes complete output only."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from unittest.mock import Mock

import pytest

from ethernity.config import AppConfig, BackupDefaults, CliDefaults
from ethernity.core.execution_control import (
    ExecutionControl,
    OperationCancelled,
    execution_session,
)
from ethernity.crypto.document_identity import doc_hash_from_ciphertext
from ethernity.crypto.signing import AuthPayload, derive_public_key
from ethernity.extensions.recovery import ChainRecoveryResult, ValidatedRecoveryHead
from ethernity.formats.manifest import BackupManifest
from ethernity.jobs.replace import service
from ethernity.jobs.replace.request import ReplacementRecoveryRequest
from ethernity.jobs.replace.service import ReplacementResult
from ethernity.jobs.shared import events, shard_rendering
from ethernity.jobs.shared.recovery.keys import RecoveryTrust
from ethernity.jobs.shared.recovery.planning import RecoveryPlan
from ethernity.jobs.shared.recovery.source_state import recovery_source_fields
from ethernity.qr.codec import QrConfig
from ethernity.render.errors import RenderValidationError
from ethernity.render.types import RenderInputs, RenderResult
from tests.support.backups import recovery_plan


@dataclass
class ReplacementRun:
    plan: RecoveryPlan
    chain: ChainRecoveryResult
    config: AppConfig
    request: ReplacementRecoveryRequest
    rendered: list[RenderInputs]
    validator: Mock
    heard: list[events.Event]
    parent: Path

    def execute(self) -> ReplacementResult:
        with events.event_session(self.heard.append):
            return service._replacement_from_plan(
                plan=self.plan,
                config=self.config,
                args=self.request,
                passphrase_shard_frames=[],
                signing_key_frames=[],
            )

    def progress(self) -> list[events.DocumentDone]:
        return [event for event in self.heard if isinstance(event, events.DocumentDone)]


@pytest.fixture
def replacement_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ReplacementRun:
    seed = b"s" * 32
    ciphertext = b"authenticated root ciphertext"
    doc_hash = doc_hash_from_ciphertext(ciphertext)
    auth = AuthPayload(
        version=1, doc_hash=doc_hash, sign_pub=derive_public_key(seed), signature=b"a" * 64
    )
    plan = recovery_plan(
        ciphertext,
        passphrase="test replacement passphrase",
        auth_payload=auth,
        source=recovery_source_fields(None, None, (), ()),
    )
    chain = ChainRecoveryResult(
        manifest=BackupManifest(created_at=0, signing_seed=seed, files=()),
        extracted=(),
        head=ValidatedRecoveryHead(
            doc_id=b"e" * 8,
            doc_hash=b"e" * 32,
            ciphertext=b"selected extension ciphertext",
            auth_payload=None,
            auth_status="verified",
            extension_index=2,
        ),
        validated_chain=None,
    )
    parent = tmp_path / "outputs"
    parent.mkdir()
    (parent / "keep.txt").write_text("unrelated output")
    run = ReplacementRun(
        plan=plan,
        chain=chain,
        config=AppConfig(
            design_name="sentinel",
            paper_size="A4",
            qr_config=QrConfig(),
            qr_chunk_size=1024,
            cli_defaults=CliDefaults(backup=BackupDefaults(qr_payload_codec="base64")),
        ),
        request=ReplacementRecoveryRequest(
            output_dir=parent / "replacement",
            layout_debug_dir=tmp_path / "layout",
            recovery_threshold=2,
            recovery_document_count=3,
            signing_key_recovery_threshold=1,
            signing_key_recovery_count=2,
        ),
        rendered=[],
        validator=Mock(),
        heard=[],
        parent=parent,
    )

    def render(inputs: RenderInputs) -> RenderResult:
        run.rendered.append(inputs)
        Path(inputs.output_path).write_bytes(b"rendered document")
        return RenderResult()

    monkeypatch.setattr(service, "_recover_replacement_chain", lambda *_args, **_kwargs: run.chain)
    monkeypatch.setattr(shard_rendering.backend_dispatch, "render_frames_to_pdf", render)
    monkeypatch.setattr(shard_rendering, "validate_rendered_pdf_document", run.validator)
    return run


def _assert_unpublished(run: ReplacementRun) -> None:
    assert list(run.parent.iterdir()) == [run.parent / "keep.txt"]
    assert (run.parent / "keep.txt").read_text() == "unrelated output"


@pytest.mark.parametrize("passphrase,signing", [(True, True), (True, False), (False, True)])
def test_replacement_publishes_both_or_either_document_group(
    replacement_run: ReplacementRun, passphrase: bool, signing: bool
) -> None:
    run = replacement_run
    run.request.create_passphrase_recovery = passphrase
    if not signing:
        run.request.set_signing_key_sheets(False)
    result = run.execute()
    paths = result.shard_paths + result.signing_key_shard_paths
    total = (3 if passphrase else 0) + (2 if signing else 0)
    assert len(paths) == total
    assert result.output_dir == run.parent / "replacement"
    assert all(path.parent == result.output_dir for path in paths)
    assert all(path.read_bytes() == b"rendered document" for path in paths)
    assert not list(run.parent.glob(".staging-*"))
    assert result.doc_id == run.plan.doc_id
    assert result.doc_hash == run.plan.doc_hash
    assert result.selected_extension_index == 2
    assert result.selected_extension_doc_hash == (b"e" * 32).hex()
    assert result.signing_key_source == "embedded signing seed"
    assert [call.kwargs["inputs"] for call in run.validator.call_args_list] == run.rendered
    assert [Path(inputs.output_path).name for inputs in run.rendered] == [
        path.name for path in paths
    ]
    assert all(inputs.frames[0].doc_id == run.plan.doc_id for inputs in run.rendered)
    assert all(inputs.origin.kind == "replacement_recovery" for inputs in run.rendered)
    assert all(inputs.layout_debug_json_path is not None for inputs in run.rendered)
    progress = run.progress()
    assert [event.current for event in progress] == list(range(1, total + 1))
    assert all(event.total == total for event in progress)
    assert [(event.kind, event.number, event.share_count) for event in progress] == (
        ([("sheet", i, 3) for i in (1, 2, 3)] if passphrase else [])
        + ([("signing_sheet", i, 2) for i in (1, 2)] if signing else [])
    )


@pytest.mark.parametrize("failure_index", [1, 4])
def test_validation_failure_discards_all_staged_documents(
    replacement_run: ReplacementRun, failure_index: int
) -> None:
    run = replacement_run
    error = RenderValidationError("invalid replacement document")
    run.validator.side_effect = [None] * (failure_index - 1) + [error]
    with pytest.raises(RenderValidationError) as caught:
        run.execute()
    assert caught.value is error
    assert len(run.rendered) == failure_index
    assert len(run.progress()) == failure_index - 1
    _assert_unpublished(run)


@pytest.mark.parametrize("cancel_index", [1, 4])
def test_cancellation_between_documents_discards_all_staged_output(
    replacement_run: ReplacementRun, cancel_index: int
) -> None:
    run = replacement_run
    control = ExecutionControl()

    def cancel_after_validation(**_kwargs: object) -> None:
        if len(run.rendered) == cancel_index:
            assert control.request_cancel()

    run.validator.side_effect = cancel_after_validation
    with execution_session(control), pytest.raises(OperationCancelled):
        run.execute()
    assert len(run.rendered) == cancel_index
    assert len(run.progress()) == cancel_index - 1
    _assert_unpublished(run)


def test_publication_failure_discards_staging(
    replacement_run: ReplacementRun, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = replacement_run
    error = OSError("publication failed")
    monkeypatch.setattr(service, "commit_prepared_output_dir", Mock(side_effect=error))
    with pytest.raises(OSError) as caught:
        run.execute()
    assert caught.value is error
    assert len(run.rendered) == 5
    _assert_unpublished(run)


def test_replacement_rejects_manifest_seed_that_does_not_match_root_auth(
    replacement_run: ReplacementRun,
) -> None:
    run = replacement_run
    run.chain = replace(run.chain, manifest=replace(run.chain.manifest, signing_seed=b"x" * 32))
    with pytest.raises(ValueError, match="signing key does not match the authenticated backup"):
        run.execute()
    assert not run.rendered
    _assert_unpublished(run)


def test_sealed_manifest_requires_signing_key_shards(replacement_run: ReplacementRun) -> None:
    run = replacement_run
    run.chain = replace(run.chain, manifest=replace(run.chain.manifest, signing_seed=None))
    with pytest.raises(events.CommandError) as caught:
        run.execute()
    assert caught.value.code == "SIGNING_KEY_SHARDS_REQUIRED"
    assert not run.rendered
    _assert_unpublished(run)


@pytest.mark.parametrize("invalid_trust", ["wrong_key", "unsigned", "missing_key"])
def test_sheet_generator_checks_retained_signing_authority(replacement_run, invalid_trust):
    run = replacement_run
    seed = run.chain.manifest.signing_seed
    assert seed is not None
    sign_pub = None if invalid_trust == "missing_key" else derive_public_key(seed)
    if invalid_trust == "wrong_key":
        sign_pub = derive_public_key(b"x" * 32)
    material = service.ReplacementRecoveryMaterial(
        trust=RecoveryTrust(
            run.plan.doc_id, run.plan.doc_hash, sign_pub, allow_unsigned=invalid_trust == "unsigned"
        ),
        passphrase=run.plan.passphrase,
        signing_seed=seed,
        signing_key_source="embedded signing seed",
    )
    with pytest.raises(ValueError, match="signing key does not match"):
        service.create_replacement_documents(material, config=run.config, args=run.request)
    assert run.rendered == []
    assert list(run.parent.iterdir()) == [run.parent / "keep.txt"]
