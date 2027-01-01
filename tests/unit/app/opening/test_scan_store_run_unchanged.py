"""Inputs, diagnostics and scan limits of a command's independent recovery session."""

from __future__ import annotations

from pathlib import Path
from shutil import copytree
from types import SimpleNamespace

import pytest

from ethernity.encoding.framing import Frame, encode_frame
from ethernity.jobs.shared.events import Event, event_session
from ethernity.jobs.shared.notices import WorkflowNotice
from ethernity.jobs.shared.recovery.frame_inputs import NoQrFramesError, frames_from_scan
from ethernity.jobs.shared.recovery.inputs import RecoveryInputs
from ethernity.jobs.shared.recovery.session import RecoverySession
from ethernity.qr import scan as qr_scan
from tests.support.backups import SmallBackup, small_backup, write_codes, write_scans
from tests.support.counting import CountedScans, write_pdf, write_picture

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


@pytest.fixture(scope="module")
def small() -> SmallBackup:
    return small_backup()


@pytest.fixture(scope="module")
def shards(small: SmallBackup) -> tuple[Frame, ...]:
    return small.sheets()


@pytest.fixture(scope="module")
def shard_images(shards: tuple[Frame, ...], tmp_path_factory: pytest.TempPathFactory) -> Path:
    return write_scans(tmp_path_factory.mktemp("shards"), shard=shards)


@pytest.fixture
def shard_files(shard_images: Path, tmp_path: Path) -> list[Path]:
    return sorted(copytree(shard_images, tmp_path / "shards").iterdir())


@pytest.fixture
def foreign(tmp_path: Path) -> Path:
    return write_picture(tmp_path / "foreign.png", FOREIGN)


def message(request: RecoveryInputs) -> str:
    with pytest.raises(ValueError) as error:
        RecoverySession().load(request)
    return str(error.value)


def test_a_command_reads_the_selected_pages_and_shards(
    small: SmallBackup,
    shards: tuple[Frame, ...],
    pages: Path,
    shard_files: list[Path],
    scans: CountedScans,
) -> None:
    request = RecoveryInputs(source_paths=[pages], recovery_documents=shard_files)
    loaded = RecoverySession().load(request)

    assert loaded.source.frames == small.signed
    assert loaded.shard_frames == shards
    assert loaded.source.input_label == "Backup PDF or images"
    assert loaded.source.input_detail == str(pages)
    assert scans.counts == {path.name: 1 for path in (*pages.iterdir(), *shard_files)}


@pytest.mark.usefixtures("scans")
def test_other_codes_among_the_shards_make_one_notice_with_their_sum(
    small: SmallBackup, shards: tuple[Frame, ...], pages: Path, tmp_path: Path
) -> None:
    page_codes = [encode_frame(frame) for frame in small.signed]
    one, two = (encode_frame(shard) for shard in shards[:2])
    first = write_pdf(tmp_path / "first.pdf", [one, page_codes[0]])
    second = write_picture(tmp_path / "second.png", two, *page_codes[1:3])
    request = RecoveryInputs(
        source_paths=[pages], recovery_documents=[first, pages / "page-4.png", second]
    )

    notices: list[WorkflowNotice] = []

    def collect(event: Event) -> None:
        if isinstance(event, WorkflowNotice):
            notices.append(event)

    with event_session(collect):
        loaded = RecoverySession().load(request)

    assert loaded.shard_frames == shards[:2]
    assert notices == [
        WorkflowNotice(
            code="WARNING",
            message="ignored 4 non-shard QR payload(s) while reading shard input",
            details={"ignored_frames": 4},
        )
    ]


