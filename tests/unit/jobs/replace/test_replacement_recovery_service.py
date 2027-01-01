from __future__ import annotations

import tempfile
import unittest
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

from ethernity.crypto.sharding import LEGACY_SHARD_VERSION, ShardPayload
from ethernity.encoding.framing import Frame
from ethernity.jobs.replace import service as replacement_service
from ethernity.jobs.replace.request import (
    ReplacementRecoveryRequest,
    require_replacement_recovery_output_available,
)
from ethernity.jobs.replace.service import ReplacementResult
from ethernity.jobs.shared import issue_codes, shard_rendering
from ethernity.jobs.shared.events import (
    CommandError as ApiCommandError,
    Event,
    Phase,
    event_session,
)
from ethernity.jobs.shared.recovery.keys import passphrase_from_shard_frames
from tests.support.backups import (
    PASSPHRASE,
    SETTINGS,
    SmallBackup,
    shard_frame,
    small_backup,
    write_codes,
)


class TestReplacementRecoveryService(unittest.TestCase):
    def test_replacement_requires_output_selection(self) -> None:
        args = ReplacementRecoveryRequest(
            payloads_file="qr.txt",
            passphrase="passphrase",
            create_passphrase_recovery=False,
            create_signing_key_recovery=False,
        )

        (issue,) = args.replacement_option_issues()
        assert issue.code == "REPLACE_RECOVERY_DOCUMENT_TYPE_REQUIRED"

    def test_output_preflight_rejects_dangling_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            output_dir = Path(tmpdir) / "replacement"
            try:
                output_dir.symlink_to(Path(tmpdir) / "missing", target_is_directory=True)
            except OSError as exc:
                self.skipTest(f"symlinks unavailable: {exc}")

            with self.assertRaisesRegex(ValueError, "output directory already exists"):
                require_replacement_recovery_output_available(output_dir)

    def test_replacement_requires_matching_inputs(self) -> None:
        args = ReplacementRecoveryRequest(
            payloads_file="qr.txt",
            passphrase="passphrase",
            passphrase_replacement_count=1,
            create_signing_key_recovery=False,
        )

        (issue,) = args.replacement_option_issues()
        assert issue.code == "REPLACE_RECOVERY_PASSPHRASE_REPLACEMENT_INPUT_REQUIRED"

    def test_replacement_accepts_scan_only_passphrase_replacement_inputs(
        self,
    ) -> None:
        args = ReplacementRecoveryRequest(
            payloads_file="qr.txt",
            passphrase="passphrase",
            recovery_documents=[Path("old-passphrase-shard.pdf")],
            passphrase_replacement_count=1,
            create_signing_key_recovery=False,
        )

        assert not args.replacement_option_issues()

    @mock.patch(
        "ethernity.jobs.replace.service.RecoveryTrust.validated_shards",
        side_effect=replacement_service.InsufficientShardError(
            threshold=2,
            provided_count=1,
            secret_label="passphrase",
            shard_version=1,
        ),
    )
    def test_replacement_payload_resolution_preserves_legacy_version_under_quorum(
        self,
        _validated_shards: mock.MagicMock,
    ) -> None:
        resolution = replacement_service._replacement_payloads_from_frames(
            [mock.Mock()],
            doc_id=b"d" * 16,
            doc_hash=b"h" * 32,
            sign_pub=b"p" * 32,
            key_type="passphrase",
            secret_label="passphrase",
        )

        self.assertTrue(resolution.under_quorum)
        self.assertTrue(resolution.uses_legacy_shards)

    def test_require_replacement_payloads_adds_legacy_hint_for_under_quorum_inputs(
        self,
    ) -> None:
        resolution = replacement_service._ReplacementShardResolution(
            provided_count=1,
            threshold=2,
            shard_version=1,
        )

        with self.assertRaisesRegex(ValueError, "legacy v1"):
            replacement_service._require_replacement_payloads(
                resolution,
                secret_label="passphrase",
            )

    def test_legacy_replacement_notes_only_apply_to_replacement_requests(self) -> None:
        notes = replacement_service._legacy_replacement_notes(
            passphrase_resolution=replacement_service._ReplacementShardResolution(shard_version=1),
            signing_resolution=replacement_service._ReplacementShardResolution(shard_version=1),
            args=ReplacementRecoveryRequest(),
        )

        self.assertEqual(notes, ())

    def test_recover_signing_seed_requires_shards_with_issue_code(self) -> None:
        with self.assertRaises(ApiCommandError) as caught:
            replacement_service._recover_signing_seed(
                manifest_signing_seed=None,
                signing_key_frames=[],
                doc_id=b"d" * 16,
                doc_hash=b"h" * 32,
                expected_sign_pub=b"p" * 32,
            )

        self.assertEqual(caught.exception.code, issue_codes.SIGNING_KEY_SHARDS_REQUIRED)


