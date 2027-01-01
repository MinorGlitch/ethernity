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

import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from ethernity.publication import create_sibling_staging_dir
from ethernity.qr import scan
from ethernity.qr.scan import QrDecoder, QrScanError, scan_qr_payloads

PDF = b"%PDF-1.7\n"
PNG = b"\x89PNG\r\n\x1a\nfake"


@pytest.fixture
def scan_file(tmp_path):
    def write(name: str | Path, contents: bytes = b"") -> Path:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(contents)
        return path

    return write


@pytest.fixture
def decoder(monkeypatch):
    decoder = QrDecoder("dummy", mock.Mock(return_value=[]), mock.Mock(return_value=[]))
    monkeypatch.setattr(scan, "_load_decoder", lambda: decoder)
    return decoder


def test_invalid_scan_paths_raise(tmp_path, decoder) -> None:
    with pytest.raises(QrScanError, match="scan path not found"):
        scan_qr_payloads([tmp_path / "does-not-exist"])
    with pytest.raises(QrScanError, match="no scan files found in directory"):
        scan_qr_payloads([tmp_path])
    with pytest.raises(QrScanError):
        scan_qr_payloads([])


def test_scanning_collects_supported_files_regardless_of_directory_names(
    tmp_path, scan_file
) -> None:
    files = [
        scan_file("a.png"),
        scan_file("nested/c.PDF"),
        scan_file("scan-without-extension", PDF),
        scan_file("extensions/1/renamed.pdf"),
        scan_file("extensions/folder-without-index/nested/page.png"),
        scan_file("extensions/extension-99/recovery_document-01-deadbeefcafebabe.pdf"),
        scan_file("ordinary/notes-02-deadbeefcafebabe.pdf"),
    ]
    scan_file("b.txt", b"skip")
    scan_file("extensions/02", b"unrelated data")
    assert scan._iter_scan_files(tmp_path) == sorted(files)


def test_rejects_symlink_in_directory_and_as_explicit_input(tmp_path, scan_file) -> None:
    target = scan_file("outside.pdf", PDF)
    link = tmp_path / "linked.pdf"
    try:
        link.symlink_to(target)
    except OSError as exc:
        pytest.skip(f"symlinks unavailable: {exc}")

    with pytest.raises(QrScanError, match="scan file must not be a symlink"):
        scan._iter_scan_files(tmp_path)
    with pytest.raises(QrScanError, match="scan path must not be a symlink"):
        scan_qr_payloads([link])


def test_scan_collects_all_payloads_and_enforces_directory_limit(
    tmp_path, scan_file, decoder, monkeypatch
) -> None:
    paths = [scan_file(f"file{i}.png") for i in range(3)]
    decoder.decode_image_path.side_effect = lambda path: [path.name.encode()]
    assert scan_qr_payloads(paths) == [path.name.encode() for path in paths]

    monkeypatch.setattr(scan, "MAX_SCAN_INPUT_FILES", 2)
    with pytest.raises(QrScanError, match="MAX_SCAN_INPUT_FILES"):
        scan._iter_scan_files(tmp_path)


def test_rejects_oversized_scan_before_decoding(scan_file, decoder, monkeypatch) -> None:
    path = scan_file("large.png", b"xx")
    monkeypatch.setattr(scan, "MAX_SCAN_INPUT_BYTES", 1)
    with pytest.raises(QrScanError, match="MAX_SCAN_INPUT_BYTES"):
        scan_qr_payloads([path])
    decoder.decode_image_path.assert_not_called()


def test_rejects_too_many_decoded_payloads(scan_file, decoder, monkeypatch) -> None:
    path = scan_file("scan.png", b"png-ish")
    decoder.decode_image_path.return_value = [b"one", b"two"]
    monkeypatch.setattr(scan, "MAX_SCAN_QR_PAYLOADS", 1)
    with pytest.raises(QrScanError, match="MAX_SCAN_QR_PAYLOADS"):
        scan_qr_payloads([path])


def test_directory_import_ignores_staging_but_allows_explicit_files(
    tmp_path, scan_file, decoder, monkeypatch
) -> None:
    scan_file("extensions/01/root.pdf", PDF)
    scan_file(".staging-user-document.pdf", PDF)
    staged = create_sibling_staging_dir(tmp_path / "rebuilt")
    partial = scan_file(staged / "partial.pdf", PDF)
    scan_file(staged / "nested/page.png", PNG)
    pdf = mock.Mock(side_effect=lambda path, _decoder: [path.name.encode()])
    monkeypatch.setattr(scan, "_scan_pdf", pdf)

    assert sorted(scan_qr_payloads([tmp_path])) == [b".staging-user-document.pdf", b"root.pdf"]
    assert mock.call(partial, decoder) not in pdf.call_args_list
    assert scan._iter_scan_files(staged) == []
    assert scan._iter_scan_files(staged / "nested") == []
    assert scan_qr_payloads([partial]) == [b"partial.pdf"]


