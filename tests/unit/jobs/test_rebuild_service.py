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

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from ethernity.core.models import DocumentPlan, ShardingConfig, SigningSeedMode
from ethernity.crypto.document_identity import doc_id_and_hash_from_ciphertext
from ethernity.crypto.sharding import (
    KEY_TYPE_PASSPHRASE,
    split_passphrase,
    split_signing_seed,
)
from ethernity.crypto.signing import derive_public_key
from ethernity.encoding.framing import Frame
from ethernity.formats.manifest import BackupManifest, ManifestFile
from ethernity.jobs.rebuild import service
from ethernity.jobs.rebuild.policy import RebuildSheets
from ethernity.jobs.rebuild.request import RebuildRequest
from ethernity.jobs.rebuild.service import (
    _infer_recovery_sheet_settings,
    rebuild,
)
from ethernity.jobs.shared import issue_codes
from ethernity.jobs.shared.backup_facts import BackupResult, SheetQuorum
from ethernity.jobs.shared.events import CommandError
from ethernity.jobs.shared.issues import JobValidationError
from ethernity.jobs.shared.recovery import keys
from ethernity.jobs.shared.recovery.inputs import RecoveryInputs
from ethernity.jobs.shared.recovery.session import RecoverySession
from ethernity.jobs.shared.recovery.source_state import LoadedRecoverySource
from tests.support.backups import (
    PASSPHRASE,
    frame,
    recovery_plan,
    shard_frame,
    small_backup,
    write_scans,
)

_ROOT_ID, _ROOT_HASH = doc_id_and_hash_from_ciphertext(b"source")
_UPDATE_HASH = b"\x55" * 16 + b"\x66" * 16
_SIGNING_SEED = b"\x33" * 32
_SIGN_PUB = derive_public_key(_SIGNING_SEED)
_PASSPHRASE = "secret passphrase"


def _passphrase_shard_frames(
    passphrase: str = _PASSPHRASE,
    *,
    share_count: int = 3,
    doc_id: bytes | None = None,
    doc_hash: bytes = _ROOT_HASH,
) -> tuple[Frame, ...]:
    """All shards of a passphrase, where any two give it back."""

    shards = split_passphrase(
        passphrase,
        threshold=2,
        shares=share_count,
        doc_hash=doc_hash,
        sign_priv=_SIGNING_SEED,
        sign_pub=_SIGN_PUB,
    )
    return tuple(shard_frame(shard, doc_id=doc_id) for shard in shards)


def _loaded_source(paths, shard_frames) -> LoadedRecoverySource:
    main = frame(b"source")
    session = RecoverySession()
    request = RecoveryInputs(source_paths=paths)
    with mock.patch(
        "ethernity.jobs.shared.recovery.frame_inputs.frames_from_scan",
        return_value=[main, *shard_frames],
    ) as scanner:
        loaded = session.load_source(request)
        assert session.load_source(request) is loaded
    scanner.assert_called_once_with(paths)
    return loaded


@pytest.fixture
def folder(tmp_path) -> RebuildRequest:
    source = tmp_path / "source"
    source.mkdir()
    return RebuildRequest(
        inputs=RecoveryInputs(passphrase=_PASSPHRASE),
        backup_folder=source,
        output_dir=tmp_path / "out",
        allow_stale_head=True,
    )


@pytest.fixture
def inspect_source(monkeypatch):
    plan = recovery_plan(b"source", passphrase=_PASSPHRASE, signing_seed=_SIGNING_SEED)
    inspect = mock.Mock(return_value=plan)
    monkeypatch.setattr(service, "plan_recovery_request", inspect)
    return inspect


@pytest.fixture
def replay(monkeypatch):
    entry = ManifestFile(path="a.txt", size=4, sha256=b"\x11" * 32, mtime=1)
    chain = SimpleNamespace(
        manifest=BackupManifest(created_at=1, signing_seed=None, files=(entry,)),
        extracted=((entry, b"data"),),
        selected_extension_doc_hash=None,
    )
    recover = mock.Mock(return_value=chain)
    monkeypatch.setattr(RecoverySession, "recover_chain", recover)
    return recover


@pytest.fixture
def publish(monkeypatch, tmp_path):
    result = BackupResult(
        doc_id=b"\xaa" * 8,
        doc_hash=b"\xaa" * 32,
        qr_path=tmp_path / "qr.pdf",
        recovery_path=tmp_path / "recovery.pdf",
        shard_paths=(),
        signing_key_shard_paths=(),
    )
    write = mock.Mock(return_value=result)
    monkeypatch.setattr(service, "run_backup", write)
    return write


