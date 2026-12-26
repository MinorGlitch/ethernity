"""While files are scanned, whoever listens is told of each one before and after it is read."""

from __future__ import annotations

from pathlib import Path
from threading import Barrier, Thread
from typing import Any
from unittest.mock import Mock

import pytest

from ethernity.core.execution_control import OperationCancelled
from ethernity.encoding.framing import DOC_ID_LEN, VERSION, Frame, FrameType, encode_frame
from ethernity.qr import scan as qr_scan
from ethernity.qr.scan import NoQrPayloadsError, QrDecoder, QrScanError
from ethernity.workflows.recovery.frame_inputs import (
    NoQrFramesError,
    frames_from_scan,
    scan_listener,
)
from ethernity.workflows.shared.events import event_session

PNG = b"\x89PNG\r\n\x1a\n"
PATIENCE = 30


def code(index: int, total: int = 3) -> Frame:
    return Frame(VERSION, FrameType.MAIN_DOCUMENT, b"\x11" * DOC_ID_LEN, index, total, b"part")


class Photos:
    """Photos in a folder, and the codes that the decoder finds in each."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self._codes: dict[Path, list[bytes]] = {}

    def add(self, name: str, *codes: Frame | bytes) -> Path:
        path = self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(PNG)
        self._codes[path] = [
            encode_frame(found) if isinstance(found, Frame) else found for found in codes
        ]
        return path

    def add_broken(self, name: str) -> Path:
        path = self.add(name)
        del self._codes[path]
        return path

    def read(self, path: Path) -> list[bytes]:
        if path not in self._codes:
            raise QrScanError(f"broken photo: {path}")
        return self._codes[path]


@pytest.fixture
def photos(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Photos:
    made = Photos(tmp_path.resolve())
    decoder = QrDecoder("made up", decode_image_path=made.read, decode_image_bytes=lambda _: [])
    monkeypatch.setattr(qr_scan, "_load_decoder", lambda: decoder)
    return made


class Heard:
    """What was told, in order: each file with "started", "failed" or what was read from it."""

    def __init__(self) -> None:
        self.told: list[tuple[Path, Any]] = []

    def started(self, path: Path) -> None:
        self.told.append((path, "started"))

    def scanned(self, path: Path, found: Any) -> None:
        self.told.append((path, found))

    def failed(self, path: Path) -> None:
        self.told.append((path, "failed"))

    def refused(self, path: Path) -> None:
        self.told.append((path, "refused"))


class Events:
    """What a run would print or draw while it scans."""

    def __init__(self) -> None:
        self.seen: list[tuple[str, dict[str, Any]]] = []

    def emit(self, event_type: str, **payload: Any) -> None:
        self.seen.append((event_type, payload))


# The scan


def test_each_file_is_told_before_it_is_scanned_and_with_its_codes_after(photos: Photos) -> None:
    second, first = photos.add("b.png", b"two", b"three"), photos.add("a.png", b"one")
    heard = Heard()

    qr_scan.scan_qr_payloads_with_sources([second, first], listener=heard)

    assert heard.told == [
        (second, "started"),
        (second, [b"two", b"three"]),
        (first, "started"),
        (first, [b"one"]),
    ]


def test_the_files_of_a_folder_are_told_one_by_one_also_those_without_codes(
    photos: Photos,
) -> None:
    blank = photos.add("album/a-blank.png")
    page = photos.add("album/b.png", b"one")
    deeper = photos.add("album/more/c.png", b"two")
    heard = Heard()

    qr_scan.scan_qr_payloads_with_sources([photos.folder / "album"], listener=heard)

    assert heard.told == [
        (blank, "started"),
        (blank, []),
        (page, "started"),
        (page, [b"one"]),
        (deeper, "started"),
        (deeper, [b"two"]),
    ]


def test_a_file_is_told_before_the_next_one_is_scanned(
    photos: Photos, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = [photos.add("a.png", b"one"), photos.add("b.png", b"two")]
    heard = Heard()
    read = qr_scan._scan_one_path

    def scan(path: Path, decoder: QrDecoder) -> list[bytes]:
        heard.told.append((path, "is scanned"))
        return read(path, decoder)

    monkeypatch.setattr(qr_scan, "_scan_one_path", scan)

    qr_scan.scan_qr_payloads_with_sources(files, listener=heard)

    first, second = files
    assert heard.told == [
        (first, "started"),
        (first, "is scanned"),
        (first, [b"one"]),
        (second, "started"),
        (second, "is scanned"),
        (second, [b"two"]),
    ]


def test_files_scanned_in_a_process_of_their_own_are_told_too(
    photos: Photos, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = photos.add("a.png", b"one")
    decoder = QrDecoder("zxingcpp", photos.read, lambda _: [])
    monkeypatch.setattr(qr_scan, "_load_decoder", lambda: decoder)
    monkeypatch.setattr(
        qr_scan, "_scan_one_path_disposable", lambda path, *, wall_seconds: photos.read(path)
    )
    heard = Heard()

    qr_scan.scan_qr_payloads_with_sources([page], listener=heard)

    assert heard.told == [(page, "started"), (page, [b"one"])]


def test_listening_changes_nothing_about_what_a_scan_finds(photos: Photos) -> None:
    photos.add("album/a.png", b"one", b"two")
    photos.add("album/b.png")
    files = [photos.folder / "album", photos.add("c.png", b"three")]
    alone: list[int] = []
    listened: list[int] = []

    found = qr_scan.scan_qr_payloads_with_sources(files, on_progress=alone.append)
    told = qr_scan.scan_qr_payloads_with_sources(
        files, on_progress=listened.append, listener=Heard()
    )

    assert told == found
    assert [payload.data for payload in found] == [b"one", b"two", b"three"]
    assert listened == alone == [0, 1, 2, 3]


def test_a_chosen_file_without_codes_is_told_and_then_refused(photos: Photos) -> None:
    blank, after = photos.add("blank.png"), photos.add("page.png", b"one")
    heard = Heard()

    with pytest.raises(NoQrPayloadsError, match="contains no QR codes"):
        qr_scan.scan_qr_payloads_with_sources([blank, after], listener=heard)

    assert heard.told == [(blank, "started"), (blank, []), (blank, "refused")]


def test_a_file_that_can_not_be_scanned_is_told_and_raises_the_same_error(photos: Photos) -> None:
    page, broken = photos.add("a.png", b"one"), photos.add_broken("b.png")
    never = photos.add("c.png", b"two")
    files = [page, broken, never]
    heard = Heard()

    with pytest.raises(QrScanError) as alone:
        qr_scan.scan_qr_payloads_with_sources(files)
    with pytest.raises(QrScanError) as listened:
        qr_scan.scan_qr_payloads_with_sources(files, listener=heard)

    assert heard.told == [
        (page, "started"),
        (page, [b"one"]),
        (broken, "started"),
        (broken, "failed"),
    ]
    assert type(listened.value) is type(alone.value)
    assert str(listened.value) == str(alone.value) == f"broken photo: {broken}"


def test_a_scan_that_is_cancelled_is_not_told_as_a_broken_file(
    photos: Photos, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = photos.add("a.png", b"one")
    monkeypatch.setattr(qr_scan, "_scan_one_path", Mock(side_effect=OperationCancelled))
    heard = Heard()

    with pytest.raises(OperationCancelled):
        qr_scan.scan_qr_payloads_with_sources([page], listener=heard)

    assert heard.told == [(page, "started")]


# Who listens to the recovery inputs


def test_a_listener_hears_each_file_with_its_codes(photos: Photos) -> None:
    first, second = photos.add("a.png", code(0), code(1)), photos.add("b.png", code(2))
    heard = Heard()

    with scan_listener(heard):
        frames = frames_from_scan([str(first), str(second)])

    assert heard.told == [
        (first, "started"),
        (first, (code(0), code(1))),
        (second, "started"),
        (second, (code(2),)),
    ]
    assert frames == [code(0), code(1), code(2)]


def test_a_code_of_something_else_is_not_told(photos: Photos) -> None:
    page = photos.add("album/a.png", b"https://example.org", code(0))
    other = photos.add("album/b.png", b"a parking ticket")
    heard = Heard()

    with scan_listener(heard):
        frames_from_scan([str(photos.folder / "album")])

    assert heard.told == [(page, "started"), (page, (code(0),)), (other, "started"), (other, ())]


def test_a_listener_has_heard_what_was_read_when_the_scan_is_refused(photos: Photos) -> None:
    page, blank = photos.add("a.png", code(0)), photos.add("b.png")
    heard = Heard()

    with scan_listener(heard), pytest.raises(NoQrFramesError, match="contains no QR codes"):
        frames_from_scan([str(page), str(blank)])

    assert heard.told == [
        (page, "started"),
        (page, (code(0),)),
        (blank, "started"),
        (blank, ()),
        (blank, "refused"),
    ]


@pytest.mark.parametrize("codes", [[b"a parking ticket"], [code(1), b"a parking ticket"]])
def test_a_chosen_file_with_a_code_of_something_else_is_told_as_refused(
    photos: Photos, codes: list[Frame | bytes]
) -> None:
    page, ticket, last = (
        photos.add("a.png", code(0)),
        photos.add("b.png", *codes),
        photos.add("c.png", code(2)),
    )
    files = [str(file) for file in (page, ticket, last)]
    heard = Heard()

    with pytest.raises(ValueError) as alone:
        frames_from_scan(files)
    with scan_listener(heard), pytest.raises(ValueError) as listened:
        frames_from_scan(files)

    assert heard.told[-1] == (ticket, "refused")
    assert [path for path, what in heard.told if what == "refused"] == [ticket]
    assert (type(listened.value), str(listened.value)) == (type(alone.value), str(alone.value))


def test_without_a_listener_the_scan_is_called_as_it_was_before_there_were_any(
    photos: Photos, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = photos.add("a.png", code(0))
    scan = Mock(wraps=qr_scan.scan_qr_payloads_with_sources)
    monkeypatch.setattr(
        "ethernity.workflows.recovery.frame_inputs.scan_qr_payloads_with_sources", scan
    )

    frames_from_scan([str(page)])
    with scan_listener(Heard()):
        frames_from_scan([str(page)])

    alone, listened = (set(call.kwargs) for call in scan.call_args_list)
    assert alone == {"on_progress"}
    assert listened == {"on_progress", "listener"}


def test_a_broken_file_of_a_backup_is_told_and_raises_the_same_error(photos: Photos) -> None:
    broken = photos.add_broken("b.png")
    heard = Heard()

    with pytest.raises(ValueError) as alone:
        frames_from_scan([str(broken)])
    with scan_listener(heard), pytest.raises(ValueError) as listened:
        frames_from_scan([str(broken)])

    assert heard.told == [(broken, "started"), (broken, "failed")]
    assert type(listened.value) is type(alone.value) is ValueError
    assert str(listened.value) == str(alone.value) == f"scan failed: broken photo: {broken}"


@pytest.mark.parametrize("listens", [False, True])
def test_a_run_reports_the_same_progress_whether_or_not_somebody_listens(
    photos: Photos, listens: bool
) -> None:
    files = [str(photos.add("a.png", code(0))), str(photos.add("b.png", code(1)))]
    events = Events()

    with event_session(events):
        if listens:
            with scan_listener(Heard()):
                frames_from_scan(files)
        else:
            frames_from_scan(files)

    assert [name for name, _ in events.seen] == ["phase", "progress", "progress", "progress"]
    assert events.seen[0][1] == {"id": "scan", "label": "Scanning backup documents"}
    assert [
        (payload["phase"], payload["current"], payload["unit"]) for _, payload in events.seen[1:]
    ] == [("scan", done, "documents") for done in range(3)]


def test_nobody_listens_any_more_after_the_block(photos: Photos) -> None:
    page = str(photos.add("a.png", code(0)))
    heard = Heard()

    with scan_listener(heard):
        pass
    frames_from_scan([page])

    assert not heard.told


def test_nobody_listens_any_more_after_an_error_in_the_block(photos: Photos) -> None:
    page, broken = str(photos.add("a.png", code(0))), str(photos.add_broken("b.png"))
    heard = Heard()

    with pytest.raises(ValueError, match="scan failed: broken photo"), scan_listener(heard):
        frames_from_scan([broken])
    before = list(heard.told)
    frames_from_scan([page])

    assert before == [(Path(broken), "started"), (Path(broken), "failed")]
    assert heard.told == before


def test_the_outer_listener_hears_again_after_an_inner_one(photos: Photos) -> None:
    first, second, third = (photos.add(f"{name}.png", code(0)) for name in "abc")
    outer, inner = Heard(), Heard()

    with scan_listener(outer):
        frames_from_scan([str(first)])
        with scan_listener(inner):
            frames_from_scan([str(second)])
        frames_from_scan([str(third)])

    assert [path for path, _ in inner.told] == [second, second]
    assert [path for path, _ in outer.told] == [first, first, third, third]


def test_two_readings_at_once_each_hear_only_their_own_files(photos: Photos) -> None:
    pages = [photos.add("a.png", code(0)), photos.add("b.png", code(1))]
    heard = [Heard(), Heard()]
    both_listen = Barrier(2, timeout=PATIENCE)

    def read(page: Path, listener: Heard) -> None:
        with scan_listener(listener):
            both_listen.wait()
            frames_from_scan([str(page)])
            both_listen.wait()

    threads = [Thread(target=read, args=pair) for pair in zip(pages, heard, strict=True)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(PATIENCE)

    assert [[path for path, _ in listener.told] for listener in heard] == [
        [page, page] for page in pages
    ]
