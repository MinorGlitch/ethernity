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

import io
import os
from dataclasses import replace
from pathlib import Path
from unittest import mock

import pytest

from ethernity.encoding.framing import DOC_ID_LEN, Frame, FrameType, encode_frame
from ethernity.encoding.qr_payloads import encode_qr_payload
from ethernity.encoding.zbase32 import encode_zbase32
from ethernity.jobs.shared.notices import WorkflowNotice
from ethernity.jobs.shared.recovery import frame_inputs as inputs
from ethernity.qr.scan import NoQrPayloadsError, QrScanError, ScannedQrPayload

MAIN = Frame(1, FrameType.MAIN_DOCUMENT, b"\x11" * DOC_ID_LEN, 0, 1, b"payload")
AUTH = replace(MAIN, frame_type=FrameType.AUTH, data=b"auth")
SHARD = replace(MAIN, frame_type=FrameType.KEY_DOCUMENT)
MAIN_TEXT = encode_zbase32(encode_frame(MAIN))
AUTH_TEXT = encode_zbase32(encode_frame(AUTH))
PAYLOAD = encode_qr_payload(encode_frame(MAIN))


@pytest.fixture
def write(tmp_path):
    def write_text(text: str, name: str = "input.txt") -> str:
        path = tmp_path / name
        path.write_text(text, encoding="utf-8")
        return str(path)

    return write_text


def test_read_text_lines_reports_file_not_found(tmp_path) -> None:
    with pytest.raises(FileNotFoundError, match="file not found"):
        inputs._read_text_lines(str(tmp_path / "missing"))


def test_read_text_lines_reports_utf8_decode_errors(tmp_path) -> None:
    path = tmp_path / "input.txt"
    path.write_bytes(b"\xff\xfe\xfd")
    with pytest.raises(ValueError, match="not UTF-8 text"):
        inputs._read_text_lines(str(path))


def test_read_text_lines_reports_os_error(write) -> None:
    path = write("ok")
    with mock.patch("os.open", side_effect=OSError("blocked")):
        with pytest.raises(OSError, match="unable to read file"):
            inputs._read_text_lines(path)


def test_read_size_limit_still_applies_if_file_grows_after_stat(write, monkeypatch) -> None:
    path = Path(write("x"))
    small_stat = path.lstat()
    path.write_text("x" * 12, encoding="utf-8")
    monkeypatch.setattr(inputs, "MAX_RECOVERY_TEXT_BYTES", 10)
    monkeypatch.setattr(Path, "lstat", lambda self: small_stat)
    monkeypatch.setattr(os, "fstat", lambda fd: small_stat)
    with pytest.raises(ValueError, match="MAX_RECOVERY_TEXT_BYTES"):
        inputs._read_text_lines(str(path))


def test_read_text_lines_reads_stdin(monkeypatch) -> None:
    monkeypatch.setattr(inputs.sys, "stdin", io.StringIO("a\nb\n"))
    assert inputs._read_text_lines("-") == ["a", "b"]


def test_shards_from_fallback_and_payload_files_keep_input_order(write) -> None:
    second = replace(SHARD, doc_id=b"\x35" * DOC_ID_LEN)
    fallback = write(f"SHARD FRAME\n{encode_zbase32(encode_frame(SHARD))}", "fallback.txt")
    payloads = write(encode_qr_payload(encode_frame(second)), "payloads.txt")
    assert inputs._frames_from_shard_inputs([fallback], [payloads]) == [SHARD, second]
    with pytest.raises(ValueError, match="no shard QR payloads"):
        inputs._frames_from_shard_inputs([], [write("\n")])


@pytest.mark.parametrize(("marker", "label"), [("", "fallback"), ("SHARD FRAME\n", "key")])
def test_single_fallback_label_matches_marker(write, marker, label) -> None:
    with pytest.raises(ValueError, match=rf"no recovery lines found \({label}\)"):
        inputs.frame_from_fallback(write(marker + "  \n"))


def test_frame_from_fallback_rejects_multiple_marked_sections(write) -> None:
    with pytest.raises(ValueError, match="exactly one marked fallback section"):
        inputs.frame_from_fallback(write("MAIN FRAME\naaa\nSHARD FRAME\nbbb"))


@pytest.mark.parametrize(
    ("text", "mode"),
    [
        (f"MAIN FRAME\n{MAIN_TEXT}", "fallback_marked"),
        (PAYLOAD, "payload"),
        (MAIN_TEXT, "fallback"),
    ],
)
def test_recovery_text_detects_input_format(text, mode) -> None:
    actual, result = inputs.parse_recovery_text(text)
    assert actual == mode
    assert result.frames == (MAIN,)


