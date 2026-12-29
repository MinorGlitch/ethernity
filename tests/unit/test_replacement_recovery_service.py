from __future__ import annotations

import tempfile
import unittest
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest import mock

import pytest

from ethernity.crypto.sharding import LEGACY_SHARD_VERSION, ShardPayload
from ethernity.encoding.framing import Frame
from ethernity.workflows.recovery.keys import passphrase_from_shard_frames
from ethernity.workflows.replacement_recovery import service as replacement_service
from ethernity.workflows.shared import issue_codes, shard_rendering
from ethernity.workflows.shared.events import CommandError as ApiCommandError
from ethernity.workflows.shared.operation_types import ReplacementRecoveryOperationResult
from ethernity.workflows.shared.requests import ReplacementRecoveryRequest
from tests.support.backups import (
    PASSPHRASE,
    SETTINGS,
    SmallBackup,
    shard_frame,
    small_backup,
    write_codes,
)


@contextmanager
def _mocked_steps(
    *resolutions: replacement_service._ReplacementShardResolution,
) -> Iterator[dict[str, mock.MagicMock]]:
    """Stand in for the chain, the keys, the old shards and the PDFs of a replacement."""

    chain = SimpleNamespace(
        manifest=SimpleNamespace(signing_seed=b"s" * 32),
        selected_extension_index=None,
        selected_extension_doc_hash=None,
    )
    with (
        tempfile.TemporaryDirectory() as folder,
        mock.patch.multiple(
            replacement_service,
            _recover_replacement_chain=mock.DEFAULT,
            derive_public_key=mock.DEFAULT,
            _replacement_payloads_from_frames=mock.DEFAULT,
            create_replacement_shards=mock.DEFAULT,
            split_passphrase=mock.DEFAULT,
            _ensure_replacement_output_dir=mock.DEFAULT,
            RenderService=mock.DEFAULT,
        ) as steps,
    ):
        steps["_recover_replacement_chain"].return_value = chain
        steps["derive_public_key"].return_value = b"p" * 32
        steps["_replacement_payloads_from_frames"].side_effect = resolutions
        steps["create_replacement_shards"].return_value = []
        steps["split_passphrase"].return_value = []
        steps["_ensure_replacement_output_dir"].return_value = str(Path(folder) / "replacement")
        yield steps


def _replace_from_plan(
    args: ReplacementRecoveryRequest, *, signing_key_frames: Sequence[mock.Mock] = ()
) -> ReplacementRecoveryOperationResult:
    return replacement_service._replacement_from_plan(
        plan=cast(
            Any,
            SimpleNamespace(
                doc_id=b"d" * 16,
                doc_hash=b"h" * 32,
                passphrase="replacement-passphrase",
                auth_payload=SimpleNamespace(sign_pub=b"p" * 32),
            ),
        ),
        config=cast(
            Any,
            SimpleNamespace(
                cli_defaults=SimpleNamespace(backup=SimpleNamespace(qr_payload_codec="raw"))
            ),
        ),
        args=args,
        passphrase_shard_frames=[mock.Mock(name="passphrase-frame")],
        signing_key_frames=list(signing_key_frames),
        debug=False,
    )