def test_empty_source_reports_scan_failure(folder) -> None:
    with pytest.raises(ValueError, match="scan failed: no scan files found in directory"):
        rebuild(folder)


def test_scans_need_no_source_directory(tmp_path, inspect_source, replay, publish) -> None:
    scans = [Path("root.pdf"), Path("extension-01.pdf")]
    request = RebuildRequest(
        inputs=RecoveryInputs(source_paths=scans, passphrase=_PASSPHRASE),
        allow_printed_passphrase=True,
        output_dir=tmp_path / "out",
        allow_stale_head=True,
    )
    replay.return_value.selected_extension_doc_hash = _UPDATE_HASH.hex()
    result = rebuild(request)
    assert result.backup is publish.return_value
    assert inspect_source.call_args.args[0].source_paths == scans
    assert publish.call_args.kwargs["plan"] == DocumentPlan(sealed=True)


def test_signing_shards_are_identified_by_payload() -> None:
    shards = split_signing_seed(
        b"\x55" * 32,
        threshold=2,
        shares=4,
        doc_hash=_ROOT_HASH,
        sign_priv=_SIGNING_SEED,
        sign_pub=_SIGN_PUB,
    )
    loaded = _loaded_source(
        ["not-a-signing-key-name.pdf"],
        [shard_frame(shard, doc_id=_ROOT_ID) for shard in shards[:2]],
    )
    policy = _infer_recovery_sheet_settings(
        source_key_frames=loaded.sheet_frames,
        root_doc_id=_ROOT_ID,
        root_doc_hash=_ROOT_HASH,
        sign_pub=_SIGN_PUB,
    )
    assert policy == RebuildSheets(None, SheetQuorum(2, 4))


def test_shards_are_selected_by_binding_regardless_of_location() -> None:
    original = _passphrase_shard_frames("secret")[:2]
    other = _passphrase_shard_frames(
        "other", share_count=5, doc_id=b"\x99" * 8, doc_hash=b"\x99" * 32
    )[:2]
    loaded = _loaded_source(["arbitrary-documents"], [*other, *original])
    policy = _infer_recovery_sheet_settings(
        source_key_frames=loaded.sheet_frames,
        root_doc_id=_ROOT_ID,
        root_doc_hash=_ROOT_HASH,
        sign_pub=_SIGN_PUB,
    )
    assert policy == RebuildSheets(SheetQuorum(2, 3))


@pytest.mark.parametrize("stage", ["root_shard_policy", "source_shard_policy"])
def test_shards_require_a_trusted_signing_key(stage) -> None:
    is_root = stage == "root_shard_policy"
    frames = _passphrase_shard_frames(doc_hash=_ROOT_HASH if is_root else _UPDATE_HASH)[:2]
    with pytest.raises(CommandError) as failure:
        _infer_recovery_sheet_settings(
            root_doc_id=_ROOT_ID,
            root_doc_hash=_ROOT_HASH,
            sign_pub=None,
            passphrase_shard_frames=frames if is_root else (),
            source_key_frames=() if is_root else frames,
            selected_extension_doc_hash=None if is_root else _UPDATE_HASH.hex(),
        )
    assert failure.value.code == issue_codes.REBUILD_INVALID_POLICY
    assert failure.value.details == {"stage": stage}


def _unlock_with(folder, inspect_source, frames) -> None:
    folder.inputs = RecoveryInputs(recovery_documents=[Path("a.pdf"), Path("b.pdf")])
    plan = inspect_source.return_value
    inspect_source.return_value = replace(plan, source=replace(plan.source, shard_frames=frames))


@pytest.mark.parametrize("source", ["root", "update", "both"])
def test_selected_head_inherits_unlock_shards_without_print_consent(
    folder, inspect_source, replay, publish, source
) -> None:
    if source == "root":
        frames = _passphrase_shard_frames()[:2]
    else:
        replay.return_value.selected_extension_doc_hash = _UPDATE_HASH.hex()
        frames = _passphrase_shard_frames(doc_hash=_UPDATE_HASH)[:2]
        if source == "both":
            frames = _passphrase_shard_frames(share_count=5)[:2] + frames
    _unlock_with(folder, inspect_source, frames)

    result = rebuild(folder)
    assert result.backup is publish.return_value
    plan = publish.call_args.kwargs["plan"]
    assert plan.sharding == ShardingConfig(2, 3)
    assert plan.sealed


