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

from functools import partial
from unittest import mock

import pytest

from ethernity.encoding.chunking import DEFAULT_CHUNK_SIZE, chunk_payload
from ethernity.encoding.framing import DOC_ID_LEN, FrameType, encode_frame
from ethernity.encoding.qr_payloads import (
    QR_PAYLOAD_CODEC_BASE64,
    QR_PAYLOAD_CODEC_RAW,
    encode_qr_payload,
)
from ethernity.qr.capacity import choose_frame_chunk_size, fits_qr_payload
from ethernity.qr.codec import QrConfig, make_qr


@mock.patch("ethernity.qr.capacity.make_qr", side_effect=ValueError("too big"))
def test_fits_qr_payload_false_on_error(_make_qr: mock.MagicMock) -> None:
    assert not fits_qr_payload(b"abc", QrConfig())


def test_a_configured_mask_is_checked_and_without_one_the_first_is(subtests) -> None:
    for configured, checked in ((None, 0), (0, 0), (5, 5)):
        with subtests.test(configured=configured):
            with mock.patch("ethernity.qr.capacity.make_qr") as make:
                assert fits_qr_payload(b"abc", QrConfig(mask=configured))
            assert make.call_args.kwargs["mask"] == checked


def test_the_check_agrees_with_every_mask_up_to_the_last_byte(subtests) -> None:
    """A code is made with the mask that scans best, and the check does not know which."""
    cases = (
        (QrConfig(), 2331),
        (QrConfig(error="H"), 1273),
        (QrConfig(error="L", version=10, micro=False), 271),
        (QrConfig(error="M", version=10, boost_error=False), 213),
        (QrConfig(error="H", version=5), 44),
    )
    for config, most in cases:
        full, too_much = b"\xff" * most, b"\xff" * (most + 1)
        for mask in (None, *range(8)):
            with subtests.test(error=config.error, version=config.version, mask=mask):
                chosen = config.model_copy(update={"mask": mask})
                assert fits_qr_payload(full, chosen)
                assert not fits_qr_payload(too_much, chosen)
        # Only automatic mask selection takes a different path in the encoder.
        _make(full, config)
        with pytest.raises(ValueError, match="does not fit"):
            _make(too_much, config)


def _make(payload: bytes, config: QrConfig) -> None:
    make_qr(
        payload,
        error=config.error,
        version=config.version,
        mask=config.mask,
        micro=config.micro,
        boost_error=config.boost_error,
    )


DOC_ID = b"\x10" * DOC_ID_LEN
PAYLOAD = b"\xff" * 5000
_choose = partial(
    choose_frame_chunk_size,
    len(PAYLOAD),
    preferred_chunk_size=DEFAULT_CHUNK_SIZE,
    doc_id=DOC_ID,
    frame_type=FrameType.MAIN_DOCUMENT,
)


@pytest.mark.parametrize(
    ("error", "version", "preferred"),
    [("L", 10, DEFAULT_CHUNK_SIZE), ("H", None, 2048)],
)
def test_overlarge_chunks_scale_down_to_fit_first_and_last_qr(error, version, preferred) -> None:
    config = QrConfig(error=error, version=version, micro=False, boost_error=False)
    size = _choose(qr_config=config, preferred_chunk_size=preferred)
    assert 0 < size < preferred
    frames = chunk_payload(
        PAYLOAD,
        doc_id=DOC_ID,
        frame_type=FrameType.MAIN_DOCUMENT,
        chunk_size=size,
    )
    assert len(frames) > 1
    _make(encode_qr_payload(encode_frame(frames[0])), config)
    _make(encode_qr_payload(encode_frame(frames[-1])), config)


def test_auto_version_keeps_default_chunk_size_when_it_fits() -> None:
    config = QrConfig(error="L", version=None, micro=False, boost_error=False)
    assert _choose(qr_config=config) == DEFAULT_CHUNK_SIZE


def test_raw_codec_fits_larger_chunks_than_base64() -> None:
    config = QrConfig(error="H", version=10, micro=False, boost_error=False)
    base64_size = _choose(qr_config=config, payload_codec=QR_PAYLOAD_CODEC_BASE64)
    assert _choose(qr_config=config, payload_codec=QR_PAYLOAD_CODEC_RAW) > base64_size
