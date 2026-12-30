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

import pytest

from ethernity.core.models import DocumentPlan, ShardingConfig, SigningSeedMode
from ethernity.crypto.document_identity import doc_id_from_doc_hash
from ethernity.crypto.sharding import (
    KEY_TYPE_PASSPHRASE,
    split_passphrase,
    split_signing_seed,
)
from ethernity.crypto.signing import derive_public_key
from ethernity.encoding.framing import Frame
from ethernity.formats.manifest import BackupManifest, ManifestFile
from ethernity.jobs.rebuild.request import RebuildRequest
from ethernity.jobs.rebuild.service import (
    _infer_recovery_sheet_settings,
    rebuild,
)
from ethernity.jobs.shared import issue_codes
from ethernity.jobs.shared.backup_facts import BackupResult
from ethernity.jobs.shared.events import CommandError as ApiCommandError
from ethernity.jobs.shared.issues import TaskValidationError
from ethernity.jobs.shared.recovery import keys
from ethernity.jobs.shared.recovery.session import RecoverySession
from ethernity.jobs.shared.recovery.source_state import LoadedRecoverySource
from ethernity.jobs.shared.requests import RecoveryRequest
from tests.support.backups import frame, shard_frame

_ROOT_ID = b"\x22" * 8
_ROOT_HASH = b"\x44" * 32
_UPDATE_HASH = b"\x55" * 16 + b"\x66" * 16
_SIGNING_SEED = b"\x33" * 32
_SIGN_PUB = derive_public_key(_SIGNING_SEED)
_PASSPHRASE = "secret passphrase"


