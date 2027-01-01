# Copyright (C) 2026 Alex Stoyanov
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 3 of the License, or
# (at your option) any later version.

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

import pytest

from ethernity.crypto.sharding import recover_passphrase
from ethernity.encoding.framing import Frame
from ethernity.extensions import recovery as chain_recovery
from ethernity.formats.extension_mode import UpdateMode
from ethernity.jobs.replace import service as replacement_service
from ethernity.jobs.replace.request import ReplacementRecoveryRequest
from ethernity.jobs.replace.service import replace_recovery_docs
from ethernity.jobs.shared import issue_codes
from ethernity.jobs.shared.events import CommandError
from ethernity.jobs.shared.recovery.inputs import RecoveryInputs
from tests.support.backups import PASSPHRASE, SETTINGS, small_backup, write_codes


@pytest.fixture
def generate(monkeypatch: pytest.MonkeyPatch) -> mock.Mock:
    """Capture the new shards just before rendering."""

    made = mock.Mock(return_value=((), ()))
    monkeypatch.setattr(replacement_service, "publish_shards", made)
    return made


def _replace_shards(
    folder: Path,
    codes: Sequence[Frame],
    *,
    passphrase: str | None = None,
    recovery_payload_files: list[Path] | None = None,
    **options: Any,
):
    """Replace the shards of the backup that has these codes."""

    return replace_recovery_docs(
        ReplacementRecoveryRequest(
            inputs=RecoveryInputs(
                payloads_file=write_codes(folder / "backup.txt", codes),
                passphrase=passphrase,
                recovery_payload_files=recovery_payload_files or [],
            ),
            config_path=SETTINGS,
            output_dir=folder / "shards",
            recovery_threshold=2,
            recovery_document_count=2,
            **options,
        )
    )


def test_missing_auth_in_recovery_plan_blocks_publication(tmp_path, monkeypatch, generate):
    monkeypatch.setattr(
        replacement_service,
        "_build_replacement_recovery_plan",
        lambda *args: SimpleNamespace(auth_payload=None),
    )
    with pytest.raises(CommandError) as caught:
        _replace_shards(tmp_path, small_backup().signed, passphrase=PASSPHRASE)

    assert caught.value.code == issue_codes.AUTH_REQUIRED
    generate.assert_not_called()


@pytest.mark.usefixtures("remember_decryption")
def test_replacement_requires_acknowledgement_of_an_unconfirmed_head(tmp_path, generate):
    backup = small_backup(updates=1)
    with pytest.raises(CommandError) as caught:
        _replace_shards(tmp_path, backup.signed, passphrase=PASSPHRASE)

    assert caught.value.code == issue_codes.RECOVERY_HEAD_UNTRUSTED
    assert caught.value.details["validated_head_index"] == 1
    assert caught.value.details["validated_head_doc_hash"] == backup.updates[0].fingerprint
    generate.assert_not_called()

    result = _replace_shards(tmp_path, backup.signed, passphrase=PASSPHRASE, allow_stale_head=True)
    assert result.selected_extension_index == 1
    assert result.selected_extension_doc_hash == backup.updates[0].fingerprint
    generate.assert_called_once()


@pytest.mark.usefixtures("remember_decryption")
def test_a_backup_that_lacks_an_update_gets_no_new_shards(
    tmp_path: Path, generate: mock.Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    backup = small_backup(updates=2, mode=UpdateMode.INCREMENTAL)
    last = backup.updates[1]
    recover = mock.Mock(wraps=chain_recovery.recover_chain_entries)
    monkeypatch.setattr(chain_recovery, "recover_chain_entries", recover)

    with pytest.raises(CommandError) as caught:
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
    plan = mock.Mock(wraps=replacement_service.inspect_loaded_recovery)
    monkeypatch.setattr(replacement_service, "inspect_loaded_recovery", plan)

    result = _replace_shards(
        tmp_path,
        backup.signed,
        recovery_payload_files=[write_codes(tmp_path / "old-shards.txt", old)],
    )

    assert result.doc_hash == backup.original.doc_hash
    plan.assert_called_once()
    assert plan.call_args.args[0].shard_frames == old
    generate.assert_called_once()
    assert recover_passphrase(generate.call_args.args[0]) == PASSPHRASE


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

    result = _replace_shards(
        tmp_path,
        backup.signed,
        passphrase=PASSPHRASE,
        extension_index=0,
        expected_head_doc_hash=backup.original.fingerprint,
    )

    generate.assert_called_once()
    shards = generate.call_args.args[0]
    assert len(shards) == 2
    assert all(shard.doc_hash == backup.original.doc_hash for shard in shards)
    assert recover_passphrase(shards) == PASSPHRASE
    assert result.selected_extension_index is None
    assert result.selected_extension_doc_hash is None


@pytest.mark.usefixtures("remember_decryption")
def test_another_backup_named_as_the_latest_is_refused(tmp_path: Path, generate: mock.Mock) -> None:
    backup = small_backup(updates=1)

    with pytest.raises(CommandError) as caught:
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