def test_a_shard_can_be_supplied_both_among_the_pages_and_separately(
    small: SmallBackup, shards: tuple[Frame, ...], tmp_path: Path, scans: CountedScans
) -> None:
    folder = write_scans(tmp_path / "all", page=small.signed, shard=shards[:1])
    request = RecoveryInputs(source_paths=[folder], recovery_documents=[folder / "shard-1.png"])

    loaded = RecoverySession().load(request)

    assert loaded.source.frames == (*small.signed, shards[0])
    assert loaded.shard_frames == shards[:1]
    assert scans.counts["shard-1.png"] == 2


def test_a_command_reuses_only_the_unchanged_source_when_shards_are_added(
    pages: Path, shard_files: list[Path], scans: CountedScans
) -> None:
    session = RecoverySession()
    session.load(RecoveryInputs(source_paths=[pages], recovery_documents=shard_files[:1]))
    session.load(RecoveryInputs(source_paths=[pages], recovery_documents=shard_files[:2]))

    assert scans.counts == {
        **dict.fromkeys((path.name for path in pages.iterdir()), 1),
        shard_files[0].name: 2,
        shard_files[1].name: 1,
    }


# The order of what was read


@pytest.mark.usefixtures("scans")
def test_shards_keep_the_order_in_which_they_were_given_also_twice(
    shards: tuple[Frame, ...], pages: Path, shard_files: list[Path], tmp_path: Path
) -> None:
    one, two, three = shards
    text = write_codes(tmp_path / "three.txt", [three])
    request = RecoveryInputs(
        source_paths=[pages],
        recovery_payload_files=[write_codes(tmp_path / "two.txt", [two]), text],
        recovery_documents=[shard_files[1], shard_files[0], shard_files[1]],
    )

    loaded = RecoverySession().load(request)

    assert loaded.shard_frames == (two, three, two, one, two)


@pytest.mark.usefixtures("scans")
def test_files_keep_the_order_in_which_they_were_given_and_a_folder_goes_by_name(
    small: SmallBackup, pages: Path
) -> None:
    given = [pages / f"page-{number}.png" for number in (3, 1)]

    source = RecoverySession().load_source(RecoveryInputs(source_paths=[*given, pages]))

    assert source.frames == (small.signed[2], small.signed[0], *small.signed)


# Errors


@pytest.mark.usefixtures("scans")
def test_a_folder_without_codes(tmp_path: Path) -> None:
    write_picture(tmp_path / "album" / "a.png")
    write_picture(tmp_path / "album" / "b.png")

    with pytest.raises(NoQrFramesError) as error:
        RecoverySession().load(RecoveryInputs(source_paths=[tmp_path / "album"]))

    assert str(error.value) == f"scan failed: no QR codes found in scan inputs. {CHECK_THE_PATH}"


@pytest.mark.parametrize("as_shard", [False, True], ids=["page", "shard"])
def test_a_file_without_codes_stops_the_scan_there(
    pages: Path, blank: Path, shard_files: list[Path], scans: CountedScans, as_shard: bool
) -> None:
    first, last = shard_files[:2] if as_shard else sorted(pages.iterdir())[:2]
    files = [first, blank, last]
    request = (
        RecoveryInputs(source_paths=[pages], recovery_documents=files)
        if as_shard
        else RecoveryInputs(source_paths=files)
    )

    with pytest.raises(ValueError if as_shard else NoQrFramesError) as error:
        RecoverySession().load(request)

    assert str(error.value) == (
        f"scan failed: explicit scan input contains no QR codes: {blank}. {CHECK_THE_PATH}"
    )
    assert scans.files[-2:] == [first, blank]
    assert last not in scans.files


@pytest.mark.usefixtures("scans")
def test_a_page_file_with_a_code_of_something_else(pages: Path, foreign: Path) -> None:
    assert message(RecoveryInputs(source_paths=[pages, foreign])) == NO_PAYLOAD


@pytest.mark.usefixtures("scans")
def test_a_shard_file_with_a_code_of_something_else(
    pages: Path, shard_files: list[Path], foreign: Path
) -> None:
    request = RecoveryInputs(source_paths=[pages], recovery_documents=[shard_files[0], foreign])
    assert message(request) == NO_SHARD_PAYLOAD


