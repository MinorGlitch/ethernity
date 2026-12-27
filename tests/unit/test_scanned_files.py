"""What is scanned from a file is kept while the file stays the same, and only when it went well."""

from __future__ import annotations

import os
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock

import pytest

from ethernity.encoding.framing import encode_frame
from ethernity.qr.scan import NoQrPayloadsError, QrScanError, scan_qr_payloads_with_sources
from ethernity.workflows.recovery import frame_inputs, scanned_files
from ethernity.workflows.recovery.scanned_files import ScannedFiles
from ethernity.workflows.recovery.session import RecoverySession
from ethernity.workflows.shared.requests import RecoveryRequest
from tests.support.counted_scans import CountedScans, count_scans, write_picture
from tests.unit.small_backups import small_backup, write_scans


@pytest.fixture
def scans(monkeypatch: pytest.MonkeyPatch) -> CountedScans:
    return count_scans(monkeypatch)


@pytest.fixture
def page(tmp_path: Path) -> Path:
    return write_picture(tmp_path / "album" / "page.png", b"first")


@pytest.fixture
def kept() -> ScannedFiles:
    return ScannedFiles()


@pytest.fixture
def version(monkeypatch: pytest.MonkeyPatch) -> Mock:
    """Says the version of every file, in place of the disk."""

    version = Mock(return_value="1")
    monkeypatch.setattr(scanned_files, "source_files_version", version)
    return version


def rewrite(page: Path, *codes: bytes) -> None:
    """Another picture takes the place of this one."""

    write_picture(page.with_name("new.png"), *codes).replace(page)


def codes_of(path: Path, kept: ScannedFiles) -> list[bytes]:
    return [found.data for found in scan_qr_payloads_with_sources([path], store=kept)]


# What is kept


def test_a_file_that_stays_the_same_is_scanned_once(
    page: Path, kept: ScannedFiles, scans: CountedScans
) -> None:
    assert [codes_of(page, kept), codes_of(page, kept)] == [[b"first"], [b"first"]]
    assert codes_of(page.parent, kept) == [b"first"]
    assert scans.counts == {"page.png": 1}


def test_nothing_that_is_kept_is_used_for_another_version_of_the_file(
    page: Path, kept: ScannedFiles, scans: CountedScans
) -> None:
    codes_of(page, kept)
    rewrite(page, b"second")

    assert codes_of(page, kept) == [b"second"]
    assert scans.counts == {"page.png": 2}


def test_a_newer_time_alone_makes_another_version(
    page: Path, kept: ScannedFiles, scans: CountedScans
) -> None:
    codes_of(page, kept)
    os.utime(page, (1, 1))
    codes_of(page, kept)

    assert scans.counts == {"page.png": 2}


def test_a_file_that_changes_during_its_scan_is_not_kept(
    page: Path, kept: ScannedFiles, scans: CountedScans
) -> None:
    scans.after_the_next(page, lambda: rewrite(page, b"second"))

    assert [codes_of(page, kept), codes_of(page, kept)] == [[b"first"], [b"second"]]
    assert scans.counts == {"page.png": 2}


def test_what_was_scanned_during_a_change_is_not_kept_for_the_version_before(
    page: Path, kept: ScannedFiles, version: Mock
) -> None:
    version.side_effect = ["1", "2"]
    assert kept.payloads_of(page, lambda: [b"first"]) == [b"first"]
    version.side_effect = None

    assert kept.payloads_of(page, lambda: [b"scanned"]) == [b"scanned"]


def test_a_scan_that_failed_is_not_kept(
    tmp_path: Path, kept: ScannedFiles, scans: CountedScans
) -> None:
    broken = tmp_path / "broken.png"
    broken.write_bytes(b"no picture")

    for _ in range(2):
        with pytest.raises(QrScanError, match="failed to read image"):
            codes_of(broken, kept)

    assert scans.counts == {"broken.png": 2}


def test_a_scan_that_failed_leaves_nothing_of_the_version_before(
    page: Path, kept: ScannedFiles, version: Mock
) -> None:
    kept.payloads_of(page, lambda: [b"first"])
    version.return_value = "2"
    with pytest.raises(QrScanError):
        kept.payloads_of(page, Mock(side_effect=QrScanError("failed")))
    version.return_value = "1"

    assert kept.payloads_of(page, lambda: [b"scanned"]) == [b"scanned"]


