# Copyright (C) 2026 Alex Stoyanov
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 3 of the License, or
# (at your option) any later version.

from __future__ import annotations

import unittest
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

import pytest

from ethernity.crypto.signing import AuthPayload, derive_public_key, sign_auth
from ethernity.encoding.framing import Frame, FrameType
from ethernity.extensions import recovery as chain_recovery
from ethernity.extensions.errors import ExtensionRecoveryError
from ethernity.extensions.recovery import ValidatedRecoveryHead
from ethernity.formats.extension_mode import UpdateMode
from ethernity.workflows.recovery.planning import (
    RecoveryPlan,
    RecoveryUnlockStatus,
)
from ethernity.workflows.recovery.source_state import (
    LoadedRecoveryInputs,
    LoadedRecoverySource,
    recovery_source_fields,
)
from ethernity.workflows.replacement_recovery import service as replacement_service
from ethernity.workflows.replacement_recovery.service import (
    _recover_replacement_chain,
    _replacement_from_plan,
    execute_replacement_recovery_operation,
)
from ethernity.workflows.shared import issue_codes
from ethernity.workflows.shared.events import CommandError as ApiCommandError
from ethernity.workflows.shared.requests import RecoveryRequest, ReplacementRecoveryRequest
from tests.support.backups import (
    PASSPHRASE,
    SETTINGS,
    frame,
    recovery_plan,
    small_backup,
    write_codes,
)

ROOT_SIGNING_SEED = b"\x33" * 32
ROOT_SIGN_PUB = derive_public_key(ROOT_SIGNING_SEED)


def _root_auth(doc_hash: bytes = b"\x77" * 32) -> AuthPayload:
    return AuthPayload(
        version=1,
        doc_hash=doc_hash,
        sign_pub=ROOT_SIGN_PUB,
        signature=sign_auth(doc_hash, sign_pub=ROOT_SIGN_PUB, sign_priv=ROOT_SIGNING_SEED),
    )


def _state(*, shard_frames: tuple[Frame, ...] = ()) -> SimpleNamespace:
    return SimpleNamespace(
        config=SimpleNamespace(),
        recover_args=RecoveryRequest(),
        loaded=LoadedRecoveryInputs(
            source=LoadedRecoverySource((), (), (), "Scan", "/tmp/root"),
            shard_frames=shard_frames,
        ),
        signing_key_frames=(),
    )


def _plan(
    *,
    import_documents: tuple[object, ...] = (),
    expected_head_doc_hash: str | None = None,
) -> RecoveryPlan:
    return recovery_plan(
        b"root-ciphertext",
        passphrase="passphrase",
        doc_id=b"\x66" * 8,
        doc_hash=b"\x77" * 32,
        auth_payload=_root_auth(),
        expected_head_doc_hash=expected_head_doc_hash,
        loaded_source=LoadedRecoverySource((), (), import_documents, None, None),
        source=recovery_source_fields("Scan", "/tmp/root", (), ()),
    )


def _manifest() -> SimpleNamespace:
    return SimpleNamespace(
        format_version=1,
        input_origin="file",
        input_roots=(),
        sealed=False,
        signing_seed=ROOT_SIGNING_SEED,
        payload_codec="raw",
        payload_raw_len=0,
        files=(),
    )


def _chain(*, extension: bool = True) -> SimpleNamespace:
    doc_hash = b"\x44" * 32 if extension else b"\x77" * 32
    return SimpleNamespace(
        manifest=_manifest(),
        head=ValidatedRecoveryHead(
            doc_id=b"\x88" * 8 if extension else b"\x66" * 8,
            doc_hash=doc_hash,
            ciphertext=b"extension-ciphertext" if extension else b"root-ciphertext",
            auth_payload=_root_auth(doc_hash),
            auth_status="verified",
            extension_index=1 if extension else None,
        ),
        selected_extension_index=1 if extension else None,
        selected_extension_doc_hash=doc_hash.hex() if extension else None,
    )


