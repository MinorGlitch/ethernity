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

import unittest
from unittest import mock

from ethernity.encoding.chunking import DEFAULT_CHUNK_SIZE, chunk_payload
from ethernity.encoding.framing import DOC_ID_LEN, FrameType, encode_frame
from ethernity.encoding.qr_payloads import (
    QR_PAYLOAD_CODEC_BASE64,
    QR_PAYLOAD_CODEC_RAW,
    encode_qr_payload,
)
from ethernity.qr.capacity import choose_frame_chunk_size, fits_qr_payload
from ethernity.qr.codec import QrConfig, make_qr


class TestQrPayloadCapacity(unittest.TestCase):
    @mock.patch("ethernity.qr.capacity.make_qr", return_value=object())
    def test_fits_qr_payload_true(self, _make_qr: mock.MagicMock) -> None:
        self.assertTrue(fits_qr_payload(b"abc", QrConfig()))

    @mock.patch("ethernity.qr.capacity.make_qr", side_effect=ValueError("too big"))
    def test_fits_qr_payload_false_on_error(self, _make_qr: mock.MagicMock) -> None:
        self.assertFalse(fits_qr_payload(b"abc", QrConfig()))

    def test_a_configured_mask_is_checked_and_without_one_the_first_is(self) -> None:
        for configured, checked in ((None, 0), (0, 0), (5, 5)):
            with self.subTest(configured=configured):
                with mock.patch("ethernity.qr.capacity.make_qr") as make:
                    self.assertTrue(fits_qr_payload(b"abc", QrConfig(mask=configured)))
                self.assertEqual(make.call_args.kwargs["mask"], checked)

    def test_the_check_agrees_with_every_mask_up_to_the_last_byte(self) -> None:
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
                with self.subTest(error=config.error, version=config.version, mask=mask):
                    chosen = config.model_copy(update={"mask": mask})
                    self.assertTrue(fits_qr_payload(full, chosen))
                    self.assertFalse(fits_qr_payload(too_much, chosen))
                    self._make(full, chosen)
                    with self.assertRaisesRegex(ValueError, "does not fit"):
                        self._make(too_much, chosen)

    @staticmethod
    def _make(payload: bytes, config: QrConfig) -> None:
        make_qr(
            payload,
            error=config.error,
            version=config.version,
            mask=config.mask,
            micro=config.micro,
            boost_error=config.boost_error,
        )


class TestQrChunkSize(unittest.TestCase):
    def test_choose_frame_chunk_size_scales_down_for_fixed_version(self) -> None:
        payload_len = 5000
        ciphertext = b"\xff" * payload_len
        doc_id = b"\x10" * DOC_ID_LEN
        qr_config = QrConfig(error="L", version=10, micro=False, boost_error=False)

        chunk_size = choose_frame_chunk_size(
            payload_len,
            preferred_chunk_size=DEFAULT_CHUNK_SIZE,
            doc_id=doc_id,
            frame_type=FrameType.MAIN_DOCUMENT,
            qr_config=qr_config,
        )
        self.assertGreater(chunk_size, 0)
        self.assertLess(chunk_size, DEFAULT_CHUNK_SIZE)

        frames = chunk_payload(
            ciphertext,
            doc_id=doc_id,
            frame_type=FrameType.MAIN_DOCUMENT,
            chunk_size=chunk_size,
        )
        self.assertGreater(len(frames), 1)

        for frame in (frames[0], frames[-1]):
            qr_payload = encode_qr_payload(encode_frame(frame))
            make_qr(
                qr_payload,
                error=qr_config.error,
                version=qr_config.version,
                mask=qr_config.mask,
                micro=qr_config.micro,
                boost_error=qr_config.boost_error,
            )

    def test_choose_frame_chunk_size_keeps_default_for_auto_version(self) -> None:
        payload_len = 5000
        doc_id = b"\x22" * DOC_ID_LEN
        qr_config = QrConfig(error="L", version=None, micro=False, boost_error=False)

        chunk_size = choose_frame_chunk_size(
            payload_len,
            preferred_chunk_size=DEFAULT_CHUNK_SIZE,
            doc_id=doc_id,
            frame_type=FrameType.MAIN_DOCUMENT,
            qr_config=qr_config,
        )
        self.assertEqual(chunk_size, DEFAULT_CHUNK_SIZE)

    def test_choose_frame_chunk_size_scales_down_for_auto_version_high_error(self) -> None:
        payload_len = 5000
        ciphertext = b"\xff" * payload_len
        doc_id = b"\x33" * DOC_ID_LEN
        qr_config = QrConfig(error="H", version=None, micro=False, boost_error=False)
        oversized_chunk = 2048  # more than one high-error QR code can hold

        chunk_size = choose_frame_chunk_size(
            payload_len,
            preferred_chunk_size=oversized_chunk,
            doc_id=doc_id,
            frame_type=FrameType.MAIN_DOCUMENT,
            qr_config=qr_config,
        )
        self.assertGreater(chunk_size, 0)
        self.assertLess(chunk_size, oversized_chunk)

        frames = chunk_payload(
            ciphertext,
            doc_id=doc_id,
            frame_type=FrameType.MAIN_DOCUMENT,
            chunk_size=chunk_size,
        )
        self.assertGreater(len(frames), 1)

        for frame in (frames[0], frames[-1]):
            qr_payload = encode_qr_payload(encode_frame(frame))
            make_qr(
                qr_payload,
                error=qr_config.error,
                version=qr_config.version,
                mask=qr_config.mask,
                micro=qr_config.micro,
                boost_error=qr_config.boost_error,
            )

    def test_choose_frame_chunk_size_raw_codec_fits_larger_chunks(self) -> None:
        payload_len = 5000
        doc_id = b"\x44" * DOC_ID_LEN
        qr_config = QrConfig(error="H", version=10, micro=False, boost_error=False)

        base64_chunk_size = choose_frame_chunk_size(
            payload_len,
            preferred_chunk_size=DEFAULT_CHUNK_SIZE,
            doc_id=doc_id,
            frame_type=FrameType.MAIN_DOCUMENT,
            qr_config=qr_config,
            payload_codec=QR_PAYLOAD_CODEC_BASE64,
        )
        raw_chunk_size = choose_frame_chunk_size(
            payload_len,
            preferred_chunk_size=DEFAULT_CHUNK_SIZE,
            doc_id=doc_id,
            frame_type=FrameType.MAIN_DOCUMENT,
            qr_config=qr_config,
            payload_codec=QR_PAYLOAD_CODEC_RAW,
        )
        self.assertGreater(raw_chunk_size, base64_chunk_size)


if __name__ == "__main__":
    unittest.main()