def test_wrong_update_shard_id_prevents_publication(folder, inspect_source, replay, publish):
    replay.return_value.selected_extension_doc_hash = _UPDATE_HASH.hex()
    frames = _passphrase_shard_frames(doc_id=b"\x99" * 8, doc_hash=_UPDATE_HASH)[:2]
    _unlock_with(folder, inspect_source, frames)

    with pytest.raises(CommandError) as failure:
        rebuild(folder)
    assert failure.value.code == issue_codes.REBUILD_INVALID_POLICY
    assert failure.value.details == {"stage": "source_shard_policy"}
    publish.assert_not_called()


def test_untrusted_head_stops_publication(folder, inspect_source, replay, publish):
    details = {
        "stage": "replay",
        "failure_stage": "discovery",
        "failure_message": "missing required MAIN documents",
        "failure_head_index": 2,
        "failure_head_doc_hash": None,
        "latest_head_index": 2,
        "latest_head_doc_hash": None,
        "validated_head_index": 0,
        "explicit_selection": False,
    }
    replay.side_effect = CommandError(
        code=issue_codes.RECOVERY_HEAD_UNTRUSTED,
        message="latest supplied recovery head could not be trusted",
        details=details.copy(),
    )
    with pytest.raises(CommandError) as failure:
        rebuild(folder)
    error = failure.value
    assert error.code == issue_codes.RECOVERY_HEAD_UNTRUSTED
    assert str(error) == (
        "latest supplied rebuild head could not be trusted; no rebuilt backup was created: "
        "missing required MAIN documents"
    )
    assert error.details == details | {"backup_created": False}
    publish.assert_not_called()


def test_other_recovery_errors_are_preserved(folder, inspect_source, replay, publish):
    mismatch = CommandError(
        code=issue_codes.ROOT_SIGNING_KEY_MISMATCH,
        message="embedded signing seed does not match the verified root AUTH signing key",
        details={"stage": "replay"},
    )
    replay.side_effect = mismatch
    with pytest.raises(CommandError) as failure:
        rebuild(folder)
    assert failure.value is mismatch
    publish.assert_not_called()


def test_reuses_root_signing_seed_and_inherited_policy(
    folder, inspect_source, replay, publish, monkeypatch
):
    folder.inputs = RecoveryInputs(
        passphrase=_PASSPHRASE,
        recovery_payload_files=[Path("shard-a.payloads")],
        recovery_documents=[Path("shard-a.pdf")],
        auth_text_file="auth.txt",
    )
    folder.allow_stale_head = False
    folder.expected_head_doc_hash = "ab" * 32
    chain = replay.return_value
    chain.manifest = replace(
        chain.manifest,
        signing_seed=_SIGNING_SEED,
        input_origin="directory",
        input_roots=("reconstructed-state",),
    )
    policy = RebuildSheets(SheetQuorum(2, 3), SheetQuorum(2, 3))
    monkeypatch.setattr(service, "_infer_recovery_sheet_settings", lambda **kwargs: policy)

    result = rebuild(folder)
    assert result.backup is publish.return_value
    assert result.backup.recovery_check_paths == (result.backup.qr_path,)
    assert result.backup.output_paths == (result.backup.qr_path, result.backup.recovery_path)
    assert result.signing_key_preserved

    inputs = inspect_source.call_args.args[0]
    assert inputs == folder.inputs.model_copy(update={"source_paths": [folder.backup_folder]})
    assert inspect_source.call_args.kwargs["expected_head_doc_hash"] == "ab" * 32
    assert not inspect_source.call_args.kwargs.get("allow_unsigned", False)
    options = publish.call_args.kwargs
    plan = options["plan"]
    assert plan.sharding == plan.signing_seed_sharding == ShardingConfig(2, 3)
    assert plan.signing_seed_mode == SigningSeedMode.SHARDED
    assert not plan.sealed
    assert options["output_dir"] == folder.output_dir
    assert options["signing_seed_override"] == _SIGNING_SEED
    assert options["input_origin"] == "directory"
    assert options["input_roots"] == ("reconstructed-state",)
    assert options["render_origin"].kind == "rebuilt_backup"
    assert options["publication_durability"] == "required"