def test_whoever_gets_the_payloads_can_change_the_list(page: Path, kept: ScannedFiles) -> None:
    for _ in range(3):
        payloads = kept.payloads_of(page, lambda: [b"first"])
        assert payloads == [b"first"]
        payloads.clear()


def test_a_file_that_has_no_version_is_scanned_each_time(
    page: Path, kept: ScannedFiles, version: Mock
) -> None:
    """Asking for the version never makes a scan fail that would have gone well."""

    version.side_effect = PermissionError
    scan = Mock(return_value=[b"first"])

    assert [kept.payloads_of(page, scan) for _ in range(2)] == [[b"first"], [b"first"]]
    assert scan.call_count == 2


def test_nothing_is_kept_of_a_file_that_is_only_there_during_its_scan(
    page: Path, kept: ScannedFiles
) -> None:
    """As on a network disk that comes and goes. Every file that is gone looks the same."""

    page.unlink()

    def scan(code: bytes) -> list[bytes]:
        write_picture(page, code)
        page.unlink()
        return [code]

    assert kept.payloads_of(page, lambda: scan(b"first")) == [b"first"]
    assert kept.payloads_of(page, lambda: scan(b"second")) == [b"second"]


# Files that are refused


def test_a_file_that_is_refused_for_having_no_codes_is_not_kept(
    tmp_path: Path, kept: ScannedFiles, scans: CountedScans
) -> None:
    blank = write_picture(tmp_path / "blank.png")

    for _ in range(2):
        with pytest.raises(NoQrPayloadsError, match="explicit scan input contains no QR codes"):
            codes_of(blank, kept)

    assert scans.counts == {"blank.png": 2}


def test_a_file_without_codes_is_kept_in_a_folder_and_still_refused_on_its_own(
    page: Path, kept: ScannedFiles, scans: CountedScans
) -> None:
    blank = write_picture(page.with_name("blank.png"))

    assert [codes_of(page.parent, kept) for _ in range(2)] == [[b"first"]] * 2
    assert scans.counts == {"blank.png": 1, "page.png": 1}
    with pytest.raises(NoQrPayloadsError, match="explicit scan input contains no QR codes"):
        codes_of(blank, kept)


def test_a_file_with_a_wrong_code_is_refused_on_its_own_and_not_kept(
    tmp_path: Path, kept: ScannedFiles, scans: CountedScans
) -> None:
    folder = tmp_path / "album"
    write_picture(folder / "page.png", encode_frame(small_backup().signed[0]))
    foreign = write_picture(folder / "foreign.png", b"https://example.org")

    with frame_inputs.scan_store(kept):
        assert len(frame_inputs.frames_from_scan([str(folder)])) == 1
        for _ in range(2):
            with pytest.raises(ValueError, match="explicit scan input yielded invalid QR payload"):
                frame_inputs.frames_from_scan([str(foreign)])

    # It is kept after the folder. The first refusal drops it.
    assert scans.counts == {"page.png": 1, "foreign.png": 2}


def test_a_recovery_kit_is_kept_beside_pages_and_not_when_it_is_refused_on_its_own(
    tmp_path: Path, kept: ScannedFiles, scans: CountedScans
) -> None:
    page = write_picture(tmp_path / "page.png", encode_frame(small_backup().signed[0]))
    kit = write_picture(
        tmp_path / "kit.png", b"<script>(globalThis._k||(globalThis._k=[])).push(1)"
    )

    with frame_inputs.scan_store(kept):
        for _ in range(2):
            assert len(frame_inputs.frames_from_scan([str(page), str(kit)])) == 1
        assert scans.counts == {"page.png": 1, "kit.png": 1}
        for _ in range(2):
            with pytest.raises(frame_inputs.NoQrFramesError, match="no QR payloads found"):
                frame_inputs.frames_from_scan([str(kit)])

    # The first refusal drops it.
    assert scans.counts == {"page.png": 1, "kit.png": 2}


@pytest.mark.skipif(os.name == "nt", reason="links need a right of their own there")
def test_a_link_is_refused_although_its_file_is_kept(
    page: Path, kept: ScannedFiles, scans: CountedScans
) -> None:
    codes_of(page, kept)
    moved = page.rename(page.parent.parent / "moved.png")
    page.symlink_to(moved)

    for path in (page, page.parent):
        with pytest.raises(QrScanError, match="must not be a symlink"):
            codes_of(path, kept)
    assert scans.counts == {"page.png": 1}


# How long it is kept


