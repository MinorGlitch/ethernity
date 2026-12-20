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

import tempfile
import unittest
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from ethernity.crypto.document_identity import doc_id_and_hash_from_ciphertext, doc_id_from_doc_hash
from ethernity.crypto.sharding import (
    KEY_TYPE_PASSPHRASE,
    encode_shard_payload,
    split_passphrase,
    split_signing_seed,
)
from ethernity.crypto.signing import derive_public_key
from ethernity.encoding.framing import VERSION, Frame, FrameType
from ethernity.formats.manifest import BackupManifest, ManifestFile
from ethernity.workflows.rebuild.service import (
    _infer_recovery_sheet_settings,
    execute_rebuild_operation,
)
from ethernity.workflows.recovery import keys
from ethernity.workflows.recovery.session import RecoverySession
from ethernity.workflows.recovery.source_state import LoadedRecoverySource
from ethernity.workflows.shared import issue_codes
from ethernity.workflows.shared.events import CommandError as ApiCommandError
from ethernity.workflows.shared.operation_types import BackupResult
from ethernity.workflows.shared.requests import (
    RebuildRequest,
    RecoveryRequest,
)


def _passphrase_shard_frames(
    passphrase: str,
    *,
    threshold: int,
    share_count: int,
    doc_id: bytes,
    doc_hash: bytes,
    sign_priv: bytes,
) -> tuple[Frame, ...]:
    sign_pub = derive_public_key(sign_priv)
    shards = split_passphrase(
        passphrase,
        threshold=threshold,
        shares=share_count,
        doc_hash=doc_hash,
        sign_priv=sign_priv,
        sign_pub=sign_pub,
    )
    return tuple(
        Frame(
            version=VERSION,
            frame_type=FrameType.KEY_DOCUMENT,
            doc_id=doc_id,
            index=0,
            total=1,
            data=encode_shard_payload(shard),
        )
        for shard in shards
    )


def _signing_seed_shard_frames(
    seed: bytes,
    *,
    threshold: int,
    share_count: int,
    doc_id: bytes,
    doc_hash: bytes,
    sign_priv: bytes,
) -> tuple[Frame, ...]:
    sign_pub = derive_public_key(sign_priv)
    shards = split_signing_seed(
        seed,
        threshold=threshold,
        shares=share_count,
        doc_hash=doc_hash,
        sign_priv=sign_priv,
        sign_pub=sign_pub,
    )
    return tuple(
        Frame(
            version=VERSION,
            frame_type=FrameType.KEY_DOCUMENT,
            doc_id=doc_id,
            index=0,
            total=1,
            data=encode_shard_payload(shard),
        )
        for shard in shards
    )


def _recovery_plan(**kwargs) -> SimpleNamespace:
    return SimpleNamespace(
        **kwargs,
        unlock=SimpleNamespace(validated_shards=()),
        allow_unsigned=False,
        loaded_source=LoadedRecoverySource((), (), (), None, None),
    )


def _loaded_source(paths, shard_frames) -> LoadedRecoverySource:
    ciphertext = b"source"
    doc_id, _ = doc_id_and_hash_from_ciphertext(ciphertext)
    main = Frame(VERSION, FrameType.MAIN_DOCUMENT, doc_id, 0, 1, ciphertext)
    session = RecoverySession()
    request = RecoveryRequest(scan_paths=paths)
    with mock.patch(
        "ethernity.workflows.recovery.frame_inputs.frames_from_scan",
        return_value=[main, *shard_frames],
    ) as scanner:
        loaded = session.load_source(request)
        assert session.load_source(request) is loaded
    scanner.assert_called_once_with(paths)
    return loaded


def _backup_result() -> BackupResult:
    return BackupResult(
        doc_id=b"\xaa" * 8,
        doc_hash=b"\xaa" * 32,
        qr_path="/tmp/out/qr.pdf",
        recovery_path="/tmp/out/recovery.pdf",
        shard_paths=(),
        signing_key_shard_paths=(),
        passphrase_used="secret",
    )


_SERVICE = "ethernity.workflows.rebuild.service"
_SOURCE_FILE = ManifestFile(path="a.txt", size=4, sha256=b"\x11" * 32, mtime=1)


def _chain(
    *,
    signing_seed: bytes | None = None,
    input_origin: str = "file",
    input_roots: tuple[str, ...] = (),
    **selected_head: object,
) -> SimpleNamespace:
    return SimpleNamespace(
        manifest=BackupManifest(
            created_at=1,
            signing_seed=signing_seed,
            files=(_SOURCE_FILE,),
            input_origin=input_origin,
            input_roots=input_roots,
        ),
        extracted=((_SOURCE_FILE, b"data"),),
        **selected_head,
    )