class TestReplacementRecoveryPreparation(unittest.TestCase):
    def test_chain_failure_stops_generation_and_preserves_the_error(self) -> None:
        plan = _plan(import_documents=(object(), object()))
        with (
            mock.patch(
                "ethernity.extensions.recovery.recover_chain_entries",
                side_effect=ExtensionRecoveryError(
                    issue_codes.RECOVERY_HEAD_UNTRUSTED,
                    "imported extension chain could not be trusted",
                ),
            ) as recover,
            mock.patch(
                "ethernity.workflows.replacement_recovery.service.create_replacement_documents"
            ) as generate,
            self.assertRaises(ApiCommandError) as caught,
        ):
            _replacement_from_plan(
                plan=plan,
                config=mock.sentinel.config,
                args=ReplacementRecoveryRequest(),
                passphrase_shard_frames=[],
                signing_key_frames=[],
                debug=True,
            )
        recover.assert_called_once_with(plan, debug=True)
        self.assertEqual(caught.exception.code, issue_codes.RECOVERY_HEAD_UNTRUSTED)
        self.assertIn("chain could not be trusted", caught.exception.message)
        generate.assert_not_called()

    def test_execution_preserves_the_passphrase_recovered_from_shards(self) -> None:
        shard_frame = frame(
            b"shard", frame_type=FrameType.KEY_DOCUMENT, doc_id=b"\x66" * 8, index=1
        )
        plan = replace(
            _plan(),
            unlock=RecoveryUnlockStatus(
                mode="shards",
                passphrase_provided=False,
                validated_shard_count=2,
                required_shard_threshold=2,
                satisfied=True,
                resolved_passphrase="derived-passphrase",
                shard_share_count=3,
            ),
        )
        with (
            mock.patch(
                "ethernity.workflows.replacement_recovery.service._load_replacement_input_state",
                return_value=_state(shard_frames=(shard_frame,)),
            ),
            mock.patch(
                "ethernity.workflows.replacement_recovery.service.build_recovery_plan",
                return_value=plan,
            ) as build,
            mock.patch(
                "ethernity.workflows.replacement_recovery.service._recover_replacement_chain",
                return_value=_chain(extension=False),
            ),
            mock.patch(
                "ethernity.workflows.replacement_recovery.service.create_replacement_documents"
            ) as generate,
        ):
            execute_replacement_recovery_operation(ReplacementRecoveryRequest())
        self.assertEqual(build.call_args.args[0].shard_frames, (shard_frame,))
        self.assertEqual(generate.call_args.args[0].passphrase, "derived-passphrase")
        self.assertEqual(generate.call_args.kwargs["passphrase_shard_frames"], [shard_frame])

    def test_execute_passes_selected_head_without_root_directory(self) -> None:
        args = ReplacementRecoveryRequest(
            scan_paths=["/tmp/root"],
            extension_index=0,
            expected_head_doc_hash="ab" * 32,
        )
        captured: dict[str, object] = {}

        def capture_plan(loaded, request, **kwargs):
            captured.update(
                extension_index=request.extension_index,
                expected_head_doc_hash=request.expected_head_doc_hash,
            )
            raise RuntimeError("stop")

        with (
            mock.patch(
                "ethernity.workflows.replacement_recovery.service._load_replacement_input_state",
                return_value=SimpleNamespace(
                    **{
                        **vars(_state()),
                        "recover_args": replace(args.recovery_request(), extension_index=0),
                    }
                ),
            ),
            mock.patch(
                "ethernity.workflows.replacement_recovery.service.build_recovery_plan",
                side_effect=capture_plan,
            ),
            self.assertRaisesRegex(RuntimeError, "stop"),
        ):
            execute_replacement_recovery_operation(args)

        self.assertNotIn("root_dir", captured)
        self.assertEqual(captured["extension_index"], 0)
        self.assertEqual(captured["expected_head_doc_hash"], "ab" * 32)

    def test_execute_missing_auth_raises_issue_code(self) -> None:
        args = ReplacementRecoveryRequest(payloads_file="main.txt")
        with (
            mock.patch(
                "ethernity.workflows.replacement_recovery.service._load_replacement_input_state",
                return_value=_state(),
            ),
            mock.patch(
                "ethernity.workflows.replacement_recovery.service._build_replacement_recovery_plan",
                return_value=SimpleNamespace(auth_payload=None),
            ),
            mock.patch(
                "ethernity.workflows.replacement_recovery.service.create_replacement_documents"
            ) as generate,
            self.assertRaises(ApiCommandError) as caught,
        ):
            execute_replacement_recovery_operation(args)

        self.assertEqual(caught.exception.code, issue_codes.AUTH_REQUIRED)
        generate.assert_not_called()

    def test_replacement_chain_delegates_to_shared_recovery_service(self) -> None:
        plan = _plan(import_documents=(object(), object()))
        chain = _chain()
        with mock.patch(
            "ethernity.extensions.recovery.recover_chain_entries",
            return_value=chain,
        ) as recover:
            actual = _recover_replacement_chain(plan, debug=True, allow_stale_head=True)

        self.assertIs(actual, chain)
        recover.assert_called_once_with(plan, debug=True)

    def test_replacement_requires_stale_head_acknowledgement(self) -> None:
        plan = _plan(import_documents=(object(), object()))
        with (
            mock.patch(
                "ethernity.extensions.recovery.recover_chain_entries",
                return_value=_chain(),
            ),
            self.assertRaises(ApiCommandError) as caught,
        ):
            _recover_replacement_chain(plan, debug=False)

        self.assertEqual(caught.exception.code, issue_codes.RECOVERY_HEAD_UNTRUSTED)
        self.assertEqual(caught.exception.details["validated_head_index"], 1)