def test_only_the_files_that_are_still_used_are_kept(
    page: Path, tmp_path: Path, kept: ScannedFiles, scans: CountedScans
) -> None:
    single, unused = (write_picture(tmp_path / f"{name}.png", b"one") for name in ("a", "b"))
    paths = [page, single, unused]
    scan_qr_payloads_with_sources(paths, store=kept)

    kept.keep_only([page.parent, single])
    scan_qr_payloads_with_sources(paths, store=kept)

    assert scans.counts == {"page.png": 1, "a.png": 1, "b.png": 2}


def test_nothing_is_kept_of_a_file_that_is_gone(page: Path, kept: ScannedFiles) -> None:
    """It comes back with the same version when its folder does."""

    kept.payloads_of(page, lambda: [b"first"])
    away = page.parent.rename(page.parent.with_name("away"))
    kept.keep_only([page.parent])
    away.rename(page.parent)

    assert kept.payloads_of(page, lambda: [b"scanned"]) == [b"scanned"]


def test_the_files_that_are_still_used_are_kept_without_a_look_at_the_disk(
    page: Path, tmp_path: Path, kept: ScannedFiles, monkeypatch: pytest.MonkeyPatch
) -> None:
    unused = write_picture(tmp_path / "unused.png", b"one")
    for path in (page, unused):
        kept.payloads_of(path, lambda: [b"first"])

    with monkeypatch.context() as patch:
        patch.setattr(Path, "stat", lambda *_args, **_options: pytest.fail("It asked the disk"))
        kept.keep_only([page.parent], look_at_disk=False)

    assert kept.payloads_of(page, lambda: [b"again"]) == [b"first"]
    assert kept.payloads_of(unused, lambda: [b"again"]) == [b"again"]


def test_a_changed_file_that_was_kept_without_a_look_is_scanned_when_it_is_asked_for(
    page: Path, kept: ScannedFiles
) -> None:
    kept.payloads_of(page, lambda: [b"first"])
    page.write_bytes(b"something else")

    kept.keep_only([page.parent], look_at_disk=False)

    assert kept.payloads_of(page, lambda: [b"again"]) == [b"again"]


def test_a_store_that_was_closed_gives_nothing_and_keeps_nothing(
    page: Path, kept: ScannedFiles, scans: CountedScans
) -> None:
    codes_of(page, kept)
    copied = deepcopy(kept)

    kept.close()

    assert [codes_of(page, copied) for _ in range(2)] == [[b"first"], [b"first"]]
    assert scans.counts == {"page.png": 3}


def test_a_scan_that_ends_after_the_store_was_closed_is_not_kept(
    page: Path, kept: ScannedFiles, scans: CountedScans
) -> None:
    scans.after_the_next(page, kept.close)

    assert [codes_of(page, kept), codes_of(page, kept)] == [[b"first"], [b"first"]]
    assert scans.counts == {"page.png": 2}


# Who gets a store


def test_a_scan_is_only_given_a_store_when_there_is_one(
    page: Path, kept: ScannedFiles, monkeypatch: pytest.MonkeyPatch
) -> None:
    scan = Mock(return_value=[])
    monkeypatch.setattr(frame_inputs, "scan_qr_payloads_with_sources", scan)

    def given() -> set[str]:
        with pytest.raises(frame_inputs.NoQrFramesError):
            frame_inputs.frames_from_scan([str(page)])
        return set(scan.call_args.kwargs)

    assert given() == {"on_progress"}
    with frame_inputs.scan_store(kept):
        assert given() == {"on_progress", "store"}
        with frame_inputs.scan_store(None):
            assert given() == {"on_progress"}
    assert given() == {"on_progress"}


def test_a_session_only_uses_the_store_that_it_was_given(
    tmp_path: Path, kept: ScannedFiles, scans: CountedScans
) -> None:
    folder = write_scans(tmp_path / "will", page=small_backup().signed)
    request = RecoveryRequest(scan_paths=(folder,))
    first, second = RecoverySession(scans=kept), RecoverySession(scans=kept)

    assert first.load_source(request) == second.load_source(request)
    assert set(scans.counts.values()) == {1}
    with frame_inputs.scan_store(kept):
        assert RecoverySession().load_source(request) == first.load_source(request)
    assert set(scans.counts.values()) == {2}


def test_the_store_of_a_session_is_not_shown_and_does_not_make_it_another_one(
    kept: ScannedFiles,
) -> None:
    session = RecoverySession(scans=kept)

    assert session == RecoverySession()
    assert repr(session) == "RecoverySession()"
    assert deepcopy(session).scans is kept