def _sheet_settings(
    *,
    passphrase: tuple[int, int] | None = None,
    signing_key: tuple[int, int] | None = None,
) -> SimpleNamespace:
    """Inherited (threshold, count) per sheet kind; None means no sheets of that kind."""

    passphrase_threshold, passphrase_count = passphrase or (None, 0)
    signing_key_threshold, signing_key_count = signing_key or (None, 0)
    return SimpleNamespace(
        passphrase_shard_threshold=passphrase_threshold,
        passphrase_shard_count=passphrase_count,
        signing_key_shard_threshold=signing_key_threshold,
        signing_key_shard_count=signing_key_count,
    )


def _plan_without_sheets(auth_payload: SimpleNamespace | None = None) -> SimpleNamespace:
    return _recovery_plan(
        passphrase="secret",
        doc_id=b"\x22" * 16,
        doc_hash=b"\x44" * 32,
        auth_payload=auth_payload,
        shard_frames=(),
    )


@dataclass(frozen=True)
class _RebuildStubs:
    plan_recovery_request: mock.MagicMock
    recover_chain: mock.MagicMock
    plan_backup_request: mock.MagicMock
    run_backup: mock.MagicMock
    validated_root_dir: mock.MagicMock | None
    infer_recovery_sheet_settings: mock.MagicMock | None


@contextmanager
def _stubbed_rebuild(
    recovery_plan: SimpleNamespace,
    chain: SimpleNamespace | Exception,
    *,
    root_dir: Path | None = None,
    sheet_settings: SimpleNamespace | None = None,
    sealed: bool = True,
) -> Iterator[_RebuildStubs]:
    """Stand in for source recovery and backup generation around the rebuild service.

    `chain` is the recovered chain, or the error that recovering it raises. The source folder
    check and sheet-policy inference stay real unless `root_dir` or `sheet_settings` is given.
    """

    with ExitStack() as stack:

        def stub(name: str, **behavior: object) -> mock.MagicMock:
            return stack.enter_context(mock.patch(f"{_SERVICE}.{name}", **behavior))

        chain_behavior = (
            {"side_effect": chain} if isinstance(chain, Exception) else {"return_value": chain}
        )
        recover_chain = stack.enter_context(
            mock.patch.object(RecoverySession, "recover_chain", **chain_behavior)
        )
        stub("load_app_config", return_value=SimpleNamespace())
        stub("apply_render_style", side_effect=lambda config, _design: config)
        stub("apply_qr_chunk_size_override", side_effect=lambda config, _size: config)
        backup_plan = SimpleNamespace(
            sealed=sealed,
            sharding=None,
            signing_seed_mode="embedded",
            signing_seed_sharding=None,
        )
        yield _RebuildStubs(
            plan_recovery_request=stub("plan_recovery_request", return_value=recovery_plan),
            recover_chain=recover_chain,
            plan_backup_request=stub("plan_backup_request", return_value=backup_plan),
            run_backup=stub("run_backup", return_value=_backup_result()),
            validated_root_dir=(
                None
                if root_dir is None
                else stub("_validated_rebuild_root_dir", return_value=root_dir)
            ),
            infer_recovery_sheet_settings=(
                None
                if sheet_settings is None
                else stub("_infer_recovery_sheet_settings", return_value=sheet_settings)
            ),
        )


