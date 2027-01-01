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

import io

import pytest
import zxingcpp
from PIL import Image

from ethernity.encoding.framing import encode_frame
from ethernity.qr.codec import QrConfig, qr_bytes
from tests.support.backups import frame


@pytest.mark.parametrize(
    "dark,light",
    [
        ("white", "#ffffff"),
        ("fff", "ffffff"),
        ((0, 0, 0), "black"),
        ((0, 0, 0, 0), "white"),
        ("white", "black"),
    ],
)
def test_indistinguishable_and_inverted_print_colors_are_rejected(dark, light) -> None:
    with pytest.raises(ValueError, match="darker"):
        qr_bytes(b"contrast", dark=dark, light=light)


@pytest.mark.parametrize(
    "payload,options",
    [
        (b"hello-binary", {}),
        ("TEST-123", {}),
        ("unicode recovery caf\u00e9", {"micro": False}),
        ("recovery \u6f22\u5b57 \u2603", {"micro": False}),
        pytest.param(bytes(range(256)), {}, id="all-byte-values"),
        (b"short-hex", {"dark": "000", "light": "fff"}),
        (b"rgb", {"dark": "000000", "light": "ffffff"}),
        (b"rgba", {"dark": "000000ff", "light": "ffffffff"}),
        (b"scale-1", {"scale": 1}),
        (b"scale-10", {"scale": 10}),
        (b"border-0", {"border": 0}),
        (b"border-2", {"border": 2}),
        (b"border-8", {"border": 8}),
    ],
)
def test_zxing_reads_the_printed_png(payload, options) -> None:
    expected = payload.encode("utf-8") if isinstance(payload, str) else payload
    with Image.open(io.BytesIO(qr_bytes(payload, **options))) as image:
        assert image.format == "PNG"
        assert [code.bytes for code in zxingcpp.read_barcodes(image)] == [expected]


def test_default_error_level_carries_a_full_2048_byte_chunk() -> None:
    assert QrConfig().error == "M"
    data = encode_frame(frame(bytes(range(256)) * 8))
    assert len(data) == 2068
    with Image.open(io.BytesIO(qr_bytes(data))) as image:
        assert [code.bytes for code in zxingcpp.read_barcodes(image)] == [data]


def test_unsupported_options_and_overflow_are_rejected() -> None:
    with pytest.raises(TypeError):
        qr_bytes(b"data", module_shape="rounded")
    with pytest.raises(
        ValueError, match=r"QR payload does not fit.*payload_bytes=4000.*error=Q.*lower QR error"
    ):
        qr_bytes(b"x" * 4000, error="Q")


def test_svg_output() -> None:
    svg = qr_bytes(b"svg-test", kind="svg")
    assert svg.startswith((b"<?xml", b"<svg"))
    assert b"</svg>" in svg
