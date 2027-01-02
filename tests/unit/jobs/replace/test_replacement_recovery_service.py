from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from ethernity.crypto.sharding import LEGACY_SHARD_VERSION, ShardPayload, decode_shard_payload
from ethernity.encoding.framing import Frame
from ethernity.jobs.replace import service
from ethernity.jobs.replace.request import ReplacementRecoveryRequest
from ethernity.jobs.shared import shard_rendering
from ethernity.jobs.shared.events import Event, Phase, event_session
from ethernity.jobs.shared.recovery import keys
from ethernity.jobs.shared.recovery.inputs import RecoveryInputs
from tests.support.backups import (
    PASSPHRASE,
    SETTINGS,
    SmallBackup,
    shard_frame,
    small_backup,
    write_codes,
)

pytestmark = pytest.mark.usefixtures("remember_decryption")


def _binding(backup: SmallBackup):
    root = backup.original
    return dict(
        expected_doc_id=root.signature.doc_id,
        expected_doc_hash=root.doc_hash,
        expected_sign_pub=root.signer,
        allow_unsigned=False,
    )


@pytest.fixture
def new_shards(monkeypatch: pytest.MonkeyPatch) -> list[Frame]:
    """The shards that a replacement prints. Drawing their pages would take most of the time."""

    shards: list[Frame] = []

    def keep(shard: ShardPayload, *, doc_id: bytes, output_dir: str, **_options: object) -> str:
        shards.append(shard_frame(shard, doc_id=doc_id))
        path = Path(output_dir) / f"{shard.key_type}-{shard.share_index}.pdf"
        path.write_bytes(b"a shard")
        return str(path)

    monkeypatch.setattr(shard_rendering, "render_shard_document", keep)
    return shards


def _replace_shards(
    folder: Path,
    *,
    backup: SmallBackup,
    shards: Sequence[Frame] = (),
    signing_key_shards: Sequence[Frame] = (),
    **options: Any,
) -> service.ReplacementResult:
    signing_key_files = (
        [write_codes(folder / "signing-key-shards.txt", signing_key_shards)]
        if signing_key_shards
        else []
    )
    return service.replace_recovery_docs(
        ReplacementRecoveryRequest(
            inputs=RecoveryInputs(
                payloads_file=write_codes(folder / "backup.txt", backup.signed),
                passphrase=PASSPHRASE,
                recovery_payload_files=[write_codes(folder / "old-shards.txt", shards)]
                if shards
                else [],
            ),
            config_path=SETTINGS,
            signing_key_recovery_payload_files=signing_key_files,
            allow_stale_head=True,
            output_dir=folder / "new" / "shards",
            **options,
        )
    )


@pytest.mark.parametrize("legacy", [False, True])
def test_too_few_shards_can_not_be_replaced(tmp_path, new_shards, legacy) -> None:
    backup = small_backup()
    with pytest.raises(ValueError, match=r"need at least 2 validated shard\(s\), got 1") as caught:
        _replace_shards(
            tmp_path,
            backup=backup,
            shards=backup.sheets(legacy=legacy)[:1],
            passphrase_replacement_count=1,
        )

    assert ("legacy v1" in str(caught.value)) == legacy
    assert not new_shards
    assert not (tmp_path / "new").exists()


@pytest.mark.parametrize("legacy", [False, True])
def test_compatible_replacement_at_extension_unlocks_the_original(tmp_path, new_shards, legacy):
    backup = small_backup(updates=1)
    old = backup.sheets(legacy=legacy)[:2]
    result = _replace_shards(tmp_path, backup=backup, shards=old, passphrase_replacement_count=1)

    assert result.selected_extension_index == 1
    if legacy:
        assert len(result.notes) == 1
        assert "Legacy v1 passphrase shards detected" in result.notes[0]
    else:
        assert not result.notes
    (replacement,) = new_shards
    payload = decode_shard_payload(replacement.data)
    assert payload.share_index == 3
    assert payload.version == decode_shard_payload(old[0].data).version
    assert (payload.version == LEGACY_SHARD_VERSION) == legacy
    assert (
        keys.passphrase_from_shard_frames([old[0], replacement], **_binding(backup)) == PASSPHRASE
    )


