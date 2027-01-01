# Copyright (C) 2026 Alex Stoyanov
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 3 of the License, or
# (at your option) any later version.

from __future__ import annotations

import tempfile
import unittest
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

import pytest

from ethernity.crypto.signing import AuthPayload, derive_public_key, sign_auth
from ethernity.encoding.framing import Frame
from ethernity.extensions import recovery as chain_recovery
from ethernity.extensions.recovery import ValidatedRecoveryHead
from ethernity.formats.extension_mode import UpdateMode
from ethernity.jobs.replace import service as replacement_service
from ethernity.jobs.replace.request import ReplacementRecoveryRequest
from ethernity.jobs.replace.service import (
    _recover_replacement_chain,
    replace_recovery_docs,
)
from ethernity.jobs.shared import issue_codes
from ethernity.jobs.shared.events import CommandError as ApiCommandError
from ethernity.jobs.shared.recovery.planning import RecoveryPlan
from ethernity.jobs.shared.recovery.session import RecoverySession
from ethernity.jobs.shared.recovery.source_state import (
    LoadedRecoveryInputs,
    LoadedRecoverySource,
    recovery_source_fields,
)
from ethernity.jobs.shared.requests import RecoveryRequest
from tests.support.backups import (
    PASSPHRASE,
    SETTINGS,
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


def _state() -> SimpleNamespace:
    return SimpleNamespace(
        config=SimpleNamespace(),
        recover_args=RecoveryRequest(),
        loaded=LoadedRecoveryInputs(
            source=LoadedRecoverySource((), (), (), "Scan", "/tmp/root"),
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


def _chain() -> SimpleNamespace:
    doc_hash = b"\x44" * 32
    return SimpleNamespace(
        manifest=_manifest(),
        head=ValidatedRecoveryHead(
            doc_id=b"\x88" * 8,
            doc_hash=doc_hash,
            ciphertext=b"extension-ciphertext",
            auth_payload=_root_auth(doc_hash),
            auth_status="verified",
            extension_index=1,
        ),
        selected_extension_index=1,
        selected_extension_doc_hash=doc_hash.hex(),
    )


class TestReplacementRecoveryPreparation(unittest.TestCase):
    def test_execute_missing_auth_raises_issue_code(self) -> None:
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        args = ReplacementRecoveryRequest(
            payloads_file=folder / "main.txt",
            passphrase=PASSPHRASE,
            output_dir=folder / "new-shards",
        )
        with (
            mock.patch(
                "ethernity.jobs.replace.service._load_replacement_input_state",
                return_value=_state(),
            ),
            mock.patch(
                "ethernity.jobs.replace.service._build_replacement_recovery_plan",
                return_value=SimpleNamespace(auth_payload=None),
            ),
            mock.patch("ethernity.jobs.replace.service.create_replacement_documents") as generate,
            self.assertRaises(ApiCommandError) as caught,
        ):
            replace_recovery_docs(args)

        self.assertEqual(caught.exception.code, issue_codes.AUTH_REQUIRED)
        generate.assert_not_called()

    def test_replacement_chain_delegates_to_shared_recovery_service(self) -> None:
        plan = _plan(import_documents=(object(), object()))
        chain = _chain()
        with mock.patch(
            "ethernity.extensions.recovery.recover_chain_entries",
            return_value=chain,
        ) as recover:
            actual = _recover_replacement_chain(
                plan, session=RecoverySession(), allow_stale_head=True
            )

        self.assertIs(actual, chain)
        recover.assert_called_once_with(plan, debug=False)

    def test_replacement_requires_stale_head_acknowledgement(self) -> None:
        plan = _plan(import_documents=(object(), object()))
        with (
            mock.patch(
                "ethernity.extensions.recovery.recover_chain_entries",
                return_value=_chain(),
            ),
            self.assertRaises(ApiCommandError) as caught,
        ):
            _recover_replacement_chain(plan, session=RecoverySession(), allow_stale_head=False)

        self.assertEqual(caught.exception.code, issue_codes.RECOVERY_HEAD_UNTRUSTED)
        self.assertEqual(caught.exception.details["validated_head_index"], 1)


@pytest.fixture
def generate(monkeypatch: pytest.MonkeyPatch) -> mock.Mock:
    """Takes what the new shards would be made from, and makes none."""

    made = mock.Mock()
    monkeypatch.setattr(replacement_service, "create_replacement_documents", made)
    return made


def _replace_shards(folder: Path, codes: Sequence[Frame], **options: Any):
    """Replace the shards of the backup that has these codes."""

    return replace_recovery_docs(
        ReplacementRecoveryRequest(
            config_path=SETTINGS,
            payloads_file=write_codes(folder / "backup.txt", codes),
            output_dir=folder / "shards",
            recovery_threshold=2,
            recovery_document_count=2,
            **options,
        )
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
        )

    assert caught.value.code == issue_codes.RECOVERY_HEAD_UNTRUSTED
    assert "recovery head could not be trusted" in caught.value.message
    assert caught.value.details["stage"] == "replay"
    assert caught.value.details["failure_head_doc_hash"] == last.fingerprint
    recover.assert_called_once_with(mock.ANY, debug=False)
    assert recover.call_args.args[0].doc_hash == backup.original.doc_hash
    generate.assert_not_called()


@pytest.mark.usefixtures("remember_decryption")
def test_new_shards_hold_the_passphrase_that_the_old_ones_gave(
    tmp_path: Path, generate: mock.Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    backup = small_backup()
    old = backup.sheets()[:2]
    plan = mock.Mock(wraps=replacement_service.build_recovery_plan)
    monkeypatch.setattr(replacement_service, "build_recovery_plan", plan)

    result = _replace_shards(
        tmp_path,
        backup.signed,
        recovery_payload_files=[write_codes(tmp_path / "old-shards.txt", old)],
    )

    assert result is generate.return_value
    plan.assert_called_once()
    assert plan.call_args.args[0].shard_frames == old
    generate.assert_called_once()
    assert generate.call_args.args[0].passphrase == PASSPHRASE
    assert generate.call_args.kwargs["passphrase_shard_frames"] == list(old)


def test_shards_of_another_backup_give_no_new_ones(tmp_path: Path, generate: mock.Mock) -> None:
    others = write_codes(tmp_path / "others.txt", small_backup(seed=b"o" * 32).sheets())

    with pytest.raises(ValueError, match="shard payload doc_id does not match"):
        _replace_shards(tmp_path, small_backup().signed, recovery_payload_files=[others])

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
