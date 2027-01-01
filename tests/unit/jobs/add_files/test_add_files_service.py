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

from ethernity.crypto.document_identity import doc_id_and_hash_from_ciphertext
from ethernity.crypto.signing import AuthPayload
from ethernity.encoding.framing import Frame, FrameType, encode_frame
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
    encrypt_prepared_extension_document,
    prepare_add_files_run,
)
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.shared import issue_codes
from ethernity.jobs.shared.recovery.frame_inputs import FrameInputResult
from ethernity.render.errors import RenderValidationError
from ethernity.render.fallback_labels import AUTH_FALLBACK_LABEL, MAIN_FALLBACK_LABEL
from ethernity.render.types import FallbackSummary
from tests.support.backups import FILES, frame, small_backup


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


def test_assessment_encrypts_the_selected_file_for_the_authenticated_chain(addition):
    prepared = prepare_add_files_run(addition)
    with mock.patch.object(
        prepare, "require_chain_resource_limits", wraps=prepare.require_chain_resource_limits
    ) as limits:
        encrypted = encrypt_prepared_extension_document(prepared)
    before, after = limits.call_args_list
    source = prepared.source
    assert (
        before.kwargs["document_count"]
        == after.kwargs["document_count"]
        == source.document_count + 1
    )
    assert before.kwargs["total_ciphertext_bytes"] == source.ciphertext_bytes
    assert after.kwargs["total_ciphertext_bytes"] == source.ciphertext_bytes + len(
        encrypted.ciphertext
    )
    document = encrypted.built.document
    assert document.header.parent_doc_hash == source.chain.head_doc_hash
    assert document.header.index == prepared.next_index
    assert document.header.update_mode == source.update_mode
    assert [file.path for file in document.files] == ["source.txt"]
    assert encrypted.plaintext_size == len(document.encode())
    assert (encrypted.doc_id, encrypted.doc_hash) == doc_id_and_hash_from_ciphertext(
        encrypted.ciphertext
    )


def test_main_carrier_rejects_missing_auth() -> None:
    ciphertext = b"enc:extension"
    doc_id, doc_hash = doc_id_and_hash_from_ciphertext(ciphertext)
    main = frame(ciphertext)
    with mock.patch(
        "ethernity.jobs.add_files.document_validation.recovery_frames_from_scan",
        return_value=FrameInputResult(frames=(main,)),
    ):
        with pytest.raises(AddFilesError) as caught:
            validate_main_document(
                path=Path("recovery.pdf"),
                expected_doc_id=doc_id,
                expected_doc_hash=doc_hash,
                expected_sign_pub=b"\x44" * 32,
                require_auth=True,
            )
    assert caught.value.code == issue_codes.EXTENSION_MAIN_CARRIER_INVALID
    assert "missing auth payload" in str(caught.value)


def test_recovery_document_validates_the_fallback_summary() -> None:
    ciphertext = b"enc:extension"
    doc_id, doc_hash = doc_id_and_hash_from_ciphertext(ciphertext)
    auth = frame(b"auth", frame_type=FrameType.AUTH, doc_id=doc_id)
    main = frame(ciphertext)
    reader = object()
    summary = _fallback_summary(auth, main)
    with (
        mock.patch(
            "ethernity.jobs.add_files.document_validation._validate_recovery_document_pdf",
            return_value=reader,
        ),
        mock.patch(
            "ethernity.jobs.add_files.document_validation.validate_fallback_text_in_pdf"
        ) as validate_text,
        mock.patch(
            "ethernity.jobs.add_files.document_validation.resolve_required_auth_payload",
            return_value=(
                AuthPayload(1, doc_hash, b"\x44" * 32, b"\x55" * 64),
                "verified",
            ),
        ),
    ):
        validate_recovery_document(
            path=Path("recovery.pdf"),
            frames=(auth, main),
            fallback_summary=summary,
            expected_doc_id=doc_id,
            expected_doc_hash=doc_hash,
            expected_sign_pub=b"\x44" * 32,
            require_auth=True,
        )
    args = validate_text.call_args.kwargs
    assert args["reader"] is reader
    assert args["fallback_summary"] is summary
    assert [(s.label, s.frame) for s in args["fallback_sections"]] == [
        (AUTH_FALLBACK_LABEL, auth),
        (MAIN_FALLBACK_LABEL, main),
    ]


def test_recovery_document_requires_a_fallback_summary() -> None:
    ciphertext = b"enc:extension"
    doc_id, doc_hash = doc_id_and_hash_from_ciphertext(ciphertext)
    main = frame(ciphertext)
    with mock.patch(
        "ethernity.jobs.add_files.document_validation._validate_recovery_document_pdf",
        return_value=object(),
    ):
        with pytest.raises(AddFilesError) as caught:
            validate_recovery_document(
                path=Path("recovery.pdf"),
                frames=(main,),
                fallback_summary=None,
                expected_doc_id=doc_id,
                expected_doc_hash=doc_hash,
                expected_sign_pub=b"\x44" * 32,
                require_auth=True,
            )
    assert caught.value.code == issue_codes.EXTENSION_MAIN_CARRIER_INVALID
    assert "missing fallback render summary" in str(caught.value)


def test_recovery_document_wraps_pdf_validation_errors() -> None:
    with (
        mock.patch(
            "ethernity.jobs.add_files.document_validation.validate_pdf_has_pages",
            side_effect=RenderValidationError("invalid PDF"),
        ),
        pytest.raises(AddFilesError) as caught,
    ):
        validate_recovery_document(
            path=Path("recovery.pdf"),
            frames=(),
            fallback_summary=None,
            expected_doc_id=b"d" * 8,
            expected_doc_hash=b"h" * 32,
            expected_sign_pub=b"p" * 32,
            require_auth=True,
        )
    assert caught.value.code == issue_codes.EXTENSION_MAIN_CARRIER_INVALID
    assert "invalid PDF" in str(caught.value)