@pytest.fixture
def new_shards(monkeypatch: pytest.MonkeyPatch) -> list[ShardPayload]:
    """The shards that a replacement prints. Drawing their pages would take most of the time."""

    shards: list[ShardPayload] = []

    def keep(shard: ShardPayload, *, output_dir: str, **_options: object) -> str:
        shards.append(shard)
        path = Path(output_dir) / f"{shard.key_type}-{shard.share_index}.pdf"
        path.write_bytes(b"a shard")
        return str(path)

    monkeypatch.setattr(shard_rendering, "render_shard_document", keep)
    return shards


def _replace_shards(
    folder: Path,
    *,
    shards: Sequence[Frame],
    signing_key_shards: Sequence[Frame] = (),
    **options: Any,
) -> ReplacementResult:
    """Make new passphrase shards for the small backup in ``folder / "new" / "shards"``."""

    signing_key_files = (
        [write_codes(folder / "signing-key-shards.txt", signing_key_shards)]
        if signing_key_shards
        else []
    )
    return replacement_service.replace_recovery_docs(
        ReplacementRecoveryRequest(
            config_path=SETTINGS,
            payloads_file=write_codes(folder / "backup.txt", small_backup().signed),
            passphrase=PASSPHRASE,
            recovery_payload_files=[write_codes(folder / "old-shards.txt", shards)],
            signing_key_recovery_payload_files=signing_key_files,
            create_signing_key_recovery=False,
            output_dir=folder / "new" / "shards",
            **options,
        )
    )


def _opened_with(backup: SmallBackup, frames: Sequence[Frame]) -> str:
    return passphrase_from_shard_frames(
        list(frames),
        expected_doc_id=backup.original.signature.doc_id,
        expected_doc_hash=backup.original.doc_hash,
        expected_sign_pub=backup.original.signer,
        allow_unsigned=False,
    )


@pytest.mark.usefixtures("remember_decryption")
def test_too_few_shards_can_not_be_replaced(tmp_path: Path, new_shards: list[ShardPayload]) -> None:
    with pytest.raises(ValueError, match=r"need at least 2 validated shard\(s\), got 1"):
        _replace_shards(
            tmp_path, shards=small_backup().sheets(needed=2)[:1], passphrase_replacement_count=1
        )

    assert not new_shards
    assert not (tmp_path / "new").exists()


@pytest.mark.usefixtures("remember_decryption")
def test_a_replacement_for_legacy_shards_fits_them_and_has_a_note(
    tmp_path: Path, new_shards: list[ShardPayload]
) -> None:
    backup = small_backup()
    old = backup.sheets(legacy=True)[:2]

    result = _replace_shards(tmp_path, shards=old, passphrase_replacement_count=1)

    assert len(result.notes) == 1
    assert "Legacy v1 passphrase shards detected" in result.notes[0]
    assert [(shard.version, shard.share_index) for shard in new_shards] == [
        (LEGACY_SHARD_VERSION, 3)
    ]
    assert _opened_with(backup, [old[0], shard_frame(new_shards[0])]) == PASSPHRASE


@pytest.mark.usefixtures("remember_decryption")
def test_replacement_keeps_checked_options_during_progress(
    tmp_path: Path, new_shards: list[ShardPayload]
) -> None:
    request = ReplacementRecoveryRequest(
        config_path=SETTINGS,
        recovery_text=small_backup().original.text,
        passphrase=PASSPHRASE,
        output_dir=tmp_path / "checked",
        recovery_document_count=2,
    )

    def edit_during_progress(event: Event) -> None:
        if event is Phase.PLAN:
            request.output_dir = tmp_path / "changed"
            request.recovery_document_count = 3

    with event_session(edit_during_progress):
        replacement_service.replace_recovery_docs(request)

    assert request.output_dir == tmp_path / "changed"
    assert not (tmp_path / "changed").exists()
    assert (tmp_path / "checked").is_dir()
    assert len(new_shards) == 2


@pytest.mark.usefixtures("remember_decryption")
def test_a_new_set_does_not_look_at_the_old_shards(
    tmp_path: Path, new_shards: list[ShardPayload]
) -> None:
    stranger = small_backup(seed=b"o" * 32)

    result = _replace_shards(
        tmp_path,
        shards=stranger.sheets()[:1],
        signing_key_shards=stranger.signing_sheets()[:1],
        recovery_threshold=2,
        recovery_document_count=2,
    )

    assert result.notes == ()
    assert [shard.share_index for shard in new_shards] == [1, 2]
    assert _opened_with(small_backup(), [shard_frame(shard) for shard in new_shards]) == PASSPHRASE


if __name__ == "__main__":
    unittest.main()