def _passphrase_shard_frames(
    passphrase: str = _PASSPHRASE,
    *,
    share_count: int = 3,
    doc_id: bytes = _ROOT_ID,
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


def _recovery_plan(**kwargs) -> SimpleNamespace:
    return SimpleNamespace(
        **kwargs,
        unlock=SimpleNamespace(validated_shards=()),
        allow_unsigned=False,
        loaded_source=LoadedRecoverySource((), (), (), None, None),
    )


def _loaded_source(paths, shard_frames) -> LoadedRecoverySource:
    main = frame(b"source")
    session = RecoverySession()
    request = RecoveryRequest(scan_paths=paths)
    with mock.patch(
        "ethernity.jobs.shared.recovery.frame_inputs.frames_from_scan",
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
        qr_path=Path("/tmp/out/qr.pdf"),
        recovery_path=Path("/tmp/out/recovery.pdf"),
        shard_paths=(),
        signing_key_shard_paths=(),
    )


_SERVICE = "ethernity.jobs.rebuild.service"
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


def _updated_chain() -> SimpleNamespace:
    """A chain that was recovered up to its first update."""

    return _chain(selected_extension_index=1, selected_extension_doc_hash=_UPDATE_HASH.hex())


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
    run_backup: mock.MagicMock
    validated_root_dir: mock.MagicMock | None
    infer_recovery_sheet_settings: mock.MagicMock | None


@contextmanager
def _stubbed_rebuild(
    recovery_plan: SimpleNamespace,
    chain: SimpleNamespace | Exception,
    *,
    root_dir: Path | None = None,
    sheet_settings: tuple[ShardingConfig | None, ShardingConfig | None] | None = None,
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
        stub("backup_config")
        yield _RebuildStubs(
            plan_recovery_request=stub("plan_recovery_request", return_value=recovery_plan),
            recover_chain=recover_chain,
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


def _rebuild_with_shards(
    shard_frames: tuple[Frame, ...], chain: SimpleNamespace, scanned: list[str]
) -> tuple[BackupResult, DocumentPlan]:
    """Rebuild a folder that these shards unlock. Gives the result and what was asked for it."""

    recover_plan = _recovery_plan(
        passphrase=_PASSPHRASE,
        doc_id=_ROOT_ID,
        doc_hash=_ROOT_HASH,
        auth_payload=SimpleNamespace(sign_pub=_SIGN_PUB),
        shard_frames=shard_frames,
    )
    with tempfile.TemporaryDirectory() as tmpdir, _stubbed_rebuild(recover_plan, chain) as stubs:
        root_dir = Path(tmpdir) / "root"
        root_dir.mkdir()
        result = rebuild(
            RebuildRequest(
                backup_folder=str(root_dir),
                output_dir=str(Path(tmpdir) / "rebuilt"),
                recovery_documents=[Path(path) for path in scanned],
                allow_stale_head=True,
            )
        )
    return result, stubs.run_backup.call_args.kwargs["plan"]


class TestRebuildService(unittest.TestCase):
    def test_run_rebuild_reports_scan_failure_for_empty_root_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root_dir = Path(tmpdir)
            with self.assertRaisesRegex(
                ValueError,
                "scan failed: no scan files found in directory",
            ):
                rebuild(
                    RebuildRequest(
                        backup_folder=str(root_dir),
                        output_dir="/tmp/out",
                        passphrase="secret",
                        allow_stale_head=True,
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
            recover_plan, chain, root_dir=Path("/unused"), sheet_settings=(None, None)
        ) as stubs:
            result = rebuild(
                RebuildRequest(
                    source_paths=[Path("root.pdf"), Path("extension-01.pdf")],
                    output_dir="/tmp/out",
                    passphrase="secret",
                    allow_stale_head=True,
                )
            )

        self.assertEqual(result.doc_id, b"\xaa" * 8)
        stubs.validated_root_dir.assert_not_called()
        recover_args = stubs.plan_recovery_request.call_args.args[0]
        self.assertEqual(recover_args.scan_paths, (Path("root.pdf"), Path("extension-01.pdf")))
        self.assertEqual(
            stubs.infer_recovery_sheet_settings.call_args.kwargs["source_key_frames"], ()
        )
        self.assertIsNone(stubs.run_backup.call_args.kwargs.get("promote_lock_path"))
        self.assertIsNone(stubs.run_backup.call_args.kwargs.get("prepare_promotion"))

    def test_infer_recovery_sheet_settings_classifies_signing_key_shards_by_payload(self) -> None:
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

        self.assertEqual(policy, (None, ShardingConfig(2, 4)))

    def test_infer_recovery_sheet_settings_selects_shards_by_binding_regardless_of_location(
        self,
    ) -> None:
        doc_id = doc_id_from_doc_hash(_ROOT_HASH)
        root_shards = _passphrase_shard_frames("secret", doc_id=doc_id)[:2]
        unrelated_shards = _passphrase_shard_frames(
            "other", share_count=5, doc_id=b"\x99" * 8, doc_hash=b"\x99" * 32
        )[:2]
        loaded = _loaded_source(["arbitrary-documents"], [*unrelated_shards, *root_shards])
        policy = _infer_recovery_sheet_settings(
            source_key_frames=loaded.sheet_frames,
            root_doc_id=doc_id,
            root_doc_hash=_ROOT_HASH,
            sign_pub=_SIGN_PUB,
        )
        self.assertEqual(policy, (ShardingConfig(2, 3), None))

    def test_infer_recovery_sheet_settings_rejects_shards_without_a_trusted_signing_key(
        self,
    ) -> None:
        with self.assertRaises(ApiCommandError) as ctx:
            _infer_recovery_sheet_settings(
                root_doc_id=_ROOT_ID,
                root_doc_hash=_ROOT_HASH,
                sign_pub=None,
                passphrase_shard_frames=_passphrase_shard_frames()[:2],
            )

        self.assertEqual(ctx.exception.code, issue_codes.REBUILD_INVALID_POLICY)
        self.assertEqual(ctx.exception.details, {"stage": "root_shard_policy"})

    def test_infer_source_shard_policy_rejects_shards_without_a_trusted_signing_key(self) -> None:
        shard_frames = _passphrase_shard_frames(
            doc_id=doc_id_from_doc_hash(_UPDATE_HASH), doc_hash=_UPDATE_HASH
        )[:2]

        with self.assertRaises(ApiCommandError) as ctx:
            _infer_recovery_sheet_settings(
                source_key_frames=shard_frames,
                sign_pub=None,
                root_doc_id=_ROOT_ID,
                root_doc_hash=_ROOT_HASH,
                selected_extension_doc_hash=_UPDATE_HASH.hex(),
            )

        self.assertEqual(ctx.exception.code, issue_codes.REBUILD_INVALID_POLICY)
        self.assertEqual(ctx.exception.details, {"stage": "source_shard_policy"})

    def test_run_rebuild_preserves_external_unlock_shard_policy(self) -> None:
        result, backup_plan = _rebuild_with_shards(
            _passphrase_shard_frames()[:2],
            _chain(),
            ["/separate/shard-a.pdf", "/separate/shard-b.pdf"],
        )

        self.assertEqual(result.doc_id, b"\xaa" * 8)
        self.assertEqual(backup_plan.sharding, ShardingConfig(2, 3))
        self.assertTrue(backup_plan.sealed)

    def test_run_rebuild_preserves_extension_local_unlock_shard_policy(self) -> None:
        result, backup_plan = _rebuild_with_shards(
            _passphrase_shard_frames(
                doc_id=doc_id_from_doc_hash(_UPDATE_HASH), doc_hash=_UPDATE_HASH
            )[:2],
            _updated_chain(),
            ["/separate/extension-shard-a.pdf"],
        )

        self.assertEqual(result.doc_id, b"\xaa" * 8)
        self.assertEqual(backup_plan.sharding, ShardingConfig(2, 3))
        self.assertTrue(backup_plan.sealed)

    def test_run_rebuild_rejects_selected_extension_unlock_shard_with_wrong_frame_doc_id(
        self,
    ) -> None:
        shard_frames = _passphrase_shard_frames(doc_id=b"\x99" * 8, doc_hash=_UPDATE_HASH)[:2]

        with self.assertRaises(ApiCommandError) as ctx:
            _rebuild_with_shards(
                shard_frames, _updated_chain(), ["/separate/extension-shard-a.pdf"]
            )

        self.assertEqual(ctx.exception.code, issue_codes.REBUILD_INVALID_POLICY)
        self.assertEqual(ctx.exception.details, {"stage": "source_shard_policy"})

    def test_run_rebuild_filters_mixed_unlock_shards_to_selected_head_policy(self) -> None:
        root_shard_frames = _passphrase_shard_frames(share_count=5)[:2]
        extension_shard_frames = _passphrase_shard_frames(
            doc_id=doc_id_from_doc_hash(_UPDATE_HASH), doc_hash=_UPDATE_HASH
        )[:2]

        result, backup_plan = _rebuild_with_shards(
            (*root_shard_frames, *extension_shard_frames),
            _updated_chain(),
            ["/mixed/root-a.pdf", "/mixed/ext-a.pdf"],
        )

        self.assertEqual(result.doc_id, b"\xaa" * 8)
        self.assertEqual(backup_plan.sharding, ShardingConfig(2, 3))
        self.assertTrue(backup_plan.sealed)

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
                rebuild(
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
                rebuild(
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
            sheet_settings=(ShardingConfig(2, 3), ShardingConfig(2, 3)),
        ) as stubs:
            result = rebuild(
                RebuildRequest(
                    backup_folder="/tmp/root",
                    output_dir="/tmp/out",
                    passphrase="secret",
                    recovery_payload_files=[Path("shard-a.payloads")],
                    recovery_documents=[Path("shard-a.pdf")],
                    auth_text_file="auth.txt",
                    expected_head_doc_hash="ab" * 32,
                )
            )

        self.assertEqual(result.doc_id, b"\xaa" * 8)
        self.assertEqual(result.doc_hash, b"\xaa" * 32)
        self.assertEqual(result.recovery_check_paths, (result.qr_path,))
        self.assertEqual(result.output_paths, (result.qr_path, result.recovery_path))
        self.assertTrue(result.signing_key_preserved)
        self.assertEqual(result.documents, ())
        recover_args = stubs.plan_recovery_request.call_args.args[0]
        self.assertIsInstance(recover_args, RecoveryRequest)
        self.assertEqual(recover_args.scan_paths, (Path("/tmp/root"),))
        self.assertEqual(recover_args.shard_payload_files, (Path("shard-a.payloads"),))
        self.assertEqual(recover_args.shard_scan_paths, (Path("shard-a.pdf"),))
        self.assertEqual(recover_args.auth_text_file, Path("auth.txt"))
        self.assertIsNone(recover_args.auth_payloads_file)
        self.assertEqual(recover_args.expected_head_doc_hash, "ab" * 32)
        self.assertFalse(recover_args.allow_unsigned)
        backup_plan = stubs.run_backup.call_args.kwargs["plan"]
        self.assertEqual(stubs.run_backup.call_args.kwargs["output_dir"], Path("/tmp/out"))
        self.assertEqual(backup_plan.sharding, ShardingConfig(2, 3))
        self.assertEqual(backup_plan.signing_seed_mode, SigningSeedMode.SHARDED)
        self.assertEqual(backup_plan.signing_seed_sharding, ShardingConfig(2, 3))
        self.assertFalse(backup_plan.sealed)
        backup_options = stubs.run_backup.call_args.kwargs
        self.assertEqual(backup_options["signing_seed_override"], b"\x33" * 32)
        self.assertEqual(backup_options["input_origin"], "directory")
        self.assertEqual(backup_options["input_roots"], ("reconstructed-state",))
        self.assertEqual(backup_options["render_origin"].kind, "rebuilt_backup")
        self.assertEqual(backup_options["publication_durability"], "required")
        self.assertNotIn("promote_lock_path", backup_options)
        self.assertNotIn("prepare_promotion", backup_options)
        self.assertNotIn("validate_promotion", backup_options)

    def test_run_rebuild_derives_public_key_from_manifest_seed_when_auth_missing(self) -> None:
        with _stubbed_rebuild(
            _plan_without_sheets(),
            _chain(signing_seed=b"\x33" * 32),
            root_dir=Path("/tmp/root"),
            sheet_settings=(ShardingConfig(2, 3), ShardingConfig(2, 3)),
        ) as stubs:
            result = rebuild(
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
            sheet_settings=(None, None),
        ) as stubs:
            result = rebuild(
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
        backup_plan = stubs.run_backup.call_args.kwargs["plan"]
        self.assertEqual(backup_plan, DocumentPlan(sealed=True))
        self.assertIsNone(stubs.run_backup.call_args.kwargs["signing_seed_override"])

    def test_run_rebuild_rejects_invalid_inherited_signing_key_shard_policy(self) -> None:
        with _stubbed_rebuild(
            _plan_without_sheets(SimpleNamespace(sign_pub=b"\x55" * 32)),
            _chain(signing_seed=b"\x33" * 32),
            root_dir=Path("/tmp/root"),
            sheet_settings=(None, ShardingConfig(2, 3)),
        ) as stubs:
            with self.assertRaisesRegex(ValueError, "signing-key shards require passphrase shards"):
                rebuild(
                    RebuildRequest(
                        backup_folder="/tmp/root",
                        output_dir="/tmp/out",
                        passphrase="secret",
                        allow_stale_head=True,
                    )
                )

        stubs.run_backup.assert_not_called()


def test_rebuild_reports_the_missing_source_folder(tmp_path: Path) -> None:
    folder = tmp_path / "missing-root"
    request = RebuildRequest(
        backup_folder=folder,
        output_dir=tmp_path / "out",
        passphrase="secret",
        allow_stale_head=True,
    )
    with pytest.raises(ValueError) as failure:
        rebuild(request)
    assert str(failure.value) == f"backup source folder not found: {folder}"


@pytest.mark.parametrize("destination", ["output", "layout debug"])
@pytest.mark.parametrize("placement", ["root", "inside", "link"])
def test_rebuild_keeps_outputs_outside_the_source(
    tmp_path: Path, destination: str, placement: str
) -> None:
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
        backup_folder=root,
        output_dir=target if destination == "output" else tmp_path / "out",
        layout_debug_dir=target if destination == "layout debug" else None,
        passphrase="secret",
        allow_stale_head=True,
    )
    with pytest.raises(
        ValueError,
        match=f"rebuild {destination} directory must not be the source folder or inside it",
    ):
        rebuild(request)
    assert not list(root.iterdir())


def test_rebuild_keeps_the_checked_destination_during_recovery(tmp_path: Path) -> None:
    root = tmp_path / "source"
    root.mkdir()
    request = RebuildRequest(
        backup_folder=root, output_dir=tmp_path / "out", passphrase="secret", allow_stale_head=True
    )
    plan = _plan_without_sheets()

    def recover(*_args, **kwargs):
        assert kwargs["session"] is request.recovery_session
        request.output_dir = root / "changed"
        request.layout_debug_dir = root / "debug"
        return plan

    with _stubbed_rebuild(plan, _chain()) as stubs:
        stubs.plan_recovery_request.side_effect = recover
        rebuild(request)

    assert stubs.run_backup.call_args.kwargs["output_dir"] == tmp_path / "out"
    assert stubs.run_backup.call_args.kwargs["layout_debug_dir"] is None


def test_rebuild_refuses_a_symlink_as_source(tmp_path: Path) -> None:
    root = tmp_path / "source"
    root.mkdir()
    link = tmp_path / "link"
    try:
        link.symlink_to(root, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"symlinks unavailable: {exc}")
    request = RebuildRequest(
        backup_folder=link, output_dir=tmp_path / "out", passphrase="secret", allow_stale_head=True
    )
    with pytest.raises(ValueError, match="backup source folder must not be a symlink"):
        rebuild(request)
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"backup_folder": None}, "REBUILD_SOURCE_REQUIRED"),
        ({"source_paths": [Path("root.pdf")]}, "REBUILD_SOURCE_REQUIRED"),
        ({"allow_stale_head": False}, "REBUILD_HEAD_TRUST_REQUIRED"),
        (
            {"allow_stale_head": False, "backup_folder": None, "source_paths": [Path("root.pdf")]},
            "REBUILD_HEAD_TRUST_REQUIRED",
        ),
        ({"output_dir": None}, "REBUILD_OUTPUT_REQUIRED"),
        ({"passphrase": None}, "REBUILD_UNLOCK_REQUIRED"),
        (
            {"auth_text_file": Path("auth.txt"), "auth_payloads_file": Path("auth.payloads")},
            "REBUILD_SIGNATURE_SOURCE_CONFLICT",
        ),
    ],
)
def test_rebuild_refuses_invalid_request_before_opening_inputs(
    tmp_path: Path, changes, code: str
) -> None:
    fields = {
        "backup_folder": tmp_path / "missing",
        "passphrase": "test phrase",
        "output_dir": tmp_path / "new",
        "allow_stale_head": True,
    }
    request = RebuildRequest(**(fields | changes))
    with pytest.raises(TaskValidationError) as failure:
        rebuild(request)
    assert failure.value.code == code
    assert not (tmp_path / "new").exists()


def test_rebuild_revalidates_unchecked_print_choices(tmp_path: Path) -> None:
    request = RebuildRequest(
        backup_folder=tmp_path / "missing",
        passphrase="test phrase",
        output_dir=tmp_path / "new",
        allow_stale_head=True,
    )
    with pytest.raises(ValueError, match="QR|qr_chunk_size"):
        rebuild(request.model_copy(update={"qr_chunk_size": 0}))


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
        assert policy == (ShardingConfig(2, 3), None)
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