@pytest.mark.parametrize("seed", [_SIGNING_SEED, None], ids=["embedded", "sealed"])
def test_missing_root_auth_uses_manifest_seed_if_available(
    folder, inspect_source, replay, publish, monkeypatch, seed
):
    inspect_source.return_value = replace(inspect_source.return_value, auth_payload=None)
    chain = replay.return_value
    chain.manifest = replace(chain.manifest, signing_seed=seed)
    infer = mock.Mock(wraps=_infer_recovery_sheet_settings)
    monkeypatch.setattr(service, "_infer_recovery_sheet_settings", infer)
    folder.allow_printed_passphrase = True

    result = rebuild(folder)
    assert result.signing_key_preserved == (seed is not None)
    assert infer.call_args.kwargs["sign_pub"] == (_SIGN_PUB if seed else None)
    assert publish.call_args.kwargs["signing_seed_override"] == seed
    if not seed:
        assert publish.call_args.kwargs["plan"] == DocumentPlan(sealed=True)


def test_signing_shards_require_passphrase_shards(
    folder, inspect_source, replay, publish, monkeypatch
):
    chain = replay.return_value
    chain.manifest = replace(chain.manifest, signing_seed=_SIGNING_SEED)
    invalid = RebuildSheets(None, SheetQuorum(2, 3))
    monkeypatch.setattr(service, "_infer_recovery_sheet_settings", lambda **kwargs: invalid)
    with pytest.raises(ValueError, match="signing-key shards require passphrase shards"):
        rebuild(folder)
    publish.assert_not_called()


def test_print_consent_is_required_before_publication(folder, inspect_source, replay, publish):
    with pytest.raises(ValueError, match="requires consent"):
        rebuild(folder)
    publish.assert_not_called()


def test_checked_destination_and_consent_survive_edits_during_recovery(
    folder, inspect_source, replay, publish
):
    destination = folder.output_dir

    def recover(*_args, **kwargs):
        assert kwargs["session"] is folder.recovery_session
        folder.output_dir = folder.backup_folder / "changed"
        folder.allow_printed_passphrase = True
        return inspect_source.return_value

    inspect_source.side_effect = recover
    confirm = mock.Mock(return_value=True)
    rebuild(folder, confirm_printed_passphrase=confirm)
    confirm.assert_called_once_with()
    assert publish.call_args.kwargs["output_dir"] == destination


def test_rebuild_reports_the_missing_source_folder(tmp_path: Path) -> None:
    folder = tmp_path / "missing-root"
    request = RebuildRequest(
        inputs=RecoveryInputs(passphrase="secret"),
        backup_folder=folder,
        output_dir=tmp_path / "out",
        allow_stale_head=True,
    )
    with pytest.raises(ValueError) as failure:
        rebuild(request)
    assert str(failure.value) == f"backup source folder not found: {folder}"


@pytest.mark.parametrize("placement", ["root", "inside", "link"])
def test_rebuild_keeps_outputs_outside_the_source(tmp_path: Path, placement: str) -> None:
    root = tmp_path / "source"
    root.mkdir()
    target = root
    if placement == "inside":
        target = root / "new"
    if placement == "link":
        link = tmp_path / "via-link"
        try:
            link.symlink_to(root, target_is_directory=True)
        except OSError as exc:
            pytest.skip(f"symlinks unavailable: {exc}")
        target = link / "new"
    request = RebuildRequest(
        inputs=RecoveryInputs(passphrase="secret"),
        backup_folder=root,
        output_dir=target,
        allow_stale_head=True,
    )
    with pytest.raises(
        ValueError,
        match="rebuild output directory must not be the source folder or inside it",
    ):
        rebuild(request)
    assert not list(root.iterdir())


