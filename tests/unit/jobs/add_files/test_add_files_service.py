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

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from unittest import mock

import pytest
from pypdf import PdfWriter

from ethernity.crypto.document_identity import doc_id_and_hash_from_ciphertext
from ethernity.encoding.framing import Frame, encode_frame
from ethernity.extensions import resources
from ethernity.extensions.staging import extension_output_directory_name
from ethernity.formats.extension_mode import UpdateMode
from ethernity.jobs.add_files import prepare
from ethernity.jobs.add_files.document_validation import (
    validate_main_document,
    validate_recovery_document,
)
from ethernity.jobs.add_files.errors import AddFilesError
from ethernity.jobs.add_files.execution import assess_prepared_add_files
from ethernity.jobs.add_files.prepare import (
    prepare_add_files_run,
)
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.shared import issue_codes
from ethernity.render.fallback_labels import AUTH_FALLBACK_LABEL, MAIN_FALLBACK_LABEL
from ethernity.render.types import FallbackSummary
from tests.support.backups import FILES, frame, small_backup, write_scans


def _fallback_summary(*frames: Frame) -> FallbackSummary:
    return FallbackSummary(
        section_frame_digests=tuple(
            hashlib.sha256(encode_frame(frame)).hexdigest() for frame in frames
        ),
        section_titles=(AUTH_FALLBACK_LABEL, MAIN_FALLBACK_LABEL),
        expected_section_count=len(frames),
        emitted_block_count=len(frames),
        emitted_line_count=len(frames),
        consumed_section_count=len(frames),
        fully_consumed=True,
        emitted_fallback_lines=("auth-line", "main-line"),
    )


def test_prepare_requires_an_explicit_input_scope() -> None:
    with pytest.raises(AddFilesError) as caught:
        prepare_add_files_run(AddFilesRequest(output_dir=Path("/tmp/root")))
    assert caught.value.code == issue_codes.ADD_FILES_INPUT_REQUIRED


def test_prepare_rejects_a_noop_diff(addition: AddFilesRequest, tmp_path):
    note = tmp_path / "notes.txt"
    note.write_bytes(FILES["notes.txt"])
    os.utime(note, (1, 1))
    addition.input_paths = [note]
    with pytest.raises(AddFilesError) as noop:
        prepare_add_files_run(addition)
    assert noop.value.code == issue_codes.ADD_FILES_NO_CHANGES


def test_preparation_remembers_the_head_diff_and_destination(addition: AddFilesRequest):
    prepared = prepare_add_files_run(addition)
    chosen = addition.output_dir
    addition.output_dir = Path("later")
    backup = small_backup(updates=2, mode=UpdateMode.INCREMENTAL)
    assert prepared.diff.new_paths == ("source.txt",)
    assert prepared.source.chain.head_doc_hash == backup.updates[-1].doc_hash
    assert prepared.request.output_dir == chosen


def test_automatic_destination_uses_the_verified_root_and_blocks_collisions_before_encryption(
    tmp_path, monkeypatch, addition
):
    monkeypatch.chdir(tmp_path)
    addition.output_dir = None
    prepared = prepare_add_files_run(addition)
    backup = small_backup(updates=2, mode=UpdateMode.INCREMENTAL)
    destination = tmp_path / f"backup-{backup.original.signature.doc_id.hex()}-update-03"
    assert prepared.request.output_dir == destination
    assert addition.output_dir is None
    assert not destination.exists()
    destination.mkdir()
    marker = destination / "keep.txt"
    marker.write_text("existing output")
    with mock.patch(
        "ethernity.jobs.add_files.execution.encrypt_prepared_extension_document"
    ) as encrypted:
        with pytest.raises(AddFilesError) as caught:
            assess_prepared_add_files(prepared)
    assert caught.value.code == issue_codes.EXTENSION_PUBLISH_TARGET_INVALID
    encrypted.assert_not_called()
    assert marker.read_text() == "existing output"


