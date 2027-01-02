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
from unittest import mock

import pytest

from ethernity.core.models import DocumentPlan, ShardingConfig, SigningSeedMode
from ethernity.crypto.sharding import KEY_TYPE_PASSPHRASE
from ethernity.extensions.errors import ExtensionRecoveryError
from ethernity.formats.extension_mode import UpdateMode
from ethernity.jobs.rebuild import service
from ethernity.jobs.rebuild.policy import RebuildSheets
from ethernity.jobs.rebuild.request import RebuildRequest
from ethernity.jobs.rebuild.service import (
    _infer_recovery_sheet_settings,
    rebuild,
)
from ethernity.jobs.shared import events, issue_codes
from ethernity.jobs.shared.backup_facts import BackupResult, SheetQuorum
from ethernity.jobs.shared.events import CommandError
from ethernity.jobs.shared.issues import JobValidationError
from ethernity.jobs.shared.recovery import keys
from ethernity.jobs.shared.recovery.inputs import RecoveryInputs
from ethernity.qr import scan as qr_scan
from tests.support.backups import (
    FILES,
    PASSPHRASE,
    UPDATES,
    auth_frame,
    small_backup,
    write_codes,
    write_scans,
)


@pytest.fixture
def folder(tmp_path) -> RebuildRequest:
    source = tmp_path / "source"
    source.mkdir()
    return RebuildRequest(
        inputs=RecoveryInputs(passphrase=PASSPHRASE),
        backup_folder=source,
        output_dir=tmp_path / "out",
        allow_stale_head=True,
    )


@pytest.fixture
def publish(monkeypatch, tmp_path, remember_decryption):
    # Decode our own PNG files in process to avoid starting a worker per code.
    monkeypatch.setattr(
        qr_scan,
        "_scan_one_path_disposable",
        lambda path, **_: qr_scan._scan_one_path_worker(str(path)),
    )
    result = BackupResult(
        doc_id=b"\xaa" * 8,
        doc_hash=b"\xaa" * 32,
        qr_path=tmp_path / "qr.pdf",
        recovery_path=tmp_path / "recovery.pdf",
        shard_paths=(),
        signing_key_shard_paths=(),
    )
    write = mock.create_autospec(service.run_backup, return_value=result)
    monkeypatch.setattr(service, "run_backup", write)
    return write


def test_empty_source_reports_scan_failure(folder) -> None:
    with pytest.raises(ValueError, match="scan failed: no scan files found in directory"):
        rebuild(folder)


def test_signing_shards_are_identified_by_payload() -> None:
    backup = small_backup()
    root = backup.original
    policy = _infer_recovery_sheet_settings(
        source_key_frames=backup.signing_sheets(total=4)[:2],
        root_doc_id=root.signature.doc_id,
        root_doc_hash=root.doc_hash,
        sign_pub=root.signer,
    )
    assert policy == RebuildSheets(None, SheetQuorum(2, 4))


def test_shards_are_selected_by_binding_regardless_of_location() -> None:
    backup = small_backup()
    root = backup.original
    original = backup.sheets()[:2]
    other = small_backup(sealed=True).sheets(total=5)[:2]
    policy = _infer_recovery_sheet_settings(
        source_key_frames=(*other, *original),
        root_doc_id=root.signature.doc_id,
        root_doc_hash=root.doc_hash,
        sign_pub=root.signer,
    )
    assert policy == RebuildSheets(SheetQuorum(2, 3))


@pytest.mark.parametrize("stage", ["root_shard_policy", "source_shard_policy"])
def test_shards_require_a_trusted_signing_key(stage) -> None:
    is_root = stage == "root_shard_policy"
    backup = small_backup(updates=1)
    root = backup.original
    frames = backup.sheets(of=0 if is_root else 1)[:2]
    with pytest.raises(CommandError) as failure:
        _infer_recovery_sheet_settings(
            root_doc_id=root.signature.doc_id,
            root_doc_hash=root.doc_hash,
            sign_pub=None,
            passphrase_shard_frames=frames if is_root else (),
            source_key_frames=() if is_root else frames,
            selected_extension_doc_hash=None if is_root else backup.updates[0].fingerprint,
        )
    assert failure.value.code == issue_codes.REBUILD_INVALID_POLICY
    assert failure.value.details == {"stage": stage}


