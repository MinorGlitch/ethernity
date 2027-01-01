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

from pathlib import Path
from unittest import mock

import pytest

from ethernity.encoding.framing import encode_frame
from ethernity.encoding.zbase32 import encode_zbase32
from ethernity.jobs.restore.service import RestoreRequest
from ethernity.jobs.shared.recovery import inputs as recover_inputs, planning as recover_plan
from ethernity.jobs.shared.recovery.frame_inputs import NoQrFramesError
from ethernity.jobs.shared.recovery.inputs import RecoveryInputs
from tests.support import backups


def test_mixed_text_can_include_a_second_transcribed_document(tmp_path: Path) -> None:
    original = backups.small_backup().original
    second = backups.small_backup(seed=b"t" * 32).original
    text_file = tmp_path / "transcribed.txt"
    text_file.write_text(second.text, encoding="utf-8")
    inputs = RecoveryInputs(recovery_text=original.text, recovery_text_file=text_file)

    mixed, *_ = recover_inputs.load_recovery_frames(inputs, allow_unsigned=False)
    pasted, *_ = recover_inputs.load_recovery_frames(
        inputs.prefer_pasted_text(), allow_unsigned=False
    )
    assert {frame.doc_id for frame in mixed} == {original.signature.doc_id, second.signature.doc_id}
    assert {frame.doc_id for frame in pasted} == {original.signature.doc_id}
    assert inputs.recovery_text_file == text_file


@pytest.fixture
def home(tmp_path: Path, set_home) -> Path:
    set_home(tmp_path)
    return tmp_path


def test_all_selected_sources_are_read_together_from_home(home: Path) -> None:
    backup = backups.small_backup(updates=3)
    root, first, second, third = backup.documents
    (home / "update.txt").write_text(first.text, encoding="utf-8")
    backups.write_codes(home / "payloads.txt", second.signed)
    backups.write_scans(home / "scans", update=third.signed)
    request = RestoreRequest(
        inputs=RecoveryInputs(
            recovery_text=root.text,
            recovery_text_file="~/update.txt",
            payloads_file="~/payloads.txt",
            source_paths=["~/scans"],
        )
    )
    selection = request.source_selection()
    assert selection is not None
    source = request.recovery_session.load_source(selection.inputs)

    assert {doc.doc_hash for doc in source.documents} == {doc.doc_hash for doc in backup.documents}
    assert source.input_label == "Recovery inputs"
    assert source.input_detail is not None
    for name in ("update.txt", "payloads.txt", "scans"):
        assert str(home / name) in source.input_detail


def test_a_scan_without_codes_keeps_its_error_type_and_its_message(
    subtests: pytest.Subtests,
) -> None:
    args = RecoveryInputs(source_paths=["blank.png"])
    hint = "No QR data found. Try a clearer scan or paste recovery text."
    cases = (
        (NoQrFramesError("no QR payloads found"), hint),
        (ValueError("no QR payloads found"), hint),
        (
            ValueError("scan failed: broken"),
            "scan failed: broken. Check the scan path and try again.",
        ),
    )
    for sheets_too in (False, True):
        scan = "frames_from_scan" if sheets_too else "recovery_frames_from_scan"
        for error, words in cases:
            with subtests.test(scan=scan, error=error):
                with (
                    mock.patch.object(recover_inputs.frame_inputs, scan, side_effect=error),
                    pytest.raises(ValueError) as raised,
                ):
                    recover_inputs.load_recovery_frames(
                        args, allow_unsigned=False, include_recovery_sheets=sheets_too
                    )
                assert type(raised.value) is type(error)
                assert str(raised.value) == words
                assert raised.value.__cause__ is error


def test_recovery_plan_expands_output_path(home: Path) -> None:
    args = RecoveryInputs(
        recovery_text=backups.small_backup().original.text, passphrase=backups.PASSPHRASE
    )
    plan = recover_plan.plan_from_request(args, output_path=Path("~/recovered"))
    assert plan.output_path == str(home / "recovered")


def test_the_signature_and_shards_of_a_backup_are_read_from_the_home_folder(home: Path) -> None:
    """Put the guide of the small backup, and a shard of each kind of file, in the home folder."""

    backup = backups.small_backup()
    shards = backup.sheets()
    typed, listed, scanned = shards
    guide = backup.original.text
    (home / "guide.txt").write_text(guide, encoding="utf-8")
    (home / "typed.txt").write_text(encode_zbase32(encode_frame(typed)), encoding="utf-8")
    backups.write_codes(home / "codes.txt", [listed])
    backups.write_scans(home / "scans", shard=[scanned])
    request = RecoveryInputs(
        auth_text_file="~/guide.txt",
        recovery_payload_files=["~/codes.txt"],
        recovery_documents=["~/scans"],
    )

    signatures = recover_inputs.load_extra_auth_frames(request, allow_unsigned=False)
    typed = recover_inputs.frame_inputs.frame_from_fallback(str(home / "typed.txt"))
    frames = recover_inputs.load_shard_frames(
        request.recovery_payload_files, request.recovery_documents
    )

    assert signatures == [backup.original.signature]
    assert [typed, *frames] == list(shards)
