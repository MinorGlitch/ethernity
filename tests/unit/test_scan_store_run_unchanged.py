"""What ``ethernity run`` reports while it reads pages and shards, and the errors it ends with.

A command reads with a ``RecoverySession`` of its own, as these tests do. They hold every event,
notice, order and message as it is. Only an opened backup of the app may scan a file less often,
so none of this may change for a command. Do not adapt a test here to make it pass.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.encoding.framing import Frame, encode_frame
from ethernity.qr import scan as qr_scan
from ethernity.tasks.replace_recovery_docs import ReplaceRecoveryDocsTaskState
from ethernity.workflows.recovery.frame_inputs import NoQrFramesError, frames_from_scan
from ethernity.workflows.recovery.session import RecoverySession
from ethernity.workflows.shared.events import event_session
from ethernity.workflows.shared.requests import RecoveryRequest
from tests.support.counted_scans import CountedScans, count_scans, write_pdf, write_picture
from tests.unit.small_backups import (
    PASSPHRASE,
    SmallBackup,
    small_backup,
    write_codes,
    write_scans,
)

FOREIGN = "https://example.org"
KIT = "<script>(globalThis._k||(globalThis._k=[])).push(1)</script>"
CHECK_THE_PATH = "Check the scan path and try again."
NO_PAYLOAD = (
    "That doesn't look like a QR payload. Paste one payload per line, or switch to recovery text."
)
NO_SHARD_PAYLOAD = (
    "That doesn't look like a shard QR payload. "
    "Paste one payload per line, or switch to shard recovery text."
)
NO_SHARDS = (
    "scan input did not contain shard QR payloads; provide shard documents, shard payload files, "
    "or shard recovery text. Try scanning shard images or provide shard recovery text."
)

Event = tuple[str, dict[str, Any]]


@dataclass
class Events:
    """Every event of a command, in order. ``when`` is done as soon as that phase begins."""

    seen: list[Event] = field(default_factory=list)
    when: dict[str, Callable[[], object]] = field(default_factory=dict)

    def emit(self, event_type: str, **payload: Any) -> None:
        self.seen.append((event_type, payload))
        if event_type == "phase":
            self.when.pop(payload["id"], lambda: None)()

    @property
    def warnings(self) -> list[dict[str, Any]]:
        return [payload for name, payload in self.seen if name == "warning"]


def phase(name: str, label: str) -> Event:
    return "phase", {"id": name, "label": label}


def scan_of(files: int) -> list[Event]:
    """The events of one scan of so many files, from its phase to the last count."""

    counts: list[Event] = [
        (
            "progress",
            {
                "phase": "scan",
                "current": done,
                "total": None,
                "unit": "documents",
                "label": None,
                "details": {},
            },
        )
        for done in range(files + 1)
    ]
    return [phase("scan", "Scanning backup documents"), *counts]


SOURCE = phase("source", "Reading backup documents")
AUTHENTICATION = phase("authentication", "Reading authentication inputs")
UNLOCK = phase("unlock", "Reading recovery sheets")


def ignored(count: int) -> dict[str, Any]:
    return {
        "code": "WARNING",
        "message": f"ignored {count} non-shard QR payload(s) while reading shard input",
        "details": {"ignored_frames": count},
    }


@pytest.fixture
def scans(monkeypatch: pytest.MonkeyPatch) -> CountedScans:
    return count_scans(monkeypatch)


@pytest.fixture
def events() -> Events:
    return Events()


@pytest.fixture(scope="module")
def small() -> SmallBackup:
    return small_backup()


@pytest.fixture(scope="module")
def shards(small: SmallBackup) -> tuple[Frame, ...]:
    return small.sheets()


@pytest.fixture
def pages(small: SmallBackup, tmp_path: Path) -> Path:
    """A folder with a picture for each of the 4 codes."""

    return write_scans(tmp_path / "pages", page=small.signed)


@pytest.fixture
def shard_files(shards: tuple[Frame, ...], tmp_path: Path) -> list[Path]:
    folder = write_scans(tmp_path / "shards", shard=shards)
    return sorted(folder.iterdir())


@pytest.fixture
def foreign(tmp_path: Path) -> Path:
    return write_picture(tmp_path / "foreign.png", FOREIGN)


@pytest.fixture
def blank(tmp_path: Path) -> Path:
    return write_picture(tmp_path / "blank.png")


def message(request: RecoveryRequest) -> str:
    with pytest.raises(ValueError) as error:
        RecoverySession().load(request)
    return str(error.value)


# Events and notices


def test_pages_and_shards_are_reported_one_by_one_and_once(
    small: SmallBackup,
    shards: tuple[Frame, ...],
    pages: Path,
    shard_files: list[Path],
    events: Events,
    scans: CountedScans,
) -> None:
    request = RecoveryRequest(scan_paths=[pages], shard_scan_paths=shard_files)

    with event_session(events):
        loaded = RecoverySession().load(request)

    assert events.seen == [SOURCE, *scan_of(4), AUTHENTICATION, UNLOCK, *scan_of(3)]
    assert loaded.source.frames == small.signed
    assert loaded.shard_frames == shards
    assert loaded.source.input_label == "Backup PDF or images"
    assert loaded.source.input_detail == str(pages)
    assert len(scans.files) == 7


@pytest.mark.usefixtures("scans")
def test_the_phase_of_the_shards_comes_without_any_too(pages: Path, events: Events) -> None:
    with event_session(events):
        loaded = RecoverySession().load(RecoveryRequest(scan_paths=[pages]))

    assert events.seen == [SOURCE, *scan_of(4), AUTHENTICATION, UNLOCK]
    assert loaded.shard_frames == ()


@pytest.mark.usefixtures("scans")
def test_loading_only_the_source_does_not_begin_with_the_shards(
    small: SmallBackup, pages: Path, events: Events
) -> None:
    with event_session(events):
        source = RecoverySession().load_source(RecoveryRequest(scan_paths=[pages]))

    assert events.seen == [SOURCE, *scan_of(4), AUTHENTICATION]
    assert source.frames == small.signed


@pytest.mark.usefixtures("scans")
def test_other_codes_among_the_shards_make_one_notice_with_their_sum(
    small: SmallBackup, shards: tuple[Frame, ...], pages: Path, tmp_path: Path, events: Events
) -> None:
    page_codes = [encode_frame(frame) for frame in small.signed]
    one, two = (encode_frame(shard) for shard in shards[:2])
    first = write_pdf(tmp_path / "first.pdf", [one, page_codes[0]])
    second = write_picture(tmp_path / "second.png", two, *page_codes[1:3])
    request = RecoveryRequest(
        scan_paths=[pages], shard_scan_paths=[first, pages / "page-4.png", second]
    )

    with event_session(events):
        loaded = RecoverySession().load(request)

    # The third file has no shard at all. Among others that have one, it is no error.
    assert loaded.shard_frames == shards[:2]
    assert events.warnings == [ignored(4)]
    assert events.seen[-1] == ("warning", ignored(4))


def test_a_shard_among_the_pages_that_is_given_too_is_read_and_reported_twice(
    small: SmallBackup,
    shards: tuple[Frame, ...],
    tmp_path: Path,
    events: Events,
    scans: CountedScans,
) -> None:
    folder = write_scans(tmp_path / "all", page=small.signed, shard=shards[:1])
    request = RecoveryRequest(scan_paths=[folder], shard_scan_paths=[folder / "shard-1.png"])

    with event_session(events):
        loaded = RecoverySession().load(request)

    assert events.seen == [SOURCE, *scan_of(5), AUTHENTICATION, UNLOCK, *scan_of(1)]
    assert loaded.source.frames == (*small.signed, shards[0])
    assert loaded.shard_frames == shards[:1]
    assert scans.counts["shard-1.png"] == 2


def test_a_session_on_its_own_scans_every_shard_again_for_another_one(
    pages: Path, shard_files: list[Path], events: Events, scans: CountedScans
) -> None:
    session = RecoverySession()
    session.load(RecoveryRequest(scan_paths=[pages], shard_scan_paths=shard_files[:1]))

    with event_session(events):
        session.load(RecoveryRequest(scan_paths=[pages], shard_scan_paths=shard_files[:2]))

    assert events.seen == [UNLOCK, *scan_of(2)]
    assert (scans.counts["page-1.png"], scans.counts["shard-1.png"]) == (1, 2)


@pytest.mark.usefixtures("scans")
def test_signing_key_shards_begin_a_second_reading_of_shards(
    tmp_path: Path, events: Events
) -> None:
    sealed = small_backup(sealed=True)
    task = ReplaceRecoveryDocsTaskState(
        config_path=DEFAULT_CONFIG_PATH,
        source_paths=[write_scans(tmp_path / "sealed", page=sealed.signed)],
        passphrase=PASSPHRASE,
        signing_key_recovery_payload_files=[
            write_codes(tmp_path / "keys.txt", sealed.signing_sheets())
        ],
        allow_stale_head=True,
        output_dir=tmp_path / "made",
    )

    with event_session(events):
        task.execute()

    phases = [event for event in events.seen if event[0] == "phase"]
    scan = phase("scan", "Scanning backup documents")
    assert phases[1:6] == [SOURCE, scan, AUTHENTICATION, UNLOCK, UNLOCK]
    assert phases.count(UNLOCK) == 2


# The order of what was read


@pytest.mark.usefixtures("scans")
def test_shards_keep_the_order_in_which_they_were_given_also_twice(
    shards: tuple[Frame, ...], pages: Path, shard_files: list[Path], tmp_path: Path
) -> None:
    one, two, three = shards
    text = write_codes(tmp_path / "three.txt", [three])
    request = RecoveryRequest(
        scan_paths=[pages],
        shard_frames=[two],
        shard_payload_files=[text],
        shard_scan_paths=[shard_files[1], shard_files[0], shard_files[1]],
    )

    loaded = RecoverySession().load(request)

    assert loaded.shard_frames == (two, three, two, one, two)
    assert loaded.shard_payload_files == (str(text),)
    assert loaded.shard_scan == tuple(map(str, request.shard_scan_paths))


@pytest.mark.usefixtures("scans")
def test_files_keep_the_order_in_which_they_were_given_and_a_folder_goes_by_name(
    small: SmallBackup, pages: Path
) -> None:
    given = [pages / f"page-{number}.png" for number in (3, 1)]

    source = RecoverySession().load_source(RecoveryRequest(scan_paths=[*given, pages]))

    assert source.frames == (small.signed[2], small.signed[0], *small.signed)


# Errors


@pytest.mark.usefixtures("scans")
def test_a_folder_without_codes(tmp_path: Path, events: Events) -> None:
    write_picture(tmp_path / "album" / "a.png")
    write_picture(tmp_path / "album" / "b.png")

    with event_session(events), pytest.raises(NoQrFramesError) as error:
        RecoverySession().load(RecoveryRequest(scan_paths=[tmp_path / "album"]))

    assert str(error.value) == f"scan failed: no QR codes found in scan inputs. {CHECK_THE_PATH}"
    assert events.seen == [SOURCE, *scan_of(2)]


@pytest.mark.usefixtures("scans")
def test_a_page_file_without_codes_stops_the_scan_there(
    pages: Path, blank: Path, events: Events
) -> None:
    request = RecoveryRequest(scan_paths=[pages / "page-1.png", blank, pages / "page-2.png"])

    with event_session(events), pytest.raises(NoQrFramesError) as error:
        RecoverySession().load(request)

    assert str(error.value) == (
        f"scan failed: explicit scan input contains no QR codes: {blank}. {CHECK_THE_PATH}"
    )
    assert events.seen == [SOURCE, *scan_of(1)]


@pytest.mark.usefixtures("scans")
def test_a_shard_file_without_codes_stops_the_scan_there(
    pages: Path, shard_files: list[Path], blank: Path, events: Events
) -> None:
    request = RecoveryRequest(scan_paths=[pages], shard_scan_paths=[shard_files[0], blank])

    with event_session(events):
        said = message(request)

    assert said == (
        f"scan failed: explicit scan input contains no QR codes: {blank}. {CHECK_THE_PATH}"
    )
    assert events.seen == [SOURCE, *scan_of(4), AUTHENTICATION, UNLOCK, *scan_of(1)]


@pytest.mark.usefixtures("scans")
def test_a_page_file_with_a_code_of_something_else(
    pages: Path, foreign: Path, events: Events
) -> None:
    with event_session(events):
        assert message(RecoveryRequest(scan_paths=[pages, foreign])) == NO_PAYLOAD

    assert events.seen == [SOURCE, *scan_of(5)]


@pytest.mark.usefixtures("scans")
def test_a_shard_file_with_a_code_of_something_else(
    pages: Path, shard_files: list[Path], foreign: Path, events: Events
) -> None:
    request = RecoveryRequest(scan_paths=[pages], shard_scan_paths=[shard_files[0], foreign])

    with event_session(events):
        assert message(request) == NO_SHARD_PAYLOAD

    assert events.seen == [SOURCE, *scan_of(4), AUTHENTICATION, UNLOCK, *scan_of(2)]


@pytest.mark.usefixtures("scans")
def test_shard_files_of_which_none_has_a_shard(pages: Path, events: Events) -> None:
    request = RecoveryRequest(scan_paths=[pages], shard_scan_paths=[pages / "page-1.png"])

    with event_session(events):
        assert message(request) == NO_SHARDS

    assert not events.warnings


@pytest.mark.usefixtures("scans")
def test_a_shard_file_that_is_a_recovery_kit(pages: Path, tmp_path: Path) -> None:
    kit = write_picture(tmp_path / "kit.png", KIT)

    said = message(RecoveryRequest(scan_paths=[pages], shard_scan_paths=[kit]))

    assert said == "No shard QR data found. Try a clearer scan or switch to shard recovery text."


@pytest.mark.usefixtures("scans")
def test_a_text_file_without_shards(pages: Path, tmp_path: Path) -> None:
    empty = tmp_path / "empty.txt"
    empty.write_text("\n", encoding="utf-8")

    said = message(RecoveryRequest(scan_paths=[pages], shard_payload_files=[empty]))

    assert said == (
        f"no shard text lines found in {empty}; check the payload data. "
        "Try scanning shard images or provide shard recovery text."
    )


def test_a_file_that_is_no_picture_names_the_process_that_scanned_it(tmp_path: Path) -> None:
    """The only test here that scans in a process of its own, as a command does."""

    broken = tmp_path / "broken.png"
    broken.write_bytes(b"no picture")

    assert message(RecoveryRequest(scan_paths=[broken])) == (
        f"scan failed: QR scan worker failed: failed to read image: {broken}. {CHECK_THE_PATH}"
    )


@pytest.mark.usefixtures("scans")
def test_a_link_is_refused_as_a_page_and_as_a_shard(pages: Path, tmp_path: Path) -> None:
    link = tmp_path / "link.png"
    link.symlink_to(pages / "page-1.png")

    as_page = message(RecoveryRequest(scan_paths=[link]))
    as_shard = message(RecoveryRequest(scan_paths=[pages], shard_scan_paths=[link]))

    said = f"scan failed: scan path must not be a symlink: {link}. {CHECK_THE_PATH}"
    assert as_page == as_shard == said


@pytest.mark.usefixtures("scans")
def test_shards_that_change_while_they_are_read(
    pages: Path, shard_files: list[Path], events: Events
) -> None:
    events.when["unlock"] = lambda: shard_files[1].replace(shard_files[0])
    request = RecoveryRequest(scan_paths=[pages], shard_scan_paths=shard_files[:1])

    with event_session(events):
        said = message(request)

    assert said == "Recovery sheets changed while they were being read. Load them again."


@pytest.mark.usefixtures("scans")
def test_pages_that_change_while_they_are_read(pages: Path, blank: Path, events: Events) -> None:
    events.when["authentication"] = lambda: blank.replace(pages / "page-1.png")

    with event_session(events):
        said = message(RecoveryRequest(scan_paths=[pages]))

    assert said == "Backup sources changed while they were being read. Load them again."


# Which error comes first


@pytest.mark.usefixtures("scans")
def test_a_missing_file_comes_before_a_wrong_code_in_an_earlier_one(
    pages: Path, foreign: Path, tmp_path: Path, events: Events
) -> None:
    gone = tmp_path / "gone.png"
    request = RecoveryRequest(scan_paths=[pages], shard_scan_paths=[foreign, gone])

    with event_session(events):
        said = message(request)

    assert said == f"scan failed: scan path not found: {gone}. {CHECK_THE_PATH}"
    assert events.seen == [SOURCE, *scan_of(4), AUTHENTICATION, UNLOCK, *scan_of(0)]


@pytest.mark.usefixtures("scans")
def test_of_two_files_with_wrong_codes_the_first_by_name_is_told(tmp_path: Path) -> None:
    last = write_picture(tmp_path / "z.png", FOREIGN)
    first = write_picture(tmp_path / "a.png", FOREIGN)

    with pytest.raises(ValueError) as error:
        frames_from_scan([str(last), str(first)])

    assert str(error.value).startswith(
        f"explicit scan input yielded invalid QR payloads: {first} (1 invalid payload(s): "
    )


@pytest.mark.usefixtures("scans")
def test_wrong_codes_in_folders_are_numbered_over_all_files(tmp_path: Path) -> None:
    folders = [tmp_path / "one", tmp_path / "two"]
    write_picture(folders[0] / "kit.png", KIT)
    for folder in folders:
        write_picture(folder / "other.png", FOREIGN)

    with pytest.raises(ValueError) as error:
        frames_from_scan([str(folder) for folder in folders])

    first, second = str(error.value).split("; ")
    assert first.startswith("invalid QR payloads (2): #2: ")
    assert second.startswith("#3: ")


@pytest.mark.usefixtures("scans")
def test_a_wrong_code_and_no_code_are_passed_over_in_a_folder_of_shards(
    shards: tuple[Frame, ...], pages: Path, shard_files: list[Path], events: Events
) -> None:
    folder = shard_files[0].parent
    write_picture(folder / "other.png", FOREIGN)
    write_picture(folder / "blank.png")
    request = RecoveryRequest(scan_paths=[pages], shard_scan_paths=[folder])

    with event_session(events):
        loaded = RecoverySession().load(request)

    assert loaded.shard_frames == shards
    assert events.seen[-7:] == scan_of(5)


# The limits, which are for all files of a scan together


@pytest.mark.parametrize(
    ("limit", "said"),
    [
        ("MAX_SCAN_INPUT_FILES", "scan inputs exceed MAX_SCAN_INPUT_FILES (2)"),
        ("MAX_SCAN_QR_PAYLOADS", "decoded QR payloads exceed MAX_SCAN_QR_PAYLOADS (2)"),
    ],
)
@pytest.mark.usefixtures("scans")
def test_too_many_shard_files_or_codes(
    shard_files: list[Path], monkeypatch: pytest.MonkeyPatch, limit: str, said: str
) -> None:
    monkeypatch.setattr(qr_scan, limit, 2)

    with pytest.raises(ValueError) as error:
        frames_from_scan([str(file) for file in shard_files])

    assert str(error.value) == f"scan failed: {said}"


def test_a_scan_that_takes_too_long_in_all(
    shard_files: list[Path], monkeypatch: pytest.MonkeyPatch, scans: CountedScans
) -> None:
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(qr_scan, "time", SimpleNamespace(monotonic=lambda: clock.now))
    for file in shard_files[:2]:
        scans.after_the_next(file, lambda: setattr(clock, "now", clock.now + 90))

    with pytest.raises(ValueError) as error:
        frames_from_scan([str(file) for file in shard_files])

    assert str(error.value) == "scan failed: scan exceeded MAX_SCAN_TOTAL_WALL_SECONDS (180)"
    assert scans.files == shard_files[:2]
