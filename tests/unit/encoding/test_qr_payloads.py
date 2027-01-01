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

from base64 import b64encode

import pytest

from ethernity.config import load_app_config
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.core.bounds import MAX_QR_PAYLOAD_CHARS
from ethernity.encoding.framing import encode_frame
from ethernity.encoding.qr_payloads import decode_qr_payload, encode_qr_payload
from ethernity.render.service import RenderService
from tests.support.backups import frame


def test_qr_transport_preserves_binary_and_unpadded_standard_base64() -> None:
    data = b"\xfb\xff"
    assert encode_qr_payload(data) == "+/8"
    assert decode_qr_payload("+/8") == decode_qr_payload(b"+/8") == data
    assert encode_qr_payload(data, codec="raw") == data
    assert decode_qr_payload(data, codec="raw") == data
    with pytest.raises(ValueError, match="invalid raw QR payload"):
        decode_qr_payload("not-bytes", codec="raw")


@pytest.mark.parametrize(
    "text", ["not-base64@@", "YQ==", "AB"], ids=["alphabet", "padding", "tail-bits"]
)
def test_decode_rejects_noncanonical_base64(text: str) -> None:
    with pytest.raises(ValueError, match="invalid base64 QR payload"):
        decode_qr_payload(text)


def test_render_service_limits_text_but_preserves_raw_frames() -> None:
    service = RenderService(config=load_app_config(path=DEFAULT_CONFIG_PATH))
    # A v1 main frame of this size has 16 header bytes and a 4-byte checksum.
    full = frame(b"x" * 2284)
    text = b64encode(encode_frame(full)).decode("ascii")
    assert len(text) == MAX_QR_PAYLOAD_CHARS == 3072
    assert service.build_qr_payloads([full]) == [text]
    with pytest.raises(ValueError, match="MAX_QR_PAYLOAD_CHARS"):
        service.build_qr_payloads([frame(full.data + b"x")])

    raw = frame(b"x" * MAX_QR_PAYLOAD_CHARS)
    assert service.build_qr_payloads([raw], codec="raw") == [encode_frame(raw)]
