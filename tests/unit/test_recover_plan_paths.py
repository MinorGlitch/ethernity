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

from ethernity.crypto.document_identity import doc_id_and_hash_from_ciphertext
from ethernity.encoding.framing import Frame, FrameType
from ethernity.workflows.recovery import inputs as recover_inputs, planning as recover_plan
from ethernity.workflows.recovery.frame_inputs import FrameInputResult, NoQrFramesError
from ethernity.workflows.shared.requests import RecoveryRequest
from tests.support.environment import home_environment


class TestRecoverPlanPathNormalization(unittest.TestCase):
    def test_frames_from_args_expands_user_paths(self) -> None:
        args = RecoveryRequest(recovery_text_file="~/recovery.txt")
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

    def test_frames_from_args_scan_expands_user_paths(self) -> None:
        args = RecoveryRequest(scan_paths=["~/backup-dir"])
        with tempfile.TemporaryDirectory() as tmpdir:
            home = Path(tmpdir) / "home"
            home.mkdir()
            with mock.patch.dict("os.environ", home_environment(home), clear=False):
                with mock.patch.object(
                    recover_inputs.frame_inputs,
                    "recovery_frames_from_scan",
                    return_value=FrameInputResult(frames=("main", "auth")),
                ) as scan_mock:
                    frames, label, detail = recover_inputs.load_recovery_frames(
                        args,
                        allow_unsigned=False,
                    )
        self.assertEqual(frames, ["main", "auth"])
        self.assertEqual(label, "Backup PDF or images")
        self.assertEqual(detail, str(home / "backup-dir"))
        scan_mock.assert_called_once_with(
            [str(home / "backup-dir")],
            notice_sink=mock.ANY,
        )

    def test_frames_from_args_root_selection_does_not_change_scan_inputs(self) -> None:
        args = RecoveryRequest(scan_paths=["~/backup-dir"], extension_index=0)
        with tempfile.TemporaryDirectory() as tmpdir:
            home = Path(tmpdir) / "home"
            home.mkdir()
            with mock.patch.dict("os.environ", home_environment(home), clear=False):
                with mock.patch.object(
                    recover_inputs.frame_inputs,
                    "recovery_frames_from_scan",
                    return_value=FrameInputResult(frames=("root-main", "root-auth")),
                ) as scan_mock:
                    frames, label, detail = recover_inputs.load_recovery_frames(
                        args,
                        allow_unsigned=False,
                    )

        self.assertEqual(frames, ["root-main", "root-auth"])
        self.assertEqual(label, "Backup PDF or images")
        self.assertEqual(detail, str(home / "backup-dir"))
        scan_mock.assert_called_once_with(
            [str(home / "backup-dir")],
            notice_sink=mock.ANY,
        )

    def test_frames_from_args_can_mix_scan_with_fallback_text(self) -> None:
        args = RecoveryRequest(recovery_text_file="~/extension.txt", scan_paths=["~/root.pdf"])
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

    def test_shard_and_auth_paths_expand_user_paths(self) -> None:
        args = RecoveryRequest(
            auth_text_file="~/auth.txt",
            shard_text_files=["~/s1.txt"],
            shard_payload_files=["~/s2.txt"],
            shard_scan_paths=["~/s3.pdf"],
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            home = Path(tmpdir) / "home"
            home.mkdir()
            with mock.patch.dict("os.environ", home_environment(home), clear=False):
                with mock.patch.object(
                    recover_inputs.frame_inputs,
                    "auth_frames_from_fallback",
                    return_value=FrameInputResult(frames=("auth",)),
                ) as auth_mock:
                    auth_frames = recover_inputs.load_extra_auth_frames(
                        args,
                        allow_unsigned=False,
                    )
                with mock.patch.object(
                    recover_inputs.frame_inputs,
                    "frame_from_fallback",
                    return_value="shard",
                ) as shard_fallback_mock:
                    with mock.patch.object(
                        recover_inputs.frame_inputs,
                        "frames_from_payloads",
                        return_value=["payload-shard"],
                    ) as shard_payload_mock:
                        with mock.patch.object(
                            recover_inputs.frame_inputs,
                            "shard_frames_from_scan",
                            return_value=FrameInputResult(frames=("scan-shard",)),
                        ) as shard_scan_mock:
                            shard_frames, shard_fallback, shard_payloads, shard_scan = (
                                recover_inputs.load_shard_frames(
                                    args,
                                )
                            )
        self.assertEqual(auth_frames, ["auth"])
        auth_mock.assert_called_once_with(
            str(home / "auth.txt"), allow_invalid_auth=False, notice_sink=mock.ANY
        )
        self.assertEqual(shard_frames, ["shard", "payload-shard", "scan-shard"])
        self.assertEqual(shard_fallback, [str(home / "s1.txt")])
        self.assertEqual(shard_payloads, [str(home / "s2.txt")])
        self.assertEqual(shard_scan, [str(home / "s3.pdf")])
        shard_fallback_mock.assert_called_once_with(str(home / "s1.txt"))
        shard_payload_mock.assert_called_once_with(
            str(home / "s2.txt"),
            label="shard text lines",
        )
        shard_scan_mock.assert_called_once_with(
            [str(home / "s3.pdf")],
            notice_sink=mock.ANY,
        )

    def test_shard_and_auth_loading_preserves_preloaded_frames(self) -> None:
        auth_frame = Frame(
            version=1,
            frame_type=FrameType.AUTH,
            doc_id=b"\x11" * 16,
            index=0,
            total=1,
            data=b"auth",
        )
        shard_frame = Frame(
            version=1,
            frame_type=FrameType.KEY_DOCUMENT,
            doc_id=b"\x22" * 16,
            index=0,
            total=1,
            data=b"shard",
        )
        args = RecoveryRequest(
            auth_frames=[auth_frame],
            shard_frames=[shard_frame],
        )

        auth_frames = recover_inputs.load_extra_auth_frames(
            args,
            allow_unsigned=False,
        )
        shard_frames, shard_fallback, shard_payloads, shard_scan = recover_inputs.load_shard_frames(
            args,
        )

        self.assertEqual(auth_frames, [auth_frame])
        self.assertEqual(shard_frames, [shard_frame])
        self.assertEqual(shard_fallback, [])
        self.assertEqual(shard_payloads, [])
        self.assertEqual(shard_scan, [])

    def test_a_scan_without_codes_keeps_its_error_type_and_its_message(self) -> None:
        args = RecoveryRequest(scan_paths=["blank.png"])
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
        ciphertext = b"test ciphertext"
        doc_id, _ = doc_id_and_hash_from_ciphertext(ciphertext)
        frame = Frame(1, FrameType.MAIN_DOCUMENT, doc_id, 0, 1, ciphertext)
        args = RecoveryRequest(
            output_path="~/recovered", frames=[frame], passphrase="secret", allow_unsigned=True
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            home = Path(tmpdir) / "home"
            home.mkdir()
            with mock.patch.dict("os.environ", home_environment(home), clear=False):
                plan = recover_plan.plan_from_request(args)
        self.assertEqual(plan.output_path, str(home / "recovered"))


if __name__ == "__main__":
    unittest.main()