@pytest.mark.parametrize("source", ["root", "update", "both"])
def test_selected_head_inherits_unlock_shards_without_print_consent(
    folder, publish, source, tmp_path
) -> None:
    if source == "root":
        backup = small_backup(sealed=True)
        frames = backup.sheets()[:2]
    else:
        backup = small_backup(updates=1)
        frames = backup.sheets(of=1)[:2]
        if source == "both":
            frames += backup.sheets(total=5)[:2]
    write_scans(folder.backup_folder, pages=backup.signed)
    folder.inputs = RecoveryInputs(
        recovery_payload_files=[write_codes(tmp_path / "sheets.txt", frames)]
    )

    result = rebuild(folder)

    assert result.backup is publish.return_value
    plan = publish.call_args.kwargs["plan"]
    assert plan.sharding == ShardingConfig(2, 3)
    assert plan.sealed == (source == "root")


def test_wrong_update_shard_id_prevents_publication(folder, publish):
    backup = small_backup(updates=1)
    wrong = replace(backup.sheets(of=1)[0], doc_id=b"x" * 8)
    write_scans(folder.backup_folder, pages=backup.signed, shards=[wrong])

    with pytest.raises(CommandError) as failure:
        rebuild(folder)
    assert failure.value.code == issue_codes.REBUILD_INVALID_POLICY
    assert failure.value.details == {"stage": "source_shard_policy"}
    publish.assert_not_called()


def test_untrusted_head_stops_publication(folder, publish):
    backup = small_backup(updates=2, mode=UpdateMode.INCREMENTAL)
    last = backup.updates[-1]
    write_scans(folder.backup_folder, original=backup.original.signed, latest=last.signed)

    with pytest.raises(CommandError) as failure:
        rebuild(folder)
    error = failure.value
    assert error.code == issue_codes.RECOVERY_HEAD_UNTRUSTED
    assert str(error) == (
        "latest supplied rebuild head could not be trusted; no rebuilt backup was created: "
        "extension index sequence is invalid: expected 1, got 2"
    )
    assert error.details["backup_created"] is False
    assert error.details["failure_head_doc_hash"] == last.fingerprint
    assert error.details["validated_head_doc_hash"] == backup.original.fingerprint
    publish.assert_not_called()


def test_other_recovery_errors_are_preserved(folder, publish):
    root = small_backup().original
    signature = auth_frame(root.doc_hash, signing_seed=b"x" * 32)
    write_scans(folder.backup_folder, pages=(*root.pages, signature))

    with pytest.raises(ExtensionRecoveryError) as failure:
        rebuild(folder)
    assert failure.value.code == issue_codes.ROOT_SIGNING_KEY_MISMATCH
    assert failure.value.details["stage"] == "auth"
    publish.assert_not_called()


def test_reuses_root_signing_seed_and_inherited_policy(tmp_path, publish):
    backup = small_backup(updates=1)
    source = write_scans(
        tmp_path / "scans",
        pages=backup.signed,
        red=backup.sheets()[:2],
        blue=backup.signing_sheets(total=3)[:2],
    )
    request = RebuildRequest(
        inputs=RecoveryInputs(source_paths=sorted(source.iterdir()), passphrase=PASSPHRASE),
        expected_head_doc_hash=backup.updates[0].fingerprint,
        output_dir=tmp_path / "out",
    )

    result = rebuild(request)
    assert result.signing_key_preserved
    publish.assert_called_once()
    options = publish.call_args.kwargs
    plan = options["plan"]
    assert plan.sharding == plan.signing_seed_sharding == ShardingConfig(2, 3)
    assert plan.signing_seed_mode == SigningSeedMode.SHARDED
    assert not plan.sealed
    assert options["output_dir"] == request.output_dir
    assert options["passphrase"] == PASSPHRASE
    assert options["signing_seed_override"] == backup.seed
    assert {f.relative_path: f.data for f in options["input_files"]} == FILES | UPDATES[0]
    assert options["input_origin"] == "directory"
    assert options["input_roots"] == ("reconstructed-state",)
    assert options["render_origin"].kind == "rebuilt_backup"
    assert options["publication_durability"] == "required"