@pytest.mark.parametrize("sealed", [False, True])
def test_new_sets_unlock_the_original(tmp_path, new_shards, sealed):
    backup = small_backup(updates=0 if sealed else 1, sealed=sealed)
    root = backup.original
    head = None if sealed else backup.updates[0]
    result = _replace_shards(
        tmp_path,
        backup=backup,
        signing_key_shards=backup.signing_sheets() if sealed else (),
        create_signing_key_recovery=True,
    )

    assert result.doc_id == root.signature.doc_id
    assert result.doc_hash == root.doc_hash
    assert result.selected_extension_index == (None if sealed else 1)
    assert result.selected_extension_doc_hash == (head.fingerprint if head else None)
    assert result.signing_key_source == (
        "signing-key shards" if sealed else "embedded signing seed"
    )
    binding = _binding(backup)
    assert keys.passphrase_from_shard_frames(new_shards[:2], **binding) == PASSPHRASE
    assert keys.signing_seed_from_shard_frames(new_shards[3:5], **binding) == backup.seed
    binding["expected_doc_hash"] = head.doc_hash if head else b"h" * 32
    with pytest.raises(ValueError, match="shard doc_hash does not match"):
        keys.passphrase_from_shard_frames(new_shards[:2], **binding)


@pytest.mark.parametrize("source", ["head", "unrelated", "signing"])
def test_correct_frame_id_does_not_override_wrong_shard_fingerprint(tmp_path, new_shards, source):
    backup = small_backup(sealed=True) if source == "signing" else small_backup(updates=1)
    if source == "signing":
        old = small_backup().signing_sheets()
    elif source == "unrelated":
        old = small_backup(sealed=True).sheets()
    else:
        old = backup.sheets(of=1)
    frames = [replace(frame, doc_id=backup.original.signature.doc_id) for frame in old[:2]]

    with pytest.raises(ValueError, match="shard doc_hash does not match"):
        if source == "signing":
            _replace_shards(
                tmp_path, backup=backup, signing_key_shards=frames, create_signing_key_recovery=True
            )
        else:
            _replace_shards(tmp_path, backup=backup, shards=frames, passphrase_replacement_count=1)

    assert not new_shards
    assert not (tmp_path / "new").exists()


def test_replacement_keeps_checked_options_during_progress(
    tmp_path: Path, new_shards: list[Frame]
) -> None:
    request = ReplacementRecoveryRequest(
        inputs=RecoveryInputs(recovery_text=small_backup().original.text, passphrase=PASSPHRASE),
        config_path=SETTINGS,
        output_dir=tmp_path / "checked",
        recovery_document_count=2,
    )

    def edit_during_progress(event: Event) -> None:
        if event is Phase.PLAN:
            request.output_dir = tmp_path / "changed"
            request.recovery_document_count = 3

    with event_session(edit_during_progress):
        service.replace_recovery_docs(request)

    assert request.output_dir == tmp_path / "changed"
    assert not (tmp_path / "changed").exists()
    assert (tmp_path / "checked").is_dir()
    assert len(new_shards) == 2


def test_a_new_set_does_not_look_at_the_old_shards(tmp_path: Path, new_shards: list[Frame]) -> None:
    backup = small_backup()
    stranger = small_backup(seed=b"o" * 32)

    result = _replace_shards(
        tmp_path,
        backup=backup,
        shards=stranger.sheets(legacy=True)[:1],
        signing_key_shards=stranger.signing_sheets()[:1],
        recovery_threshold=2,
        recovery_document_count=2,
    )

    assert result.notes == ()
    assert [decode_shard_payload(frame.data).share_index for frame in new_shards] == [1, 2]
    assert keys.passphrase_from_shard_frames(new_shards, **_binding(backup)) == PASSPHRASE
