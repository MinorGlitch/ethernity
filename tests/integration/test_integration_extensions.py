# Copyright (C) 2026 Alex Stoyanov
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 3 of the License, or
# (at your option) any later version.

from __future__ import annotations

import json
import shutil
from pathlib import Path
from unittest import mock

import pytest
from pypdf import PdfReader

from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.formats.extension_mode import UpdateMode
from ethernity.jobs.add_files.models import PublishedExtensionResult
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.add_files.service import add_files, prepare_review
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.backup.service import create_backup
from ethernity.jobs.restore.service import RestoreRequest, restore
from ethernity.jobs.shared.recovery.frame_inputs import frames_from_scan
from ethernity.jobs.shared.recovery.session import RecoverySession
from tests.support.backups import write_codes
from tests.support.commands import suppress_output, temp_env

TEST_PASSPHRASE = "extension-integration-passphrase"


@pytest.fixture(scope="module")
def small_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A backup of one file, ``alpha.txt``. Copy it: it is made once for all modes."""
    folder = tmp_path_factory.mktemp("small-root")
    source = folder / "source"
    source.mkdir()
    (source / "alpha.txt").write_text("root-alpha", encoding="utf-8")
    with temp_env({"XDG_CONFIG_HOME": str(folder / "xdg")}):
        return _run_backup(source, folder / "original")


@pytest.mark.parametrize("mode", list(UpdateMode))
def test_renamed_scans_can_be_extended_directly_and_combined_with_text_inputs(
    tmp_path: Path,
    small_root: Path,
    mode: UpdateMode,
) -> None:
    source = tmp_path / "source"
    original = tmp_path / "original" / small_root.name
    scans = tmp_path / "scans"
    first_output = tmp_path / "independent-first-update"
    second_output = tmp_path / "unrelated-second-update"
    recovered = tmp_path / "recovered"
    debug = tmp_path / "layout-debug"
    source.mkdir()
    scans.mkdir()
    shutil.copytree(small_root, original)

    with temp_env({"XDG_CONFIG_HOME": str(tmp_path / "xdg")}):
        root_snapshot = _snapshot_tree(original)
        renamed_root = scans / "camera-page.pdf"
        shutil.copy2(original / "qr_document.pdf", renamed_root)
        (source / "alpha.txt").write_text("extension-alpha", encoding="utf-8")
        (source / "beta.txt").write_text("extension-beta", encoding="utf-8")
        first = _run_add_files(
            source,
            first_output,
            scan=[renamed_root],
            layout_debug_dir=debug,
            update_mode=mode,
        )

        assert {path.name for path in first.final_dir.iterdir()} == {
            f"qr_document-01-{first.doc_id.hex()}.pdf",
            f"recovery_document-01-{first.doc_id.hex()}.pdf",
        }
        assert len(PdfReader(first.recovery_document_path).pages) >= 1
        _assert_layout_debug(debug)
        assert first.final_dir == first_output
        assert _snapshot_tree(original) == root_snapshot
        assert not (original / "extensions").exists()

        first_snapshot = _snapshot_tree(first_output)
        frames = frames_from_scan([str(first.qr_document_path)])
        first_text = write_codes(tmp_path / "pasted-update.txt", reversed(frames))
        moved_root = tmp_path / "relocated" / "arbitrary-name.pdf"
        moved_root.parent.mkdir()
        renamed_root.rename(moved_root)

        (source / "later.txt").write_text("direct second update", encoding="utf-8")
        appended = _run_add_files(
            source,
            second_output,
            scan=[moved_root],
            payloads_file=first_text,
            expected_head_doc_hash=first.doc_hash.hex(),
        )
        loose_first = scans / "z.pdf"
        loose_second = scans / "a.pdf"
        shutil.copy2(first.qr_document_path, loose_first)
        shutil.copy2(appended.qr_document_path, loose_second)
        _run_recover(
            [loose_second, moved_root]
            if mode == UpdateMode.CUMULATIVE
            else [loose_second, moved_root, loose_first],
            recovered,
            expected_head_doc_hash=appended.doc_hash.hex(),
        )
        assert _snapshot_tree(original) == root_snapshot
        assert _snapshot_tree(first_output) == first_snapshot
        expected_guidance = (
            "you need no earlier update"
            if mode == UpdateMode.CUMULATIVE
            else "every update through this one"
        )
        for document in (appended.qr_document_path, appended.recovery_document_path):
            text = " ".join(page.extract_text() for page in PdfReader(document).pages)
            assert expected_guidance in " ".join(text.lower().split())

    assert appended.index == 2
    assert _snapshot_tree(recovered) == {
        "alpha.txt": b"extension-alpha",
        "beta.txt": b"extension-beta",
        "later.txt": b"direct second update",
    }


def test_add_files_replacement_sheets_recover_root_after_update_is_lost(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source"
    root = tmp_path / "backup"
    update_output = tmp_path / "update"
    recovered = tmp_path / "recovered"
    recovered_root = tmp_path / "recovered-root"
    source.mkdir()
    (source / "alpha.txt").write_text("root-alpha", encoding="utf-8")

    with temp_env({"XDG_CONFIG_HOME": str(tmp_path / "xdg")}):
        root = _run_backup(source, root, sharded=True)
        root_shards = sorted(root.glob("shard-*.pdf"))
        assert len(root_shards) == 3

        (source / "alpha.txt").write_text("extension-alpha", encoding="utf-8")
        request = AddFilesRequest(
            config_path=DEFAULT_CONFIG_PATH,
            source_paths=[root / "qr_document.pdf"],
            output_dir=update_output,
            allow_stale_head=True,
            input_dirs=[source],
            base_dir=source,
            recovery_documents=root_shards[:2],
            design="sentinel",
            create_recovery_sheets=True,
            recovery_threshold=2,
            recovery_sheet_count=3,
        )
        with suppress_output():
            assert not prepare_review(request)
            with mock.patch.object(
                RecoverySession,
                "recover_chain",
                side_effect=AssertionError("reviewed Add Files must not recover the source again"),
            ) as recover_chain:
                update = add_files(request)
            recover_chain.assert_not_called()

        assert not update.partial, update.recovery_sheets.error
        assert update.executed.index == 1
        assert update.recovery_sheets.status == "created"
        extension_names = {path.name for path in update_output.iterdir()}
        assert len(extension_names) == 2
        assert not any(
            name.startswith(("shard-", "signing-key-shard-")) for name in extension_names
        )
        replacement_sheets = list(update.recovery_sheets.paths)
        assert update.recovery_check_paths == (
            update.executed.qr_document_path,
            *replacement_sheets,
        )
        assert len(replacement_sheets) == 3
        assert all(
            path.parent.parent == tmp_path / "update-recovery-sheets" for path in replacement_sheets
        )
        _run_recover(
            [root / "qr_document.pdf", update_output],
            recovered,
            passphrase=None,
            shard_scan=replacement_sheets[:2],
        )
        shutil.rmtree(update_output)
        _run_recover(
            [root / "qr_document.pdf"],
            recovered_root,
            passphrase=None,
            shard_scan=replacement_sheets[:2],
        )
        (source / "later.txt").write_text("after lost update", encoding="utf-8")
        continued = _run_add_files(
            source,
            tmp_path / "continued-update",
            scan=[root / "qr_document.pdf"],
            passphrase=None,
            shard_scan=replacement_sheets[:2],
        )

    assert _snapshot_tree(recovered) == {"alpha.txt": b"extension-alpha"}
    assert _snapshot_tree(recovered_root) == {"alpha.txt": b"root-alpha"}
    assert continued.index == 1


def _run_backup(source: Path, root: Path, *, sharded: bool = False) -> Path:
    with suppress_output():
        result = create_backup(
            BackupRequest(
                config_path=DEFAULT_CONFIG_PATH,
                input_dirs=[source],
                base_dir=source,
                output_dir=root,
                passphrase=TEST_PASSPHRASE,
                recovery_method="recommended_shards" if sharded else "single_phrase",
            )
        )
    assert result.qr_path.is_file()
    assert result.recovery_path.is_file()
    return result.qr_path.parent


def _run_add_files(
    source: Path,
    output: Path,
    *,
    scan: list[Path],
    payloads_file: Path | None = None,
    expected_head_doc_hash: str | None = None,
    passphrase: str | None = TEST_PASSPHRASE,
    shard_scan: list[Path] | None = None,
    layout_debug_dir: Path | None = None,
    update_mode: UpdateMode | None = None,
) -> PublishedExtensionResult:
    request = AddFilesRequest(
        config_path=DEFAULT_CONFIG_PATH,
        source_paths=scan,
        payloads_file=payloads_file,
        output_dir=output,
        expected_head_doc_hash=expected_head_doc_hash,
        allow_stale_head=expected_head_doc_hash is None,
        input_dirs=[source],
        base_dir=source,
        passphrase=passphrase,
        update_mode=update_mode,
        recovery_documents=shard_scan or [],
        layout_debug_directory=layout_debug_dir,
        design="sentinel",
    )
    with suppress_output():
        result = add_files(request)
    assert not result.partial
    if expected_head_doc_hash is not None:
        review = request.assessment
        assert review is not None and review.assessed is not None
        assert review.assessed.prepared.plan.parent.head_doc_hash.hex() == expected_head_doc_hash
    return result.executed


def _run_recover(
    scan: list[Path],
    output: Path,
    *,
    passphrase: str | None = TEST_PASSPHRASE,
    shard_scan: list[Path] | None = None,
    expected_head_doc_hash: str | None = None,
) -> None:
    with suppress_output():
        restore(
            RestoreRequest(
                config_path=DEFAULT_CONFIG_PATH,
                source_paths=scan,
                expected_head_doc_hash=expected_head_doc_hash,
                passphrase=passphrase,
                recovery_documents=shard_scan or [],
                output_path=output,
            )
        )


def _assert_layout_debug(debug: Path) -> None:
    for filename, doc_type in {
        "qr_document.layout.json": "main",
        "recovery_document.layout.json": "recovery",
    }.items():
        payload = json.loads((debug / filename).read_text(encoding="utf-8"))
        assert payload["doc_type"] == doc_type
        assert payload["pages"]


def _snapshot_tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }
