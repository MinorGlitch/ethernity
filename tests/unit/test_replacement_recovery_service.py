from __future__ import annotations

import tempfile
import unittest
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest import mock

from ethernity.workflows.replacement_recovery import service as replacement_service
from ethernity.workflows.shared import issue_codes
from ethernity.workflows.shared.events import CommandError as ApiCommandError
from ethernity.workflows.shared.operation_types import ReplacementRecoveryOperationResult
from ethernity.workflows.shared.requests import ReplacementRecoveryRequest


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


if __name__ == "__main__":
    unittest.main()