def test_rebuild_refuses_passphrase_and_explicit_shards_together(folder, publish, tmp_path):
    backup = small_backup()
    write_scans(folder.backup_folder, pages=backup.signed)
    folder.inputs.recovery_payload_files = [write_codes(tmp_path / "sheets.txt", backup.sheets())]

    with pytest.raises(ValueError, match="either shard inputs or passphrase"):
        rebuild(folder)
    publish.assert_not_called()
    assert not folder.output_dir.exists()


@pytest.mark.parametrize("sealed", [False, True])
def test_rebuild_requires_root_auth(folder, publish, sealed):
    write_scans(folder.backup_folder, pages=small_backup(sealed=sealed).original.pages)
    folder.allow_printed_passphrase = True

    with pytest.raises(keys.AuthValidationError) as failure:
        rebuild(folder)
    assert failure.value.code == issue_codes.AUTH_PAYLOAD_MISSING
    publish.assert_not_called()
    assert not folder.output_dir.exists()


def test_signing_shards_require_passphrase_shards(folder, publish):
    backup = small_backup()
    write_scans(folder.backup_folder, pages=backup.signed, shards=backup.signing_sheets())
    with pytest.raises(ValueError, match="signing-key shards require passphrase shards"):
        rebuild(folder)
    publish.assert_not_called()


def test_print_consent_is_required_before_publication(folder, publish):
    write_scans(folder.backup_folder, pages=small_backup().signed)
    with pytest.raises(ValueError, match="requires consent"):
        rebuild(folder)
    publish.assert_not_called()


def test_checked_destination_and_consent_survive_edits_during_recovery(folder, publish):
    write_scans(folder.backup_folder, pages=small_backup(sealed=True).signed)
    destination = folder.output_dir

    def edit(event: events.Event) -> None:
        if event is events.Phase.SOURCE:
            folder.output_dir = folder.backup_folder / "changed"
            folder.allow_printed_passphrase = True

    confirm = mock.Mock(return_value=True)
    with events.event_session(edit):
        rebuild(folder, confirm_printed_passphrase=confirm)
    assert folder.allow_printed_passphrase
    confirm.assert_called_once_with()
    assert publish.call_args.kwargs["output_dir"] == destination
    assert publish.call_args.kwargs["plan"] == DocumentPlan(sealed=True)
    assert publish.call_args.kwargs["signing_seed_override"] is None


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


def test_rebuild_infers_the_same_policy_from_repeated_or_prevalidated_sheets() -> None:
    backup = small_backup()
    root = backup.original
    frames = backup.sheets()
    validated = keys.validate_decoded_shards(
        [keys.DecodedShard.decode(frame) for frame in frames],
        expected_doc_id=root.signature.doc_id,
        expected_doc_hash=root.doc_hash,
        expected_sign_pub=root.signer,
        key_type=KEY_TYPE_PASSPHRASE,
        secret_label="passphrase",
    )
    for quorum in ((), validated):
        policy = _infer_recovery_sheet_settings(
            source_key_frames=frames,
            passphrase_shard_frames=frames,
            root_doc_id=root.signature.doc_id,
            root_doc_hash=root.doc_hash,
            sign_pub=root.signer,
            validated_shards=quorum,
        )
        assert policy == RebuildSheets(SheetQuorum(2, 3))
