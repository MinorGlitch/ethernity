from __future__ import annotations

import os
from pathlib import Path

import pytest
import segno
from PIL import Image

from ethernity.qr import scan
from ethernity.qr.scan import scan_qr_payloads


def test_real_qr_pdf_is_parsed_through_disposable_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    image_path = tmp_path / "qr.png"
    pdf_path = tmp_path / "untrusted-scan.pdf"
    segno.make("bounded-pdf-worker-payload", error="h").save(image_path, scale=10)
    with Image.open(image_path) as image:
        image.convert("RGB").save(pdf_path, "PDF")

    parent = os.getpid()
    decode = scan._scan_pdf

    def outside_parent(*args, **kwargs):
        assert os.getpid() != parent, "untrusted PDF decoded in the caller"
        return decode(*args, **kwargs)

    monkeypatch.setattr(scan, "_scan_pdf", outside_parent)
    assert scan_qr_payloads((pdf_path,)) == [b"bounded-pdf-worker-payload"]
