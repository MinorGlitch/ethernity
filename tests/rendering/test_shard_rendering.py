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

from pathlib import Path
from unittest.mock import patch

from ethernity.config import load_app_config
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.crypto.sharding import encode_shard_payload, split_passphrase
from ethernity.crypto.signing import generate_signing_keypair
from ethernity.encoding.framing import DOC_ID_LEN, FrameType, encode_frame
from ethernity.encoding.qr_payloads import QR_PAYLOAD_CODEC_RAW
from ethernity.jobs.shared import shard_rendering
from ethernity.render.service import RenderService
from ethernity.render.types import DocumentOrigin, ShardPosition


def test_render_shard_document_builds_and_validates_its_pdf(tmp_path: Path) -> None:
    private, public = generate_signing_keypair()
    shard = split_passphrase(
        "alpha bravo", threshold=2, shares=3, doc_hash=b"h" * 32, sign_priv=private, sign_pub=public
    )[0]
    doc_id = shard.doc_hash[:DOC_ID_LEN]
    origin = DocumentOrigin(kind="replacement_recovery")
    with patch.object(
        shard_rendering,
        "validate_rendered_pdf_document",
        wraps=shard_rendering.validate_rendered_pdf_document,
    ) as validate:
        output = shard_rendering.render_shard_document(
            shard,
            doc_id=doc_id,
            output_dir=str(tmp_path),
            render_service=RenderService(load_app_config(DEFAULT_CONFIG_PATH)),
            qr_payload_codec=QR_PAYLOAD_CODEC_RAW,
            origin=origin,
        )

    assert output == str(tmp_path / f"shard-{doc_id.hex()}-1-of-3.pdf")
    validate.assert_called_once()
    assert validate.call_args.kwargs["document_label"] == "rendered shard document"
    inputs = validate.call_args.kwargs["inputs"]
    assert inputs.output_path == output
    assert inputs.origin == origin
    assert inputs.shard == ShardPosition(index=1, total=3, threshold=2)
    (frame,) = inputs.frames
    assert frame.frame_type == FrameType.KEY_DOCUMENT
    assert frame.doc_id == doc_id
    assert frame.data == encode_shard_payload(shard)
    assert tuple(inputs.qr_payloads) == (encode_frame(frame),)