@pytest.fixture
def generate(monkeypatch: pytest.MonkeyPatch) -> mock.Mock:
    """Takes what the new shards would be made from, and makes none."""

    made = mock.Mock()
    monkeypatch.setattr(replacement_service, "create_replacement_documents", made)
    return made


def _replace_shards(folder: Path, codes: Sequence[Frame], *, debug: bool = False, **options: Any):
    """Replace the shards of the backup that has these codes."""

    return execute_replacement_recovery_operation(
        ReplacementRecoveryRequest(
            config_path=SETTINGS,
            payloads_file=write_codes(folder / "backup.txt", codes),
            output_dir=folder / "shards",
            shard_threshold=2,
            shard_count=2,
            **options,
        ),
        debug=debug,
    )


@pytest.mark.usefixtures("remember_decryption")
def test_a_backup_that_lacks_an_update_gets_no_new_shards(
    tmp_path: Path, generate: mock.Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    backup = small_backup(updates=2, mode=UpdateMode.INCREMENTAL)
    last = backup.updates[1]
    recover = mock.Mock(wraps=chain_recovery.recover_chain_entries)
    monkeypatch.setattr(chain_recovery, "recover_chain_entries", recover)

    with pytest.raises(ApiCommandError) as caught:
        _replace_shards(
            tmp_path,
            (*backup.original.signed, *last.signed),
            passphrase=PASSPHRASE,
            allow_stale_head=True,
            debug=True,
        )

    assert caught.value.code == issue_codes.RECOVERY_HEAD_UNTRUSTED
    assert "recovery head could not be trusted" in caught.value.message
    assert caught.value.details["stage"] == "replay"
    assert caught.value.details["failure_head_doc_hash"] == last.fingerprint
    recover.assert_called_once_with(mock.ANY, debug=True)
    assert recover.call_args.args[0].doc_hash == backup.original.doc_hash
    generate.assert_not_called()


@pytest.mark.usefixtures("remember_decryption")
def test_new_shards_hold_the_passphrase_that_the_old_ones_gave(
    tmp_path: Path, generate: mock.Mock
) -> None:
    backup = small_backup()
    old = backup.sheets()[:2]

    result = _replace_shards(
        tmp_path,
        backup.signed,
        shard_payload_files=[write_codes(tmp_path / "old-shards.txt", old)],
    )

    assert result is generate.return_value
    generate.assert_called_once()
    assert generate.call_args.args[0].passphrase == PASSPHRASE
    assert generate.call_args.kwargs["passphrase_shard_frames"] == list(old)


def test_shards_of_another_backup_give_no_new_ones(tmp_path: Path, generate: mock.Mock) -> None:
    others = write_codes(tmp_path / "others.txt", small_backup(seed=b"o" * 32).sheets())

    with pytest.raises(ValueError, match="shard payload doc_id does not match"):
        _replace_shards(tmp_path, small_backup().signed, shard_payload_files=[others])

    generate.assert_not_called()


@pytest.mark.usefixtures("remember_decryption")
def test_the_original_can_be_chosen_and_named_as_the_latest(
    tmp_path: Path, generate: mock.Mock
) -> None:
    backup = small_backup(updates=1)

    _replace_shards(
        tmp_path,
        backup.signed,
        passphrase=PASSPHRASE,
        extension_index=0,
        expected_head_doc_hash=backup.original.fingerprint,
    )

    generate.assert_called_once()
    material = generate.call_args.args[0]
    assert material.trust.doc_hash == backup.original.doc_hash
    assert material.selected_extension_index is None
    assert material.selected_extension_doc_hash is None


@pytest.mark.usefixtures("remember_decryption")
def test_another_backup_named_as_the_latest_is_refused(tmp_path: Path, generate: mock.Mock) -> None:
    backup = small_backup(updates=1)

    with pytest.raises(ApiCommandError) as caught:
        _replace_shards(
            tmp_path,
            backup.signed,
            passphrase=PASSPHRASE,
            extension_index=0,
            expected_head_doc_hash="ab" * 32,
        )

    assert caught.value.code == issue_codes.RECOVERY_HEAD_UNTRUSTED
    assert caught.value.details["expected_head_doc_hash"] == "ab" * 32
    assert caught.value.details["validated_head_doc_hash"] == backup.original.fingerprint
    generate.assert_not_called()


if __name__ == "__main__":
    unittest.main()