@pytest.mark.parametrize("text", ["%%%\n***", "\n   "])
def test_recovery_text_rejects_invalid_lines(text) -> None:
    with pytest.raises(ValueError, match="neither a valid QR payload list"):
        inputs.parse_recovery_text(text)


def test_empty_lines_are_not_valid_fallback_or_payload_text() -> None:
    lines = ["", "   "]
    assert not inputs._all_lines_match_fallback_text(lines)
    with pytest.raises(ValueError, match="no QR payloads found"):
        inputs._frames_from_payload_lines(lines, source="stdin")


def test_marked_fallback_must_include_requested_section(write) -> None:
    with pytest.raises(ValueError, match="missing MAIN fallback section"):
        inputs._frames_from_fallback_lines(["AUTH FRAME", AUTH_TEXT], allow_invalid_auth=False)
    with pytest.raises(ValueError, match="missing AUTH fallback section"):
        inputs.auth_frames_from_fallback(
            write(f"MAIN FRAME\n{MAIN_TEXT}"), allow_invalid_auth=False
        )


def test_fallback_rejects_content_before_first_marker() -> None:
    with pytest.raises(ValueError, match="before the first marked fallback section"):
        inputs._frames_from_fallback_lines(
            ["junk", "MAIN FRAME", MAIN_TEXT], allow_invalid_auth=False
        )


def test_auth_frames_read_marked_and_unmarked_fallback(write, subtests) -> None:
    for name, text in (
        ("unmarked", AUTH_TEXT),
        ("marked", f"MAIN FRAME\n{MAIN_TEXT}\nAUTH FRAME\n{AUTH_TEXT}"),
    ):
        with subtests.test(name=name):
            result = inputs.auth_frames_from_fallback(write(text), allow_invalid_auth=False)
            assert result == inputs.FrameInputResult(frames=(AUTH,))
    for name, text in (("unmarked", "\n"), ("marked", "AUTH FRAME\n  \n")):
        with (
            subtests.test(name=name),
            pytest.raises(ValueError, match=r"no recovery lines found \(auth\)"),
        ):
            inputs.auth_frames_from_fallback(write(text), allow_invalid_auth=False)


def test_invalid_auth_section_is_only_ignored_with_notice_when_allowed(write) -> None:
    path = write(f"MAIN FRAME\n{MAIN_TEXT}\nAUTH FRAME\nbad")
    with pytest.raises(ValueError) as error:
        inputs.auth_frames_from_fallback(path, allow_invalid_auth=False)

    heard: list[WorkflowNotice] = []
    result = inputs.auth_frames_from_fallback(
        path, allow_invalid_auth=True, notice_sink=heard.append
    )
    assert result.frames == ()
    (notice,) = result.notices
    assert notice.code == "FALLBACK_SECTION_INVALID"
    assert notice.message == f"invalid auth fallback ignored: {error.value}"
    assert heard == [notice]


def test_frames_from_payload_text_reports_invalid_line_index() -> None:
    assert inputs.frames_from_payload_text(PAYLOAD) == inputs.FrameInputResult(frames=(MAIN,))
    with pytest.raises(ValueError, match="line 2"):
        inputs.frames_from_payload_text(f"{PAYLOAD}\n%%%")


def test_auth_payloads_reject_non_auth_frames(write) -> None:
    auth = encode_qr_payload(encode_frame(AUTH))
    assert inputs.auth_frames_from_payloads(write(auth + "\n")) == [AUTH]
    with pytest.raises(ValueError, match="AUTH payloads only"):
        inputs.auth_frames_from_payloads(write(PAYLOAD + "\n"))


@pytest.fixture
def scanner(monkeypatch):
    scan = mock.Mock(return_value=[])
    monkeypatch.setattr(inputs, "scan_qr_payloads_with_sources", scan)
    return scan


@pytest.mark.parametrize(
    ("failure", "error", "reason"),
    [
        (QrScanError("boom"), ValueError, "scan failed"),
        (None, inputs.NoQrFramesError, "no QR payloads found"),
        (
            NoQrPayloadsError("no QR codes found in scan inputs"),
            inputs.NoQrFramesError,
            "scan failed: no QR codes found",
        ),
    ],
)
def test_scan_failure_classification(scanner, failure, error, reason) -> None:
    scanner.side_effect = failure
    with pytest.raises(error, match=reason):
        inputs.frames_from_scan(["scan.png"])


