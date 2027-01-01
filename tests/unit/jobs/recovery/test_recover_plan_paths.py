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
from pathlib import Path
from unittest import mock

import pytest

from ethernity.encoding.framing import Frame, encode_frame
from ethernity.encoding.zbase32 import encode_zbase32
from ethernity.jobs.shared.recovery import inputs as recover_inputs, planning as recover_plan
from ethernity.jobs.shared.recovery.frame_inputs import FrameInputResult, NoQrFramesError
from ethernity.jobs.shared.recovery.inputs import RecoveryInputs
from tests.support import backups
from tests.support.commands import home_environment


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


class TestRecoverPlanPathNormalization(unittest.TestCase):
    def test_frames_from_args_expands_user_paths(self) -> None:
        args = RecoveryInputs(recovery_text_file="~/recovery.txt")
        with tempfile.TemporaryDirectory() as tmpdir:
            home = Path(tmpdir) / "home"
            home.mkdir()
            with mock.patch.dict("os.environ", home_environment(home), clear=False):
                with mock.patch.object(
                    recover_inputs.frame_inputs,
                    "frames_from_fallback",
                    return_value=FrameInputResult(frames=("frame",)),
                ) as fallback_mock:
                    frames, label, detail = recover_inputs.load_recovery_frames(
                        args,
                        allow_unsigned=False,
                    )
        self.assertEqual(frames, ["frame"])
        self.assertEqual(label, "Recovery text")
        self.assertEqual(detail, str(home / "recovery.txt"))
        fallback_mock.assert_called_once_with(
            str(home / "recovery.txt"),
            allow_invalid_auth=False,
            notice_sink=mock.ANY,
        )

    def test_scan_paths_are_expanded(self) -> None:
        with (
            tempfile.TemporaryDirectory() as home,
            mock.patch.dict("os.environ", home_environment(Path(home)), clear=False),
            mock.patch.object(
                recover_inputs.frame_inputs,
                "recovery_frames_from_scan",
                return_value=FrameInputResult(frames=("root-main", "root-auth")),
            ) as scan_mock,
        ):
            frames, label, detail = recover_inputs.load_recovery_frames(
                RecoveryInputs(source_paths=["~/backup-dir"]),
                allow_unsigned=False,
            )

            backup = str(Path(home) / "backup-dir")
            self.assertEqual(frames, ["root-main", "root-auth"])
            self.assertEqual((label, detail), ("Backup PDF or images", backup))
            scan_mock.assert_called_once_with([backup], notice_sink=mock.ANY)

    def test_frames_from_args_can_mix_scan_with_fallback_text(self) -> None:
        args = RecoveryInputs(recovery_text_file="~/extension.txt", source_paths=["~/root.pdf"])
        with tempfile.TemporaryDirectory() as tmpdir:
            home = Path(tmpdir) / "home"
            home.mkdir()
            with mock.patch.dict("os.environ", home_environment(home), clear=False):
                with mock.patch.object(
                    recover_inputs.frame_inputs,
                    "frames_from_fallback",
                    return_value=FrameInputResult(frames=("extension-main", "extension-auth")),
                ) as fallback_mock:
                    with mock.patch.object(
                        recover_inputs.frame_inputs,
                        "recovery_frames_from_scan",
                        return_value=FrameInputResult(frames=("root-main", "root-auth")),
                    ) as scan_mock:
                        frames, label, detail = recover_inputs.load_recovery_frames(
                            args,
                            allow_unsigned=False,
                        )
        self.assertEqual(frames, ["extension-main", "extension-auth", "root-main", "root-auth"])
        self.assertEqual(label, "Recovery inputs")
        self.assertEqual(
            detail,
            f"Recovery text: {home / 'extension.txt'}; Backup PDF or images: {home / 'root.pdf'}",
        )
        fallback_mock.assert_called_once_with(
            str(home / "extension.txt"),
            allow_invalid_auth=False,
            notice_sink=mock.ANY,
        )
        scan_mock.assert_called_once_with([str(home / "root.pdf")], notice_sink=mock.ANY)

    def test_a_scan_without_codes_keeps_its_error_type_and_its_message(self) -> None:
        args = RecoveryInputs(source_paths=["blank.png"])
        hint = "No QR data found. Try a clearer scan or paste recovery text."
        cases = (
            (NoQrFramesError("no QR payloads found"), NoQrFramesError, hint),
            (ValueError("no QR payloads found"), ValueError, hint),
            (
                ValueError("scan failed: broken"),
                ValueError,
                "scan failed: broken. Check the scan path and try again.",
            ),
        )
        for sheets_too in (False, True):
            scan = "frames_from_scan" if sheets_too else "recovery_frames_from_scan"
            for error, kind, words in cases:
                with (
                    self.subTest(scan=scan, error=error),
                    mock.patch.object(recover_inputs.frame_inputs, scan, side_effect=error),
                    self.assertRaises(ValueError) as raised,
                ):
                    recover_inputs.load_recovery_frames(
                        args, allow_unsigned=False, include_recovery_sheets=sheets_too
                    )
                self.assertIs(type(raised.exception), kind)
                self.assertEqual(str(raised.exception), words)
                self.assertIs(raised.exception.__cause__, error)

    def test_plan_from_args_expands_output_path(self) -> None:
        args = RecoveryInputs(
            recovery_text=encode_zbase32(encode_frame(backups.frame(b"test ciphertext"))),
            passphrase="secret",
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            home = Path(tmpdir) / "home"
            home.mkdir()
            with mock.patch.dict("os.environ", home_environment(home), clear=False):
                plan = recover_plan.plan_from_request(
                    args, output_path=Path("~/recovered"), allow_unsigned=True
                )
        self.assertEqual(plan.output_path, str(home / "recovered"))


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name, value in home_environment(tmp_path).items():
        monkeypatch.setenv(name, value)
    return tmp_path


def _signature_and_shards_in(home: Path, shards: tuple[Frame, Frame, Frame]) -> RecoveryInputs:
    """Put the guide of the small backup, and a shard of each kind of file, in the home folder."""

    typed, listed, scanned = shards
    guide = backups.small_backup().original.text
    (home / "guide.txt").write_text(guide, encoding="utf-8")
    (home / "typed.txt").write_text(encode_zbase32(encode_frame(typed)), encoding="utf-8")
    backups.write_codes(home / "codes.txt", [listed])
    backups.write_scans(home / "scans", shard=[scanned])
    return RecoveryInputs(
        auth_text_file="~/guide.txt",
        recovery_payload_files=["~/codes.txt"],
        recovery_documents=["~/scans"],
    )


def test_the_signature_and_shards_of_a_backup_are_read_from_the_home_folder(home: Path) -> None:
    backup = backups.small_backup()
    shards = backup.sheets()
    request = _signature_and_shards_in(home, shards)

    signatures = recover_inputs.load_extra_auth_frames(request, allow_unsigned=False)
    typed = recover_inputs.frame_inputs.frame_from_fallback(str(home / "typed.txt"))
    frames = recover_inputs.load_shard_frames(
        request.recovery_payload_files, request.recovery_documents
    )

    assert signatures == [backup.original.signature]
    assert [typed, *frames] == list(shards)


def test_each_reader_is_given_the_whole_path(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    request = _signature_and_shards_in(home, backups.small_backup().sheets())
    expected = {
        "auth_frames_from_fallback": mock.call(
            str(home / "guide.txt"), allow_invalid_auth=False, notice_sink=mock.ANY
        ),
        "frames_from_payloads": mock.call(str(home / "codes.txt"), label="shard text lines"),
        "shard_frames_from_scan": mock.call([str(home / "scans")], notice_sink=mock.ANY),
    }
    readers = {
        name: mock.Mock(wraps=getattr(recover_inputs.frame_inputs, name)) for name in expected
    }
    for name, reader in readers.items():
        monkeypatch.setattr(recover_inputs.frame_inputs, name, reader)

    recover_inputs.load_extra_auth_frames(request, allow_unsigned=False)
    recover_inputs.load_shard_frames(request.recovery_payload_files, request.recovery_documents)

    assert {name: reader.mock_calls for name, reader in readers.items()} == {
        name: [call] for name, call in expected.items()
    }


if __name__ == "__main__":
    unittest.main()
