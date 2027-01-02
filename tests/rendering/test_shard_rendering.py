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

import pytest
from pypdf import PdfReader

from ethernity.config import load_app_config
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.crypto import sharding
from ethernity.crypto.signing import generate_signing_keypair
from ethernity.encoding.framing import DOC_ID_LEN, FrameType, decode_frame
from ethernity.encoding.qr_payloads import QR_PAYLOAD_CODEC_RAW
from ethernity.jobs.shared import shard_rendering
from ethernity.qr.scan import scan_qr_payloads
from ethernity.render.service import RenderService
from ethernity.render.types import DocumentOrigin


def _print_and_scan(
    tmp_path: Path, shard: sharding.ShardPayload, kind: str
) -> tuple[sharding.ShardPayload, str]:
    doc_id = shard.doc_hash[:DOC_ID_LEN]
    origin = DocumentOrigin(kind="replacement_recovery")
    checked = []
    service = RenderService(
        load_app_config(DEFAULT_CONFIG_PATH), on_checked_page=lambda *event: checked.append(event)
    )
    output = shard_rendering.render_shard_document(
        shard,
        doc_id=doc_id,
        output_dir=str(tmp_path),
        render_service=service,
        qr_payload_codec=QR_PAYLOAD_CODEC_RAW,
        origin=origin,
    )
    assert checked == [(kind, 1, 1)]
    prefix = kind.replace("_", "-")
    assert output == str(tmp_path / f"{prefix}-{doc_id.hex()}-1-of-{shard.share_count}.pdf")
    (payload,) = scan_qr_payloads((output,))
    frame = decode_frame(payload)
    assert frame.frame_type == FrameType.KEY_DOCUMENT
    assert frame.doc_id == doc_id
    assert frame.data == sharding.encode_shard_payload(shard)
    scanned = sharding.decode_shard_payload(frame.data)
    assert scanned.doc_hash[:DOC_ID_LEN] == frame.doc_id
    (page,) = PdfReader(output).pages
    text = " ".join(page.extract_text().lower().split())
    assert "replacement" in text
    return scanned, text


def test_replacement_names_the_required_quorum(tmp_path: Path) -> None:
    private, public = generate_signing_keypair()
    shard = sharding.split_passphrase(
        "alpha bravo", threshold=2, shares=3, doc_hash=b"h" * 32, sign_priv=private, sign_pub=public
    )[0]
    _, text = _print_and_scan(tmp_path, shard, "shard")
    assert "any 2 of the 3 shards" in text


@pytest.mark.parametrize("kind", ("shard", "signing_key_shard"))
def test_one_printed_sheet_recovers_the_secret_it_names(tmp_path: Path, kind: str) -> None:
    private, public = generate_signing_keypair()
    secret = "alpha bravo"
    if kind == "shard":
        shards = sharding.split_passphrase(
            secret, threshold=1, shares=2, doc_hash=b"h" * 32, sign_priv=private, sign_pub=public
        )
    else:
        shards = sharding.split_signing_seed(
            private, threshold=1, shares=2, doc_hash=b"h" * 32, sign_priv=private, sign_pub=public
        )

    scanned, text = _print_and_scan(tmp_path, shards[0], kind)
    if kind == "shard":
        assert "this shard alone can recover the passphrase" in text
        assert sharding.recover_passphrase([scanned]) == secret
    else:
        assert "this shard alone can recover the signing key" in text
        assert sharding.recover_signing_seed([scanned]) == private