def test_rebuild_refuses_a_symlink_as_source(tmp_path: Path) -> None:
    root = tmp_path / "source"
    root.mkdir()
    link = tmp_path / "link"
    try:
        link.symlink_to(root, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"symlinks unavailable: {exc}")
    request = RebuildRequest(
        inputs=RecoveryInputs(passphrase="secret"),
        backup_folder=link,
        output_dir=tmp_path / "out",
        allow_stale_head=True,
    )
    with pytest.raises(ValueError, match="backup source folder must not be a symlink"):
        rebuild(request)
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"backup_folder": None}, "REBUILD_SOURCE_REQUIRED"),
        (
            {"inputs": RecoveryInputs(source_paths=[Path("root.pdf")], passphrase="test phrase")},
            "REBUILD_SOURCE_REQUIRED",
        ),
        ({"allow_stale_head": False}, "REBUILD_HEAD_TRUST_REQUIRED"),
        (
            {
                "allow_stale_head": False,
                "backup_folder": None,
                "inputs": RecoveryInputs(source_paths=[Path("root.pdf")], passphrase="test phrase"),
            },
            "REBUILD_HEAD_TRUST_REQUIRED",
        ),
        ({"output_dir": None}, "REBUILD_OUTPUT_REQUIRED"),
        ({"inputs": RecoveryInputs()}, "REBUILD_UNLOCK_REQUIRED"),
        (
            {
                "inputs": RecoveryInputs(
                    passphrase="test phrase",
                    auth_text_file=Path("auth.txt"),
                    auth_payloads_file=Path("auth.payloads"),
                )
            },
            "REBUILD_SIGNATURE_SOURCE_CONFLICT",
        ),
    ],
)
def test_rebuild_refuses_invalid_request_before_opening_inputs(
    tmp_path: Path, changes, code: str
) -> None:
    fields = {
        "backup_folder": tmp_path / "missing",
        "inputs": RecoveryInputs(passphrase="test phrase"),
        "output_dir": tmp_path / "new",
        "allow_stale_head": True,
    }
    request = RebuildRequest(**(fields | changes))
    with pytest.raises(JobValidationError) as failure:
        rebuild(request)
    assert failure.value.code == code
    assert not (tmp_path / "new").exists()


def test_rebuild_revalidates_unchecked_print_choices(tmp_path: Path) -> None:
    request = RebuildRequest(
        inputs=RecoveryInputs(passphrase="test phrase"),
        backup_folder=tmp_path / "missing",
        output_dir=tmp_path / "new",
        allow_stale_head=True,
    )
    with pytest.raises(ValueError, match="QR|qr_chunk_size"):
        rebuild(request.model_copy(update={"qr_chunk_size": 0}))


@pytest.mark.slow
@pytest.mark.parametrize("secret", ["passphrase", "signing key"])
def test_rebuild_checks_incomplete_original_shards_even_when_superseded(
    tmp_path: Path, secret: str
) -> None:
    if secret == "passphrase":
        backup = small_backup(updates=1)
        shards = (*backup.sheets()[:1], *backup.sheets(of=1))
    else:
        backup = small_backup(sealed=True)
        shards = (*backup.sheets(), *backup.signing_sheets()[:1])

    source = write_scans(tmp_path / "source", pages=backup.signed, shards=shards)
    destination = tmp_path / "rebuilt"
    request = RebuildRequest(
        backup_folder=source,
        inputs=RecoveryInputs(passphrase=PASSPHRASE),
        output_dir=destination,
        expected_head_doc_hash=backup.documents[-1].fingerprint,
    )
    with pytest.raises(CommandError) as failure:
        rebuild(request)

    assert failure.value.code == issue_codes.REBUILD_INVALID_POLICY
    assert f"root {secret} shards are under quorum" in failure.value.message
    assert not destination.exists()


def test_rebuild_policy_decodes_unique_sheets_once_and_reuses_verified_quorum() -> None:
    frames = _passphrase_shard_frames()
    with (
        mock.patch.object(keys, "decode_shard_payload", wraps=keys.decode_shard_payload) as decode,
        mock.patch.object(keys, "verify_shard", wraps=keys.verify_shard) as verify,
    ):
        policy = _infer_recovery_sheet_settings(
            source_key_frames=frames,
            passphrase_shard_frames=frames,
            root_doc_id=_ROOT_ID,
            root_doc_hash=_ROOT_HASH,
            sign_pub=_SIGN_PUB,
        )
        assert policy == RebuildSheets(SheetQuorum(2, 3))
        assert decode.call_count == 3
        assert verify.call_count == 3
        validated = keys.validate_decoded_shards(
            [keys.DecodedShard.decode(frame) for frame in frames],
            expected_doc_id=_ROOT_ID,
            expected_doc_hash=_ROOT_HASH,
            expected_sign_pub=_SIGN_PUB,
            key_type=KEY_TYPE_PASSPHRASE,
            secret_label="passphrase",
        )
        decode.reset_mock()
        verify.reset_mock()
        assert (
            _infer_recovery_sheet_settings(
                source_key_frames=frames,
                passphrase_shard_frames=frames,
                root_doc_id=_ROOT_ID,
                root_doc_hash=_ROOT_HASH,
                sign_pub=_SIGN_PUB,
                validated_shards=validated,
            )
            == policy
        )
        assert decode.call_count == 0
        assert verify.call_count == 0