def test_blank_carriers_are_skipped_only_in_directory_scans(
    tmp_path, scan_file, decoder, monkeypatch
) -> None:
    root = scan_file("qr_document.pdf", PDF)
    scan_file("extensions/01/qr_document-01-deadbeefcafebabe.pdf", PDF)
    loose = scan_file("wallet-extension-one.pdf", PDF)
    monkeypatch.setattr(scan, "_scan_pdf", lambda path, _decoder: [b"root"] if path == root else [])
    assert scan_qr_payloads([tmp_path]) == [b"root"]
    with pytest.raises(QrScanError, match="explicit scan input contains no QR codes"):
        scan_qr_payloads([root, loose])


def test_explicit_image_must_contain_readable_codes(scan_file, decoder) -> None:
    path = scan_file("test.png", b"fake-png-content")
    with pytest.raises(scan.NoQrPayloadsError, match="no QR codes"):
        scan_qr_payloads([path])
    decoder.decode_image_path.return_value = [b"decoded-payload"]
    assert scan_qr_payloads([path]) == [b"decoded-payload"]
    decoder.decode_image_path.side_effect = OSError("bad image")
    with pytest.raises(QrScanError, match="failed to read image"):
        scan_qr_payloads([path])


def test_content_overrides_wrong_or_missing_extension(scan_file, decoder, monkeypatch) -> None:
    pdf = mock.Mock(side_effect=lambda path, _decoder: [b"pdf-" + path.name.encode()])
    monkeypatch.setattr(scan, "_scan_pdf", pdf)
    decoder.decode_image_path.side_effect = lambda path: [path.name.encode()]

    images = [scan_file("camera-export.pdf", PNG), scan_file("camera-export", PNG)]
    assert scan_qr_payloads(images) == [b"camera-export.pdf", b"camera-export"]
    pdf.assert_not_called()

    documents = [scan_file("paper-scan.png", PDF), scan_file("paper-scan", PDF)]
    assert scan_qr_payloads(documents) == [b"pdf-paper-scan.png", b"pdf-paper-scan"]


def test_rejects_unsupported_type(scan_file, decoder) -> None:
    with pytest.raises(QrScanError, match="unsupported scan file content"):
        scan_qr_payloads([scan_file("note.txt", b"x")])


@pytest.fixture
def pdf_reader(monkeypatch):
    reader = SimpleNamespace(
        pages=[
            SimpleNamespace(images=[SimpleNamespace(data=b"a"), SimpleNamespace(data=b"b")]),
            SimpleNamespace(images=[SimpleNamespace(data=b"c")]),
        ]
    )
    monkeypatch.setitem(sys.modules, "pypdf", SimpleNamespace(PdfReader=lambda path: reader))
    return reader


def test_scan_pdf_decodes_images_and_skips_errors(pdf_reader, decoder) -> None:
    decoder.decode_image_bytes.side_effect = [[b"a-ok"], OSError("bad"), [b"c-ok"]]
    assert scan._scan_pdf(Path("dummy.pdf"), decoder) == [b"a-ok", b"c-ok"]
    assert decoder.decode_image_bytes.call_args_list == [
        mock.call(b"a"),
        mock.call(b"b"),
        mock.call(b"c"),
    ]


def test_scan_pdf_enforces_page_image_and_embedded_byte_limits(pdf_reader, decoder) -> None:
    for limit, maximum in (
        ("MAX_SCAN_PDF_PAGES", 1),
        ("MAX_SCAN_PDF_IMAGES", 2),
        ("MAX_SCAN_PDF_IMAGE_BYTES", 0),
    ):
        with mock.patch.object(scan, limit, maximum), pytest.raises(QrScanError, match=limit):
            scan._scan_pdf(Path("dummy.pdf"), decoder)


def test_scan_pdf_missing_images_attribute(pdf_reader, decoder) -> None:
    pdf_reader.pages = [object()]
    with pytest.raises(QrScanError, match="missing page.images support"):
        scan._scan_pdf(Path("dummy.pdf"), decoder)


def test_optional_import_treats_broken_dependency_as_unavailable(subtests) -> None:
    for exc in (ImportError("broken import"), OSError("broken shared library")):
        with subtests.test(error=type(exc).__name__):
            with mock.patch.object(scan.importlib, "import_module", side_effect=exc):
                assert scan._optional_import("PIL.Image") is None


def test_decoder_accepts_bytes_raw_bytes_and_text(monkeypatch) -> None:
    qr_code = object()

    def read(_image, *, formats):
        assert formats is qr_code
        return [
            SimpleNamespace(bytes=b"\x01"),
            SimpleNamespace(raw_bytes=b"\x02"),
            SimpleNamespace(text="hello"),
        ]

    zxing = SimpleNamespace(read_barcodes=read, BarcodeFormat=SimpleNamespace(QRCode=qr_code))
    image = SimpleNamespace(open=lambda path: nullcontext(object()))
    monkeypatch.setitem(sys.modules, "zxingcpp", zxing)
    monkeypatch.setitem(sys.modules, "PIL.Image", image)
    decoder = scan._load_decoder()
    expected = [b"\x01", b"\x02", b"hello"]
    assert decoder.decode_image_bytes(b"data") == expected
    assert decoder.decode_image_path(Path("fake.png")) == expected


def test_decoder_rejects_missing_pillow_lazily(monkeypatch) -> None:
    monkeypatch.setattr(scan, "pil_image", None)
    monkeypatch.setitem(sys.modules, "PIL.Image", None)
    with pytest.raises(QrScanError, match="Pillow is required"):
        scan._load_decoder()