class TestReplacementRecoveryService(unittest.TestCase):
    def test_validate_replacement_args_requires_output_selection(self) -> None:
        args = ReplacementRecoveryRequest(
            payloads_file="qr.txt",
            passphrase="passphrase",
            create_passphrase_shards=False,
            create_signing_key_shards=False,
        )

        with self.assertRaisesRegex(ValueError, "at least one shard document type"):
            replacement_service._validate_replacement_args(args)

    def test_output_preflight_rejects_dangling_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            output_dir = Path(tmpdir) / "replacement"
            try:
                output_dir.symlink_to(Path(tmpdir) / "missing", target_is_directory=True)
            except OSError as exc:
                self.skipTest(f"symlinks unavailable: {exc}")

            with self.assertRaisesRegex(ValueError, "output directory already exists"):
                replacement_service.require_replacement_recovery_output_available(output_dir)

    def test_validate_replacement_args_replacement_requires_matching_inputs(self) -> None:
        args = ReplacementRecoveryRequest(
            payloads_file="qr.txt",
            passphrase="passphrase",
            passphrase_replacement_count=1,
            create_signing_key_shards=False,
        )

        with self.assertRaisesRegex(ValueError, "existing passphrase shard inputs"):
            replacement_service._validate_replacement_args(args)

    def test_validate_replacement_args_accepts_scan_only_passphrase_replacement_inputs(
        self,
    ) -> None:
        args = ReplacementRecoveryRequest(
            payloads_file="qr.txt",
            passphrase="passphrase",
            shard_scan_paths=["old-passphrase-shard.pdf"],
            passphrase_replacement_count=1,
            create_signing_key_shards=False,
        )

        replacement_service._validate_replacement_args(args)

    @mock.patch(
        "ethernity.workflows.replacement_recovery.service.RecoveryTrust.validated_shards",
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

    def test_replacement_from_plan_rejects_under_quorum_replacement_request(self) -> None:
        resolution = replacement_service._ReplacementShardResolution(provided_count=1, threshold=2)
        with (
            _mocked_steps(resolution) as steps,
            self.assertRaisesRegex(ValueError, r"need at least 2 validated shard\(s\), got 1"),
        ):
            _replace_from_plan(
                ReplacementRecoveryRequest(
                    shard_payload_files=("original-shards.txt",),
                    passphrase_replacement_count=1,
                    create_signing_key_shards=False,
                )
            )

        steps["_ensure_replacement_output_dir"].assert_not_called()

    def test_replacement_from_plan_adds_legacy_replacement_note(self) -> None:
        resolution = replacement_service._ReplacementShardResolution(
            payloads=(cast(Any, SimpleNamespace(version=1)),),
            shard_version=1,
        )
        with _mocked_steps(resolution):
            result = _replace_from_plan(
                ReplacementRecoveryRequest(
                    shard_payload_files=("original-shards.txt",),
                    passphrase_replacement_count=1,
                    create_signing_key_shards=False,
                )
            )

        self.assertEqual(len(result.notes), 1)
        self.assertIn("Legacy v1 passphrase shards detected", result.notes[0])

    def test_legacy_replacement_notes_only_apply_to_replacement_requests(self) -> None:
        notes = replacement_service._legacy_replacement_notes(
            passphrase_resolution=replacement_service._ReplacementShardResolution(shard_version=1),
            signing_resolution=replacement_service._ReplacementShardResolution(shard_version=1),
            args=ReplacementRecoveryRequest(),
        )

        self.assertEqual(notes, ())

    def test_replacement_from_plan_skips_unused_shard_validation_for_fresh_replacement(
        self,
    ) -> None:
        with _mocked_steps() as steps:
            result = _replace_from_plan(
                ReplacementRecoveryRequest(
                    shard_threshold=2,
                    shard_count=2,
                    create_signing_key_shards=False,
                ),
                signing_key_frames=[mock.Mock(name="unused-signing-frame")],
            )

        self.assertEqual(result.notes, ())
        steps["_replacement_payloads_from_frames"].assert_not_called()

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
) -> ReplacementRecoveryOperationResult:
    """Make new passphrase shards for the small backup in ``folder / "new" / "shards"``."""

    signing_key_files = (
        [write_codes(folder / "signing-key-shards.txt", signing_key_shards)]
        if signing_key_shards
        else []
    )
    return replacement_service.execute_replacement_recovery_operation(
        ReplacementRecoveryRequest(
            config_path=SETTINGS,
            payloads_file=write_codes(folder / "backup.txt", small_backup().signed),
            passphrase=PASSPHRASE,
            shard_payload_files=[write_codes(folder / "old-shards.txt", shards)],
            signing_key_shard_payload_files=signing_key_files,
            create_signing_key_shards=False,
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
def test_a_new_set_does_not_look_at_the_old_shards(
    tmp_path: Path, new_shards: list[ShardPayload]
) -> None:
    stranger = small_backup(seed=b"o" * 32)

    result = _replace_shards(
        tmp_path,
        shards=stranger.sheets()[:1],
        signing_key_shards=stranger.signing_sheets()[:1],
        shard_threshold=2,
        shard_count=2,
    )

    assert result.notes == ()
    assert [shard.share_index for shard in new_shards] == [1, 2]
    assert _opened_with(small_backup(), [shard_frame(shard) for shard in new_shards]) == PASSPHRASE


if __name__ == "__main__":
    unittest.main()