def test_frames_from_scan_reports_all_invalid_payloads(scanner) -> None:
    scanner.return_value = [
        ScannedQrPayload(b"bad-1", Path("scan.png")),
        ScannedQrPayload(b"bad-2", Path("scan.png")),
    ]
    with pytest.raises(ValueError, match=r"invalid QR payloads \(2\)"):
        inputs.frames_from_scan(["scan.png"])


KIT = b"<!doctype html><title>Ethernity Recovery Kit</title><script>shell</script>"


def test_invalid_explicit_frame_is_not_hidden_by_valid_input(scanner) -> None:
    extension = Path("wallet-extension-one.pdf")
    scanner.return_value = [
        ScannedQrPayload(encode_frame(MAIN), Path("root.pdf")),
        ScannedQrPayload(b"bad-extension", extension, source_is_explicit=True),
    ]
    with pytest.raises(ValueError, match="explicit scan input yielded invalid QR payloads"):
        inputs.frames_from_scan(["root.pdf", str(extension)])


def test_single_raw_auth_frame_can_be_scanned_on_its_own(scanner) -> None:
    scanner.return_value = [ScannedQrPayload(encode_frame(AUTH), Path("scan.png"))]
    assert inputs.frames_from_scan(["scan.png"]) == [AUTH]


def test_frames_from_scan_combines_partial_carriers_without_name_checks(scanner) -> None:
    scanner.return_value = [
        ScannedQrPayload(
            encode_frame(MAIN),
            Path("copies/extensions/99/qr_document-01-deadbeefcafebabe.pdf"),
            source_is_explicit=True,
        ),
        ScannedQrPayload(encode_frame(AUTH), Path("photo-of-page.png"), source_is_explicit=True),
    ]
    assert inputs.frames_from_scan(["copies", "photo-of-page.png"]) == [MAIN, AUTH]


def test_frames_from_scan_ignores_companion_kit_content(scanner) -> None:
    script = b'<script>(globalThis._k||(globalThis._k=[])).push("chunk")</script>'
    scanner.return_value = [
        ScannedQrPayload(encode_frame(MAIN), Path("backup.pdf")),
        ScannedQrPayload(KIT, Path("companion-1.pdf"), source_is_explicit=True),
        ScannedQrPayload(script, Path("companion-2.pdf"), source_is_explicit=True),
    ]
    assert inputs.frames_from_scan(["folder"]) == [MAIN]


def test_companion_payload_does_not_hide_invalid_explicit_frame_payload(scanner) -> None:
    source = Path("mixed.pdf")
    scanner.return_value = [
        ScannedQrPayload(KIT, source, source_is_explicit=True),
        ScannedQrPayload(b"broken", source, source_is_explicit=True),
    ]
    with pytest.raises(ValueError, match="explicit scan input yielded invalid"):
        inputs.frames_from_scan([str(source)])


@pytest.mark.parametrize(
    "doc_id", ["deadbeefcafebabe", "cafebabedeadbeef"], ids=["matching", "stale"]
)
def test_scanned_extension_uses_frame_identity_not_filename(scanner, doc_id) -> None:
    path = Path("root/extensions/01/qr_document-01-deadbeefcafebabe.pdf")
    frames = [replace(frame, doc_id=bytes.fromhex(doc_id)) for frame in (MAIN, AUTH)]
    scanner.return_value = [ScannedQrPayload(encode_frame(frame), path) for frame in frames]
    assert inputs.frames_from_scan(["root"]) == frames


def test_recovery_filters_out_shards_and_rejects_shard_only_input(scanner) -> None:
    shard = ScannedQrPayload(encode_frame(SHARD), Path("backup.pdf"))
    scanner.return_value = [
        ScannedQrPayload(encode_frame(MAIN), Path("backup.pdf")),
        ScannedQrPayload(encode_frame(AUTH), Path("backup.pdf")),
        shard,
    ]
    result = inputs.recovery_frames_from_scan(["backup-dir"])
    assert result.frames == (MAIN, AUTH)
    (notice,) = result.notices
    assert notice.code == "RECOVERY_SHARD_PAYLOADS_IGNORED"

    scanner.return_value = [shard]
    with pytest.raises(ValueError, match="did not contain recovery QR payloads"):
        inputs.recovery_frames_from_scan(["backup-dir"])


def test_decode_payload_rejects_non_ascii_bytes() -> None:
    with pytest.raises(ValueError, match="must be ASCII"):
        inputs._decode_payload("π".encode())


def test_decode_payload_enforces_char_limit(monkeypatch) -> None:
    monkeypatch.setattr(inputs, "MAX_QR_PAYLOAD_CHARS", 4)
    with pytest.raises(ValueError, match="MAX_QR_PAYLOAD_CHARS"):
        inputs._decode_payload("AAAAAA")