@pytest.mark.usefixtures("scans")
def test_shard_files_of_which_none_has_a_shard(pages: Path) -> None:
    request = RecoveryInputs(source_paths=[pages], recovery_documents=[pages / "page-1.png"])

    def no_warning(event: Event) -> None:
        if isinstance(event, WorkflowNotice):
            pytest.fail(event.message)

    with event_session(no_warning):
        assert message(request) == NO_SHARDS


@pytest.mark.usefixtures("scans")
def test_a_shard_file_that_is_a_recovery_kit(pages: Path, tmp_path: Path) -> None:
    kit = write_picture(tmp_path / "kit.png", KIT)

    said = message(RecoveryInputs(source_paths=[pages], recovery_documents=[kit]))

    assert said == "No shard QR data found. Try a clearer scan or switch to shard recovery text."


@pytest.mark.usefixtures("scans")
def test_a_text_file_without_shards(pages: Path, tmp_path: Path) -> None:
    empty = tmp_path / "empty.txt"
    empty.write_text("\n", encoding="utf-8")

    said = message(RecoveryInputs(source_paths=[pages], recovery_payload_files=[empty]))

    assert said == (
        f"no shard text lines found in {empty}; check the payload data. "
        "Try scanning shard images or provide shard recovery text."
    )


def test_a_file_that_is_no_picture_names_the_process_that_scanned_it(tmp_path: Path) -> None:
    """The only test here that scans in a process of its own, as a command does."""

    broken = tmp_path / "broken.png"
    broken.write_bytes(b"no picture")

    assert message(RecoveryInputs(source_paths=[broken])) == (
        f"scan failed: QR scan worker failed: failed to read image: {broken}. {CHECK_THE_PATH}"
    )


@pytest.mark.usefixtures("scans")
def test_a_link_is_refused_as_a_page_and_as_a_shard(pages: Path, tmp_path: Path) -> None:
    link = tmp_path / "link.png"
    link.symlink_to(pages / "page-1.png")

    as_page = message(RecoveryInputs(source_paths=[link]))
    as_shard = message(RecoveryInputs(source_paths=[pages], recovery_documents=[link]))

    said = f"scan failed: scan path must not be a symlink: {link}. {CHECK_THE_PATH}"
    assert as_page == as_shard == said


def test_shards_that_change_while_they_are_read(
    pages: Path, shard_files: list[Path], scans: CountedScans
) -> None:
    first, second = shard_files[:2]
    scans.after_the_next(first, lambda: second.replace(first))
    request = RecoveryInputs(source_paths=[pages], recovery_documents=[first])

    assert message(request) == "Shards changed while they were being read. Load them again."


def test_pages_that_change_while_they_are_read(
    pages: Path, blank: Path, scans: CountedScans
) -> None:
    first = pages / "page-1.png"
    scans.after_the_next(first, lambda: blank.replace(first))

    assert message(RecoveryInputs(source_paths=[pages])) == (
        "Backup sources changed while they were being read. Load them again."
    )


def test_a_missing_file_comes_before_a_wrong_code_in_an_earlier_one(
    pages: Path, foreign: Path, tmp_path: Path, blank: Path, scans: CountedScans
) -> None:
    gone = tmp_path / "gone.png"
    request = RecoveryInputs(source_paths=[pages], recovery_documents=[foreign, gone, blank])

    assert message(request) == f"scan failed: scan path not found: {gone}. {CHECK_THE_PATH}"
    assert blank not in scans.files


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
    shards: tuple[Frame, ...], pages: Path, shard_files: list[Path]
) -> None:
    folder = shard_files[0].parent
    write_picture(folder / "other.png", FOREIGN)
    write_picture(folder / "blank.png")
    request = RecoveryInputs(source_paths=[pages], recovery_documents=[folder])

    assert RecoverySession().load(request).shard_frames == shards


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