@pytest.mark.parametrize("index", [0, -1, True])
def test_update_directory_name_rejects_invalid_index(index: int) -> None:
    with pytest.raises(ValueError):
        extension_output_directory_name(b"r" * 32, index)


def test_update_directory_name_rejects_short_root_fingerprint() -> None:
    with pytest.raises(ValueError):
        extension_output_directory_name(b"r" * 8, 1)


def test_assessment_applies_limits_to_the_new_document_and_combined_bytes(addition, monkeypatch):
    prepared = prepare_add_files_run(addition)
    source = prepared.source
    monkeypatch.setattr(resources, "MAX_RECOVERY_DOCUMENTS", source.document_count)
    with monkeypatch.context() as before:
        before.setattr(
            prepare, "encrypt_bytes_with_passphrase", lambda *a, **k: pytest.fail("over limit")
        )
        with pytest.raises(ValueError, match=f"{source.document_count + 1} recovery documents"):
            assess_prepared_add_files(prepared)

    monkeypatch.setattr(resources, "MAX_RECOVERY_DOCUMENTS", source.document_count + 1)
    monkeypatch.setattr(resources, "MAX_RECOVERY_CIPHERTEXT_BYTES", source.ciphertext_bytes)
    with pytest.raises(ValueError, match="aggregate ciphertext bytes"):
        assess_prepared_add_files(prepared)


def test_assessment_encrypts_the_selected_file_without_creating_output(addition, tmp_path):
    addition.output_dir = tmp_path / "new-parent" / "chosen-output"
    prepared = prepare_add_files_run(addition)
    source = prepared.source
    encrypted = assess_prepared_add_files(prepared).encrypted
    assert sorted(path.name for path in tmp_path.iterdir()) == ["carrier.txt", "source.txt"]
    document = encrypted.built.document
    assert document.header.parent_doc_hash == source.chain.head_doc_hash
    assert document.header.index == prepared.next_index
    assert document.header.update_mode == source.update_mode
    assert [file.path for file in document.files] == ["source.txt"]
    assert encrypted.plaintext_size == len(document.encode())
    assert (encrypted.doc_id, encrypted.doc_hash) == doc_id_and_hash_from_ciphertext(
        encrypted.ciphertext
    )


def test_main_carrier_rejects_missing_auth(tmp_path: Path) -> None:
    document = small_backup().original
    source = write_scans(tmp_path / "scans", pages=document.pages)
    with pytest.raises(AddFilesError, match="missing auth payload") as caught:
        validate_main_document(
            path=source,
            expected_doc_id=document.signature.doc_id,
            expected_doc_hash=document.doc_hash,
            expected_sign_pub=document.signer,
            require_auth=True,
        )
    assert caught.value.code == issue_codes.EXTENSION_MAIN_CARRIER_INVALID


@pytest.mark.parametrize(
    "failure,message",
    [
        ("unreadable", "recovery.pdf is invalid"),
        ("no summary", "missing fallback render summary"),
        ("blank page", "missing the .* fallback section label"),
    ],
)
def test_invalid_recovery_pdf_is_a_carrier_failure(
    tmp_path: Path, failure: str, message: str
) -> None:
    document = small_backup().original
    frames = (document.signature, frame(document.ciphertext))
    path = tmp_path / "recovery.pdf"
    if failure == "unreadable":
        path.write_bytes(b"damaged PDF")
    else:
        writer = PdfWriter()
        writer.add_blank_page(width=400, height=600)
        writer.write(path)

    with pytest.raises(AddFilesError, match=message) as caught:
        validate_recovery_document(
            path=path,
            frames=frames,
            fallback_summary=None if failure == "no summary" else _fallback_summary(*frames),
            expected_doc_id=document.signature.doc_id,
            expected_doc_hash=document.doc_hash,
            expected_sign_pub=document.signer,
            require_auth=True,
        )
    assert caught.value.code == issue_codes.EXTENSION_MAIN_CARRIER_INVALID
    if failure == "unreadable":
        assert caught.value.details["path"] == str(path)