class TestRebuildService(unittest.TestCase):
    def test_run_rebuild_rejects_missing_root_dir_with_rebuild_specific_message(self) -> None:
        with self.assertRaisesRegex(
            ValueError,
            "backup source folder not found: /tmp/missing-root",
        ):
            execute_rebuild_operation(
                RebuildRequest(
                    backup_folder="/tmp/missing-root",
                    output_dir="/tmp/out",
                    passphrase="secret",
                    allow_stale_head=True,
                )
            )

    def test_run_rebuild_rejects_root_dir_with_scan_source(self) -> None:
        with self.assertRaisesRegex(
            ValueError,
            "use either a backup folder or scanned documents for rebuild, not both",
        ):
            execute_rebuild_operation(
                RebuildRequest(
                    backup_folder="/tmp/root",
                    scan_paths=["root.pdf"],
                    output_dir="/tmp/out",
                    passphrase="secret",
                    allow_stale_head=True,
                )
            )

    def test_run_rebuild_reports_scan_failure_for_empty_root_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root_dir = Path(tmpdir)
            with self.assertRaisesRegex(
                ValueError,
                "scan failed: no scan files found in directory",
            ):
                execute_rebuild_operation(
                    RebuildRequest(
                        backup_folder=str(root_dir),
                        output_dir="/tmp/out",
                        passphrase="secret",
                        allow_stale_head=True,
                    )
                )

    def test_run_rebuild_rejects_unacknowledged_scan_source(self) -> None:
        with self.assertRaisesRegex(
            ValueError,
            "acknowledge that newer documents may be missing",
        ):
            execute_rebuild_operation(
                RebuildRequest(
                    scan_paths=["root.pdf"],
                    output_dir="/tmp/out",
                    passphrase="secret",
                )
            )

    def test_run_rebuild_requires_freshness_acknowledgement_for_folders(self) -> None:
        with self.assertRaisesRegex(ValueError, "supplied documents are the latest chain state"):
            execute_rebuild_operation(
                RebuildRequest(
                    backup_folder="source-documents", output_dir="rebuilt", passphrase="secret"
                )
            )

    def test_run_rebuild_accepts_scan_source_without_root_dir(self) -> None:
        chain = _chain(selected_extension_index=1, selected_extension_doc_hash="55" * 32)
        recover_plan = _recovery_plan(
            passphrase="secret passphrase",
            doc_id=b"\x22" * 8,
            doc_hash=b"\x44" * 32,
            auth_payload=None,
            shard_frames=(),
        )

        with _stubbed_rebuild(
            recover_plan, chain, root_dir=Path("/unused"), sheet_settings=_sheet_settings()
        ) as stubs:
            result = execute_rebuild_operation(
                RebuildRequest(
                    scan_paths=["root.pdf", "extension-01.pdf"],
                    output_dir="/tmp/out",
                    passphrase="secret",
                    allow_stale_head=True,
                )
            )

        self.assertEqual(result.doc_id, b"\xaa" * 8)
        stubs.validated_root_dir.assert_not_called()
        recover_args = stubs.plan_recovery_request.call_args.args[0]
        self.assertEqual(recover_args.scan_paths, ["root.pdf", "extension-01.pdf"])
        self.assertEqual(
            stubs.infer_recovery_sheet_settings.call_args.kwargs["source_key_frames"], ()
        )
        self.assertIsNone(stubs.run_backup.call_args.kwargs.get("promote_lock_path"))
        self.assertIsNone(stubs.run_backup.call_args.kwargs.get("prepare_promotion"))

    def test_run_rebuild_rejects_output_dir_equal_to_root_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root_dir = Path(tmpdir)
            with self.assertRaisesRegex(
                ValueError,
                "rebuild output directory must not be the source folder or inside it",
            ):
                execute_rebuild_operation(
                    RebuildRequest(
                        backup_folder=str(root_dir),
                        output_dir=str(root_dir),
                        passphrase="secret",
                        allow_stale_head=True,
                    )
                )

    def test_run_rebuild_rejects_output_dir_inside_root_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root_dir = Path(tmpdir)
            with self.assertRaisesRegex(
                ValueError,
                "rebuild output directory must not be the source folder or inside it",
            ):
                execute_rebuild_operation(
                    RebuildRequest(
                        backup_folder=str(root_dir),
                        output_dir=str(root_dir / "rebuilt"),
                        passphrase="secret",
                        allow_stale_head=True,
                    )
                )

    def test_run_rebuild_rejects_layout_debug_dir_inside_root_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root_dir = Path(tmpdir)
            with self.assertRaisesRegex(
                ValueError,
                "rebuild layout debug directory must not be the source folder or inside it",
            ):
                execute_rebuild_operation(
                    RebuildRequest(
                        backup_folder=str(root_dir),
                        output_dir=str(root_dir.parent / "rebuilt"),
                        layout_debug_dir=str(root_dir / "layout-debug"),
                        passphrase="secret",
                        allow_stale_head=True,
                    )
                )

    def test_infer_recovery_sheet_settings_uses_external_passphrase_shard_frames(self) -> None:
        doc_id = b"\x22" * 8
        doc_hash = b"\x44" * 32
        sign_priv = b"\x33" * 32
        sign_pub = derive_public_key(sign_priv)
        shard_frames = _passphrase_shard_frames(
            "secret passphrase",
            threshold=2,
            share_count=3,
            doc_id=doc_id,
            doc_hash=doc_hash,
            sign_priv=sign_priv,
        )[:2]
        policy = _infer_recovery_sheet_settings(
            root_doc_id=doc_id,
            root_doc_hash=doc_hash,
            sign_pub=sign_pub,
            passphrase_shard_frames=shard_frames,
        )

        self.assertEqual(policy.passphrase_shard_threshold, 2)
        self.assertEqual(policy.passphrase_shard_count, 3)
        self.assertIsNone(policy.signing_key_shard_threshold)
        self.assertEqual(policy.signing_key_shard_count, 0)

    def test_infer_recovery_sheet_settings_scans_renamed_shard_content(self) -> None:
        doc_id = b"\x22" * 8
        doc_hash = b"\x44" * 32
        sign_priv = b"\x33" * 32
        sign_pub = derive_public_key(sign_priv)
        shard_frames = _passphrase_shard_frames(
            "secret passphrase",
            threshold=2,
            share_count=3,
            doc_id=doc_id,
            doc_hash=doc_hash,
            sign_priv=sign_priv,
        )[:2]
        with tempfile.TemporaryDirectory() as tmpdir:
            root_dir = Path(tmpdir)
            renamed = root_dir / "renamed-root-policy.pdf"
            renamed.write_bytes(b"not really a pdf; scanner is mocked")
            loaded = _loaded_source([str(renamed)], shard_frames)
            policy = _infer_recovery_sheet_settings(
                source_key_frames=loaded.sheet_frames,
                root_doc_id=doc_id,
                root_doc_hash=doc_hash,
                sign_pub=sign_pub,
            )

        self.assertEqual(policy.passphrase_shard_threshold, 2)
        self.assertEqual(policy.passphrase_shard_count, 3)

    def test_infer_recovery_sheet_settings_classifies_signing_key_shards_by_payload(self) -> None:
        doc_id = b"\x22" * 8
        doc_hash = b"\x44" * 32
        sign_priv = b"\x33" * 32
        sign_pub = derive_public_key(sign_priv)
        shard_frames = _signing_seed_shard_frames(
            b"\x55" * 32,
            threshold=2,
            share_count=4,
            doc_id=doc_id,
            doc_hash=doc_hash,
            sign_priv=sign_priv,
        )[:2]
        with tempfile.TemporaryDirectory() as tmpdir:
            root_dir = Path(tmpdir)
            renamed = root_dir / "not-a-signing-key-name.pdf"
            renamed.write_bytes(b"scanner is mocked")
            loaded = _loaded_source([str(renamed)], shard_frames)
            policy = _infer_recovery_sheet_settings(
                source_key_frames=loaded.sheet_frames,
                root_doc_id=doc_id,
                root_doc_hash=doc_hash,
                sign_pub=sign_pub,
            )

        self.assertIsNone(policy.passphrase_shard_threshold)
        self.assertEqual(policy.passphrase_shard_count, 0)
        self.assertEqual(policy.signing_key_shard_threshold, 2)
        self.assertEqual(policy.signing_key_shard_count, 4)

    def test_infer_recovery_sheet_settings_selects_shards_by_binding_regardless_of_location(
        self,
    ) -> None:
        doc_hash = b"\x44" * 32
        doc_id = doc_id_from_doc_hash(doc_hash)
        sign_priv = b"\x33" * 32
        root_shards = _passphrase_shard_frames(
            "secret",
            threshold=2,
            share_count=3,
            doc_id=doc_id,
            doc_hash=doc_hash,
            sign_priv=sign_priv,
        )[:2]
        unrelated_shards = _passphrase_shard_frames(
            "other",
            threshold=2,
            share_count=5,
            doc_id=b"\x99" * 8,
            doc_hash=b"\x99" * 32,
            sign_priv=sign_priv,
        )[:2]
        loaded = _loaded_source(["arbitrary-documents"], [*unrelated_shards, *root_shards])
        policy = _infer_recovery_sheet_settings(
            source_key_frames=loaded.sheet_frames,
            root_doc_id=doc_id,
            root_doc_hash=doc_hash,
            sign_pub=derive_public_key(sign_priv),
        )
        self.assertEqual(policy.passphrase_shard_threshold, 2)
        self.assertEqual(policy.passphrase_shard_count, 3)

    def test_infer_recovery_sheet_settings_rejects_shards_without_a_trusted_signing_key(
        self,
    ) -> None:
        doc_id = b"\x22" * 8
        doc_hash = b"\x44" * 32
        shard_frames = _passphrase_shard_frames(
            "secret passphrase",
            threshold=2,
            share_count=3,
            doc_id=doc_id,
            doc_hash=doc_hash,
            sign_priv=b"\x33" * 32,
        )[:2]

        with self.assertRaises(ApiCommandError) as ctx:
            _infer_recovery_sheet_settings(
                root_doc_id=doc_id,
                root_doc_hash=doc_hash,
                sign_pub=None,
                passphrase_shard_frames=shard_frames,
            )

        self.assertEqual(ctx.exception.code, issue_codes.REBUILD_INVALID_POLICY)
        self.assertEqual(ctx.exception.details, {"stage": "root_shard_policy"})

    def test_infer_source_shard_policy_rejects_shards_without_a_trusted_signing_key(self) -> None:
        shard_frames = _passphrase_shard_frames(
            "secret passphrase",
            threshold=2,
            share_count=3,
            doc_id=doc_id_from_doc_hash(b"\x44" * 32),
            doc_hash=b"\x44" * 32,
            sign_priv=b"\x33" * 32,
        )[:2]

        with self.assertRaises(ApiCommandError) as ctx:
            _infer_recovery_sheet_settings(
                source_key_frames=shard_frames,
                sign_pub=None,
                root_doc_id=b"\x11" * 8,
                root_doc_hash=b"\x55" * 32,
                selected_extension_doc_hash=(b"\x44" * 32).hex(),
            )

        self.assertEqual(ctx.exception.code, issue_codes.REBUILD_INVALID_POLICY)
        self.assertEqual(ctx.exception.details, {"stage": "source_shard_policy"})

    def test_run_rebuild_preserves_external_unlock_shard_policy(self) -> None:
        doc_id = b"\x22" * 8
        doc_hash = b"\x44" * 32
        sign_priv = b"\x33" * 32
        sign_pub = derive_public_key(sign_priv)
        shard_frames = _passphrase_shard_frames(
            "secret passphrase",
            threshold=2,
            share_count=3,
            doc_id=doc_id,
            doc_hash=doc_hash,
            sign_priv=sign_priv,
        )[:2]
        chain = _chain()
        recover_plan = _recovery_plan(
            passphrase="secret passphrase",
            doc_id=doc_id,
            doc_hash=doc_hash,
            auth_payload=SimpleNamespace(sign_pub=sign_pub),
            shard_frames=shard_frames,
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            root_dir = Path(tmpdir) / "root"
            root_dir.mkdir()
            output_dir = Path(tmpdir) / "rebuilt"
            with _stubbed_rebuild(recover_plan, chain) as stubs:
                result = execute_rebuild_operation(
                    RebuildRequest(
                        backup_folder=str(root_dir),
                        output_dir=str(output_dir),
                        shard_scan_paths=["/separate/shard-a.pdf", "/separate/shard-b.pdf"],
                        allow_stale_head=True,
                    )
                )

        self.assertEqual(result.doc_id, b"\xaa" * 8)
        backup_args = stubs.plan_backup_request.call_args.args[0]
        self.assertEqual(backup_args.shard_threshold, 2)
        self.assertEqual(backup_args.shard_count, 3)
        self.assertTrue(backup_args.sealed)

    def test_run_rebuild_preserves_extension_local_unlock_shard_policy(self) -> None:
        root_doc_id = b"\x22" * 8
        root_doc_hash = b"\x44" * 32
        extension_doc_hash = b"\x55" * 16 + b"\x66" * 16
        extension_doc_id = doc_id_from_doc_hash(extension_doc_hash)
        sign_priv = b"\x33" * 32
        sign_pub = derive_public_key(sign_priv)
        shard_frames = _passphrase_shard_frames(
            "secret passphrase",
            threshold=2,
            share_count=3,
            doc_id=extension_doc_id,
            doc_hash=extension_doc_hash,
            sign_priv=sign_priv,
        )[:2]
        chain = _chain(
            selected_extension_index=1,
            selected_extension_doc_hash=extension_doc_hash.hex(),
        )
        recover_plan = _recovery_plan(
            passphrase="secret passphrase",
            doc_id=root_doc_id,
            doc_hash=root_doc_hash,
            auth_payload=SimpleNamespace(sign_pub=sign_pub),
            shard_frames=shard_frames,
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            root_dir = Path(tmpdir) / "root"
            root_dir.mkdir()
            output_dir = Path(tmpdir) / "rebuilt"
            with _stubbed_rebuild(recover_plan, chain) as stubs:
                result = execute_rebuild_operation(
                    RebuildRequest(
                        backup_folder=str(root_dir),
                        output_dir=str(output_dir),
                        shard_scan_paths=["/separate/extension-shard-a.pdf"],
                        allow_stale_head=True,
                    )
                )

        self.assertEqual(result.doc_id, b"\xaa" * 8)
        backup_args = stubs.plan_backup_request.call_args.args[0]
        self.assertEqual(backup_args.shard_threshold, 2)
        self.assertEqual(backup_args.shard_count, 3)
        self.assertTrue(backup_args.sealed)

    def test_run_rebuild_rejects_selected_extension_unlock_shard_with_wrong_frame_doc_id(
        self,
    ) -> None:
        root_doc_id = b"\x22" * 8
        root_doc_hash = b"\x44" * 32
        extension_doc_hash = b"\x55" * 16 + b"\x66" * 16
        sign_priv = b"\x33" * 32
        sign_pub = derive_public_key(sign_priv)
        shard_frames = _passphrase_shard_frames(
            "secret passphrase",
            threshold=2,
            share_count=3,
            doc_id=b"\x99" * 8,
            doc_hash=extension_doc_hash,
            sign_priv=sign_priv,
        )[:2]
        chain = _chain(
            selected_extension_index=1,
            selected_extension_doc_hash=extension_doc_hash.hex(),
        )
        recover_plan = _recovery_plan(
            passphrase="secret passphrase",
            doc_id=root_doc_id,
            doc_hash=root_doc_hash,
            auth_payload=SimpleNamespace(sign_pub=sign_pub),
            shard_frames=shard_frames,
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            root_dir = Path(tmpdir) / "root"
            root_dir.mkdir()
            output_dir = Path(tmpdir) / "rebuilt"
            with _stubbed_rebuild(recover_plan, chain):
                with self.assertRaises(ApiCommandError) as ctx:
                    execute_rebuild_operation(
                        RebuildRequest(
                            backup_folder=str(root_dir),
                            output_dir=str(output_dir),
                            shard_scan_paths=["/separate/extension-shard-a.pdf"],
                            allow_stale_head=True,
                        )
                    )

        self.assertEqual(ctx.exception.code, issue_codes.REBUILD_INVALID_POLICY)
        self.assertEqual(ctx.exception.details, {"stage": "source_shard_policy"})

    def test_run_rebuild_filters_mixed_unlock_shards_to_selected_head_policy(self) -> None:
        root_doc_id = b"\x22" * 8
        root_doc_hash = b"\x44" * 32
        extension_doc_hash = b"\x55" * 16 + b"\x66" * 16
        extension_doc_id = doc_id_from_doc_hash(extension_doc_hash)
        sign_priv = b"\x33" * 32
        sign_pub = derive_public_key(sign_priv)
        root_shard_frames = _passphrase_shard_frames(
            "secret passphrase",
            threshold=2,
            share_count=5,
            doc_id=root_doc_id,
            doc_hash=root_doc_hash,
            sign_priv=sign_priv,
        )[:2]
        extension_shard_frames = _passphrase_shard_frames(
            "secret passphrase",
            threshold=2,
            share_count=3,
            doc_id=extension_doc_id,
            doc_hash=extension_doc_hash,
            sign_priv=sign_priv,
        )[:2]
        chain = _chain(
            selected_extension_index=1,
            selected_extension_doc_hash=extension_doc_hash.hex(),
        )
        recover_plan = _recovery_plan(
            passphrase="secret passphrase",
            doc_id=root_doc_id,
            doc_hash=root_doc_hash,
            auth_payload=SimpleNamespace(sign_pub=sign_pub),
            shard_frames=(*root_shard_frames, *extension_shard_frames),
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            root_dir = Path(tmpdir) / "root"
            root_dir.mkdir()
            output_dir = Path(tmpdir) / "rebuilt"
            with _stubbed_rebuild(recover_plan, chain) as stubs:
                result = execute_rebuild_operation(
                    RebuildRequest(
                        backup_folder=str(root_dir),
                        output_dir=str(output_dir),
                        shard_scan_paths=["/mixed/root-a.pdf", "/mixed/ext-a.pdf"],
                        allow_stale_head=True,
                    )
                )

        self.assertEqual(result.doc_id, b"\xaa" * 8)
        backup_args = stubs.plan_backup_request.call_args.args[0]
        self.assertEqual(backup_args.shard_threshold, 2)
        self.assertEqual(backup_args.shard_count, 3)
        self.assertTrue(backup_args.sealed)

    def test_run_rebuild_refuses_to_create_a_backup_from_an_untrusted_head(self) -> None:
        untrusted_head = ApiCommandError(
            code=issue_codes.RECOVERY_HEAD_UNTRUSTED,
            message=(
                "latest supplied recovery head could not be trusted: "
                "missing required MAIN documents"
            ),
            details={
                "stage": "replay",
                "failure_stage": "discovery",
                "failure_message": "missing required MAIN documents",
                "failure_head_index": 2,
                "failure_head_doc_hash": None,
                "failure_head_dir_name": "02",
                "latest_head_index": 2,
                "latest_head_doc_hash": None,
                "latest_head_dir_name": "02",
                "requested_head_index": None,
                "requested_head_doc_hash": None,
                "validated_head_index": 0,
                "validated_head_doc_hash": "44" * 32,
                "validated_head_auth_status": None,
                "validated_head_root_signing_key_verified": None,
                "explicit_selection": False,
            },
        )

        with _stubbed_rebuild(
            _plan_without_sheets(), untrusted_head, root_dir=Path("/tmp/root")
        ) as stubs:
            with self.assertRaises(ApiCommandError) as ctx:
                execute_rebuild_operation(
                    RebuildRequest(
                        backup_folder="/tmp/root",
                        output_dir="/tmp/out",
                        passphrase="secret",
                        allow_stale_head=True,
                    )
                )

        exc = ctx.exception
        self.assertEqual(exc.code, issue_codes.RECOVERY_HEAD_UNTRUSTED)
        self.assertEqual(
            str(exc),
            (
                "latest supplied rebuild head could not be trusted; no rebuilt backup was created: "
                "missing required MAIN documents"
            ),
        )
        self.assertEqual(exc.details["stage"], "replay")
        self.assertEqual(exc.details["failure_stage"], "discovery")
        self.assertEqual(exc.details["failure_head_index"], 2)
        self.assertEqual(exc.details["latest_head_index"], 2)
        self.assertEqual(exc.details["validated_head_index"], 0)
        self.assertFalse(exc.details["explicit_selection"])
        self.assertFalse(exc.details["backup_created"])
        self.assertIsNone(exc.details["failure_head_doc_hash"])
        self.assertIsNone(exc.details["latest_head_doc_hash"])
        stubs.run_backup.assert_not_called()

    def test_run_rebuild_preserves_non_trust_command_errors(self) -> None:
        key_mismatch = ApiCommandError(
            code=issue_codes.ROOT_SIGNING_KEY_MISMATCH,
            message="embedded signing seed does not match the verified root AUTH signing key",
            details={"stage": "replay"},
        )

        with _stubbed_rebuild(
            _plan_without_sheets(), key_mismatch, root_dir=Path("/tmp/root")
        ) as stubs:
            with self.assertRaises(ApiCommandError) as ctx:
                execute_rebuild_operation(
                    RebuildRequest(
                        backup_folder="/tmp/root",
                        output_dir="/tmp/out",
                        passphrase="secret",
                        allow_stale_head=True,
                    )
                )

        exc = ctx.exception
        self.assertEqual(exc.code, issue_codes.ROOT_SIGNING_KEY_MISMATCH)
        self.assertEqual(
            str(exc),
            "embedded signing seed does not match the verified root AUTH signing key",
        )
        self.assertEqual(exc.details, {"stage": "replay"})
        stubs.run_backup.assert_not_called()

    def test_run_rebuild_reuses_root_signing_seed_and_inherited_policy(self) -> None:
        chain = _chain(
            signing_seed=b"\x33" * 32,
            input_origin="directory",
            input_roots=("reconstructed-state",),
        )
        recover_plan = _plan_without_sheets(SimpleNamespace(sign_pub=b"\x55" * 32))

        with _stubbed_rebuild(
            recover_plan,
            chain,
            root_dir=Path("/tmp/root"),
            sheet_settings=_sheet_settings(passphrase=(2, 3), signing_key=(2, 3)),
            sealed=False,
        ) as stubs:
            result = execute_rebuild_operation(
                RebuildRequest(
                    backup_folder="/tmp/root",
                    output_dir="/tmp/out",
                    passphrase="secret",
                    shard_text_files=["shard-a.txt"],
                    shard_payload_files=["shard-a.payloads"],
                    shard_scan_paths=["shard-a.pdf"],
                    auth_text_file="auth.txt",
                    auth_payloads_file="auth.payloads",
                    expected_head_doc_hash="ab" * 32,
                )
            )

        self.assertEqual(result.doc_id, b"\xaa" * 8)
        self.assertEqual(result.expected_head_doc_hash, "ab" * 32)
        self.assertEqual(result.doc_hash, b"\xaa" * 32)
        recover_args = stubs.plan_recovery_request.call_args.args[0]
        self.assertIsInstance(recover_args, RecoveryRequest)
        self.assertEqual(tuple(recover_args.scan_paths), (str(Path("/tmp/root")),))
        self.assertEqual(recover_args.shard_text_files, ["shard-a.txt"])
        self.assertEqual(recover_args.shard_payload_files, ["shard-a.payloads"])
        self.assertEqual(recover_args.shard_scan_paths, ["shard-a.pdf"])
        self.assertEqual(recover_args.auth_text_file, "auth.txt")
        self.assertEqual(recover_args.auth_payloads_file, "auth.payloads")
        self.assertEqual(recover_args.expected_head_doc_hash, "ab" * 32)
        self.assertFalse(recover_args.allow_unsigned)
        backup_args = stubs.plan_backup_request.call_args.args[0]
        self.assertEqual(backup_args.output_dir, "/tmp/out")
        self.assertEqual(backup_args.shard_threshold, 2)
        self.assertEqual(backup_args.shard_count, 3)
        self.assertEqual(backup_args.signing_key_mode, "sharded")
        backup_options = stubs.run_backup.call_args.kwargs
        self.assertEqual(backup_options["signing_seed_override"], b"\x33" * 32)
        self.assertEqual(backup_options["input_origin"], "directory")
        self.assertEqual(backup_options["input_roots"], ["reconstructed-state"])
        self.assertEqual(backup_options["render_origin"].kind, "rebuilt_backup")
        self.assertNotIn("promote_lock_path", backup_options)
        self.assertNotIn("prepare_promotion", backup_options)
        self.assertNotIn("validate_promotion", backup_options)

    def test_run_rebuild_derives_public_key_from_manifest_seed_when_auth_missing(self) -> None:
        with _stubbed_rebuild(
            _plan_without_sheets(),
            _chain(signing_seed=b"\x33" * 32),
            root_dir=Path("/tmp/root"),
            sheet_settings=_sheet_settings(passphrase=(2, 3), signing_key=(2, 3)),
            sealed=False,
        ) as stubs:
            result = execute_rebuild_operation(
                RebuildRequest(
                    backup_folder="/tmp/root",
                    output_dir="/tmp/out",
                    passphrase="secret",
                    allow_stale_head=True,
                )
            )

        self.assertEqual(result.doc_id, b"\xaa" * 8)
        inference = stubs.infer_recovery_sheet_settings.call_args.kwargs
        self.assertEqual(inference["sign_pub"], derive_public_key(b"\x33" * 32))
        self.assertNotIn("allow_unsigned", inference)

    def test_run_rebuild_allows_sealed_rescue_flow_without_root_auth(self) -> None:
        with _stubbed_rebuild(
            _plan_without_sheets(),
            _chain(),
            root_dir=Path("/tmp/root"),
            sheet_settings=_sheet_settings(),
        ) as stubs:
            result = execute_rebuild_operation(
                RebuildRequest(
                    backup_folder="/tmp/root",
                    output_dir="/tmp/out",
                    passphrase="secret",
                    allow_stale_head=True,
                )
            )

        self.assertEqual(result.doc_id, b"\xaa" * 8)
        inference = stubs.infer_recovery_sheet_settings.call_args.kwargs
        self.assertIsNone(inference["sign_pub"])
        self.assertNotIn("allow_unsigned", inference)
        backup_args = stubs.plan_backup_request.call_args.args[0]
        self.assertIsNone(backup_args.shard_threshold)
        self.assertIsNone(backup_args.shard_count)
        self.assertIsNone(stubs.run_backup.call_args.kwargs["signing_seed_override"])

    def test_run_rebuild_rejects_invalid_inherited_signing_key_shard_policy(self) -> None:
        with _stubbed_rebuild(
            _plan_without_sheets(SimpleNamespace(sign_pub=b"\x55" * 32)),
            _chain(signing_seed=b"\x33" * 32),
            root_dir=Path("/tmp/root"),
            sheet_settings=_sheet_settings(signing_key=(2, 3)),
        ) as stubs:
            with self.assertRaisesRegex(ValueError, "signing-key shards require passphrase shards"):
                execute_rebuild_operation(
                    RebuildRequest(
                        backup_folder="/tmp/root",
                        output_dir="/tmp/out",
                        passphrase="secret",
                        allow_stale_head=True,
                    )
                )

        stubs.run_backup.assert_not_called()


def test_rebuild_policy_decodes_unique_sheets_once_and_reuses_verified_quorum() -> None:
    doc_id, doc_hash = b"\x22" * 8, b"\x44" * 32
    sign_pub = derive_public_key(b"\x33" * 32)
    frames = _passphrase_shard_frames(
        "secret passphrase",
        threshold=2,
        share_count=3,
        doc_id=doc_id,
        doc_hash=doc_hash,
        sign_priv=b"\x33" * 32,
    )
    with (
        mock.patch.object(keys, "decode_shard_payload", wraps=keys.decode_shard_payload) as decode,
        mock.patch.object(keys, "verify_shard", wraps=keys.verify_shard) as verify,
    ):
        policy = _infer_recovery_sheet_settings(
            source_key_frames=frames,
            passphrase_shard_frames=frames,
            root_doc_id=doc_id,
            root_doc_hash=doc_hash,
            sign_pub=sign_pub,
        )
        assert (policy.passphrase_shard_threshold, policy.passphrase_shard_count) == (2, 3)
        assert decode.call_count == 3
        assert verify.call_count == 3
        validated = keys.validate_decoded_shards(
            [keys.DecodedShard.decode(frame) for frame in frames],
            expected_doc_id=doc_id,
            expected_doc_hash=doc_hash,
            expected_sign_pub=sign_pub,
            key_type=KEY_TYPE_PASSPHRASE,
            secret_label="passphrase",
        )
        decode.reset_mock()
        verify.reset_mock()
        assert (
            _infer_recovery_sheet_settings(
                source_key_frames=frames,
                passphrase_shard_frames=frames,
                root_doc_id=doc_id,
                root_doc_hash=doc_hash,
                sign_pub=sign_pub,
                validated_shards=validated,
            )
            == policy
        )
        assert decode.call_count == 0
        assert verify.call_count == 0
