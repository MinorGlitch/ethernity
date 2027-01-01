"""One opened backup: what is read, what is still needed, and who can use it."""

from __future__ import annotations

import os
import sys
import weakref
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from ethernity.app.desk.app import DeskApp
from ethernity.app.desk.defaults import follow_saved_settings
from ethernity.app.desk.execution.endings import RunStory
from ethernity.app.desk.execution.outcome import RunEnding
from ethernity.app.desk.fingerprint_words import compare_fingerprint
from ethernity.app.desk.held_work import held_work
from ethernity.app.desk.opening.backup_reader import read_backup
from ethernity.app.desk.opening.backup_snapshot import (
    BackupSource,
    OpenBackupSnapshot,
    OpenTask,
    VersionState,
)
from ethernity.app.desk.opening.open_backup import OpenBackup
from ethernity.app.desk.opening.sheets import SheetsIn, SheetTarget, check_sheets
from ethernity.app.desk.preferences import SettingsTaskState
from ethernity.app.desk.screens.run import RunScreen
from ethernity.app.desk.task_types import TaskModels
from ethernity.crypto.document_identity import doc_id_and_hash_from_ciphertext
from ethernity.encoding.chunking import chunk_payload
from ethernity.encoding.framing import Frame, FrameType, encode_frame
from ethernity.encoding.zbase32 import encode_zbase32
from ethernity.extensions.recovery import ChainRecoveryResult
from ethernity.formats.extension_mode import UpdateMode
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.add_files.service import AddFilesAssessment, add_files
from ethernity.jobs.rebuild.request import RebuildRequest
from ethernity.jobs.rebuild.service import rebuild
from ethernity.jobs.replace.request import ReplacementRecoveryRequest
from ethernity.jobs.replace.service import replace_recovery_docs
from ethernity.jobs.restore.service import RestoreRequest
from ethernity.jobs.shared.issues import JobIssue
from ethernity.jobs.shared.recovery.session import RecoverySession
from tests.support.backups import (
    FILES,
    PASSPHRASE,
    SmallBackup,
    small_backup,
    write_codes,
    write_scans,
)
from tests.unit.app.opening.backups import load, read, snapshot_of

TASKS: tuple[OpenTask, ...] = ("restore", "add_files", "replace_recovery_docs", "rebuild")


def codes(folder: Path, *frames: Frame, name: str = "codes.txt") -> Path:
    return write_codes(folder / name, frames)


def export(folder: Path, *frames: Frame) -> BackupSource:
    return BackupSource("export", (codes(folder, *frames),))


@pytest.fixture(scope="module")
def single(tmp_path_factory: pytest.TempPathFactory) -> OpenBackup:
    return load(export(tmp_path_factory.mktemp("single"), *small_backup().signed), PASSPHRASE)


@pytest.fixture(scope="module")
def scanned(tmp_path_factory: pytest.TempPathFactory) -> OpenBackup:
    """A folder with pictures of the pages and two sheets, opened with the passphrase."""

    backup = small_backup()
    folder = tmp_path_factory.mktemp("scanned") / "backup"
    write_scans(folder, will=backup.original.signed, sheet=backup.sheets()[:2])
    return load(BackupSource.from_paths([folder]), PASSPHRASE)


@pytest.fixture(scope="module")
def shared_wrong_sheet(tmp_path_factory: pytest.TempPathFactory) -> OpenBackup:
    folder = tmp_path_factory.mktemp("wrong-sheet")
    pages = write_scans(folder / "backup", will=small_backup().signed)
    right = codes(folder, *small_backup().sheets()[:2], name="right.txt")
    wrong = codes(folder, small_backup(seed=b"o" * 32).sheets()[0], name="wrong.txt")
    return load(BackupSource.from_paths([pages]), None, right, wrong)


@pytest.fixture
def wrong_sheet(shared_wrong_sheet: OpenBackup) -> Iterator[OpenBackup]:
    """Scanned pages, opened with two sheets while one of another backup is loaded too."""

    yield shared_wrong_sheet
    shared_wrong_sheet.forget_answer()


def test_loading_signed_pages_goes_from_empty_to_reading_to_locked(tmp_path: Path) -> None:
    backup = OpenBackup()
    assert backup.phase == "nothing"
    assert not backup.needs_reading
    assert {backup.why_not(task) for task in TASKS} == {"Open a backup first"}

    backup.load(export(tmp_path, *small_backup(updates=2).signed))
    assert backup.phase == "reading"
    assert backup.why_not("restore") == "Still reading it"

    locked = read(backup)
    assert backup.phase == "locked"
    assert locked.documents == 3
    assert locked.backup_id is None
    assert locked.status == "signed, locked"
    assert locked.needs == "Type the passphrase or load shards"
    assert {backup.why_not(task) for task in TASKS} == {"Unlock it first"}


def test_an_opened_backup_lists_its_versions_with_their_files(updated: OpenBackup) -> None:
    found = snapshot_of(updated)
    documents = small_backup(updates=2).documents

    assert found.phase == "open"
    assert found.status == "signed, unlocked"
    assert found.backup_id == documents[0].doc_hash[:8].hex()
    assert found.update_mode == "cumulative"
    assert found.sealed is False
    assert [version.name for version in found.versions] == ["original", "update 01", "update 02"]
    assert [version.words for version in found.versions] == ["", "", "newest you loaded"]
    assert [version.fingerprint for version in found.versions] == [
        document.fingerprint for document in documents
    ]
    assert dict(found.versions[0].files) == {path: len(data) for path, data in FILES.items()}
    assert [len(version.files) for version in found.versions] == [3, 4, 5]
    assert found.newest == found.versions[2]


@pytest.mark.usefixtures("remember_decryption")
def test_opening_versions_releases_old_contents_before_the_newest_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recover = RecoverySession.recover_chain
    previous: list[weakref.ReferenceType[ChainRecoveryResult]] = []
    checked_newest = False

    def observe(session, plan):
        nonlocal checked_newest
        result = recover(session, plan)
        if plan.extension_index is not None:
            previous.append(weakref.ref(result))
        else:
            assert previous and all(ref() is None for ref in previous)
            checked_newest = True
        return result

    monkeypatch.setattr(RecoverySession, "recover_chain", observe)
    found = snapshot_of(load(export(tmp_path, *small_backup(updates=2).signed), PASSPHRASE))

    assert checked_newest
    assert found.newest_works
    assert [len(version.files) for version in found.versions] == [3, 4, 5]


def test_a_single_document_has_only_the_original(single: OpenBackup) -> None:
    snapshot = snapshot_of(single)
    assert [version.name for version in snapshot.versions] == ["original"]
    assert snapshot.newest == snapshot.versions[0]
    assert snapshot.update_mode is None


def test_pasted_text_opens_too() -> None:
    text = small_backup().original.text

    loaded = load(BackupSource("text", text=text), PASSPHRASE)

    assert loaded.phase == "open"
    assert loaded.why_not("rebuild") == "Load the pages as files to rebuild."
    with pytest.raises(ValueError, match="Pages can't be added"):
        loaded.add_pages([Path("page-2.pdf")])


def test_a_file_with_typed_text_opens_too(tmp_path: Path) -> None:
    file = tmp_path / "typed.txt"
    file.write_text(small_backup().original.text, encoding="utf-8")

    assert snapshot_of(load(BackupSource("text_file", (file,)), PASSPHRASE)).phase == "open"


def test_a_cumulative_update_opens_without_the_one_before(tmp_path: Path) -> None:
    backup = small_backup(updates=2)

    found = snapshot_of(
        load(export(tmp_path, *backup.original.signed, *backup.updates[1].signed), PASSPHRASE)
    )

    assert [(item.name, item.state, item.words) for item in found.versions] == [
        ("original", "usable", ""),
        ("update 01", "not_loaded", "not loaded"),
        ("update 02", "usable", "newest you loaded"),
    ]
    assert found.why_not("add_files") is None


def test_an_incremental_update_needs_the_one_before(tmp_path: Path) -> None:
    backup = small_backup(updates=2, mode=UpdateMode.INCREMENTAL)

    found = snapshot_of(
        load(export(tmp_path, *backup.original.signed, *backup.updates[1].signed), PASSPHRASE)
    )

    assert found.update_mode == "incremental"
    assert [item.state for item in found.versions] == ["usable", "not_loaded", "needs_earlier"]
    assert found.versions[2].words == "can't be used without 01"
    assert found.newest == found.versions[0]
    assert found.versions[0].words == "newest that can be used"
    assert found.why_not("restore") is None
    assert found.why_not("add_files") == ("Update 02 can't be used without 01. Load that one too.")
    assert found.left_out is not None
    assert found.left_out.words == "Update 02 is left out"
    assert found.left_out.detail == "Update 02 can't be used without 01. Load that one too."


def test_an_update_that_is_not_signed_stops_only_what_needs_it(tmp_path: Path) -> None:
    backup = small_backup(updates=2)
    frames = (*backup.original.signed, *backup.updates[0].signed, *backup.updates[1].pages)

    found = snapshot_of(load(export(tmp_path, *frames), PASSPHRASE))

    assert [item.state for item in found.versions] == ["usable", "usable", "not_signed"]
    assert found.newest == found.versions[1]
    assert found.why_not("restore") is None
    assert found.why_not("add_files") == "Update 02 is not signed. Load its signed pages."
    assert found.left_out is not None
    assert found.left_out.detail == "Update 02 is not signed. Load its signed pages."


def test_pages_of_another_backup_stop_every_task_but_restore(tmp_path: Path) -> None:
    backup, other = small_backup(updates=2), small_backup(updates=1, seed=b"o" * 32)

    found = snapshot_of(
        load(export(tmp_path, *backup.signed, *other.updates[0].signed), PASSPHRASE)
    )

    assert found.foreign_documents == 1
    assert found.newest == found.versions[2]
    assert found.why_not("restore") is None
    assert found.why_not("add_files") == "Pages of another backup are among these. Take them out."


def test_two_different_updates_with_the_same_number_are_told_apart(tmp_path: Path) -> None:
    found = snapshot_of(
        load(export(tmp_path, *small_backup(updates=1, twice=True).signed), PASSPHRASE)
    )

    assert [version.state for version in found.versions] == ["usable", "two_alike", "two_alike"]
    assert found.newest == found.versions[0]
    assert found.why_not("restore") is None
    assert found.why_not("add_files") == "There are two different updates 01. Take one out."
    assert found.left_out is not None
    assert found.left_out.words == "Update 01 is left out"


@pytest.mark.parametrize(
    ("state", "reason"),
    [
        ("not_usable", "Update 02 can't be used. Take it out."),
        ("usable", "These updates don't fit together."),
    ],
)
def test_updates_that_do_not_work_together_say_why(
    updated: OpenBackup, state: VersionState, reason: str
) -> None:
    *before, last = snapshot_of(updated).versions
    versions = (*before, replace(last, state=state))

    found = replace(snapshot_of(updated), versions=versions, newest_works=False)

    assert found.why_not("restore") is None
    assert found.why_not("rebuild") == reason


def test_a_wrong_passphrase_leaves_it_locked_and_is_not_repeated(tmp_path: Path) -> None:
    wrong = " ".join(["marmalade"] * 23)

    loaded = load(export(tmp_path, *small_backup().signed), wrong)
    problem = snapshot_of(loaded).problem

    assert loaded.phase == "locked"
    assert problem is not None
    assert problem.words == "This didn't open the backup"
    assert "You typed 23 words. Ethernity makes 12, 15, 18, 21 or 24." in problem.detail
    assert loaded.why_not("restore") == "This didn't open the backup"
    assert "marmalade" not in repr(snapshot_of(loaded))


def test_unsigned_pages_open_only_after_they_were_allowed(tmp_path: Path) -> None:
    backup = small_backup(updates=1)
    frames = (*backup.original.pages, *backup.updates[0].pages)
    loaded = load(export(tmp_path, *frames), PASSPHRASE)

    problem = snapshot_of(loaded).problem
    assert problem is not None
    assert problem.words == "These pages are not signed"
    assert "allow_unsigned" in [way.key for way in problem.ways]

    loaded.allow_unsigned_pages(True)
    assert loaded.phase == "reading"
    found = read(loaded)

    assert found.phase == "open"
    assert found.unsigned
    assert found.status == "not signed, unlocked"
    assert [item.state for item in found.versions] == ["usable", "not_signed"]
    assert found.why_not("restore") is None
    assert found.why_not("add_files") == "Its signature is missing. Only Restore can use it."


def test_a_wrong_signature_is_not_called_unsigned(tmp_path: Path) -> None:
    backup, other = small_backup(), small_backup(seed=b"o" * 32)
    signature = Frame(
        1,
        other.original.signature.frame_type,
        backup.original.doc_hash[:8],
        0,
        1,
        other.original.signature.data,
    )
    loaded = load(export(tmp_path, *backup.original.pages, signature), PASSPHRASE)

    problem = snapshot_of(loaded).problem
    assert problem is not None
    assert problem.words == "The signature does not belong to these pages"

    loaded.allow_unsigned_pages(True)
    found = read(loaded)

    assert found.status == "wrong signature, unlocked"
    assert found.why_not("rebuild") == "Its signature is wrong. Only Restore can use it."


@pytest.mark.parametrize("kind", ["text", "codes"])
def test_signatures_that_were_kept_apart_are_read_from_their_own_file(
    tmp_path: Path, kind: str
) -> None:
    original = small_backup().original
    text = tmp_path / "signature.txt"
    if kind == "text":
        text.write_text(encode_zbase32(encode_frame(original.signature)), encoding="utf-8")
    else:
        write_codes(text, [original.signature])
    loaded = load(export(tmp_path, *original.pages), PASSPHRASE)
    assert loaded.why_not("restore") == "These pages are not signed"

    loaded.use_signatures(**{kind: text})
    assert loaded.phase == "reading"
    assert read(loaded).status == "signed, unlocked"

    loaded.use_signatures()
    assert read(loaded).signatures == "missing"


def test_only_one_file_of_signatures_is_taken(tmp_path: Path) -> None:
    backup = OpenBackup()
    backup.load(BackupSource.from_paths([tmp_path]))

    with pytest.raises(ValueError, match="Choose one file with signatures, not two."):
        backup.use_signatures(text=Path("a.txt"), codes=Path("b.txt"))


def test_allowing_unsigned_pages_changes_nothing_for_signed_ones(single: OpenBackup) -> None:
    single.allow_unsigned_pages(True)
    try:
        assert single.phase == "open"
        assert not snapshot_of(single).unsigned
    finally:
        single.allow_unsigned_pages(False)


@pytest.mark.parametrize(
    ("make", "words", "detail"),
    [
        (
            lambda backup: backup.original.signed[1:],
            "Some pages are missing",
            "2 of 3 codes found. The backup needs every page.",
        ),
        (
            lambda backup: backup.sheets(),
            "These are only shards",
            "Load the pages of the backup first, then the shards.",
        ),
        (
            lambda _: _without_the_pages_of_the_last_update(small_backup(updates=2)),
            "Some pages are missing",
            "The backup needs every page.",
        ),
        (
            lambda backup: _with_a_damaged_page(backup.original.signed),
            "These pages can't be read",
            "The files may be damaged, or not be scans at all.",
        ),
    ],
    ids=["a page is missing", "only shards", "a whole document is missing", "a damaged page"],
)
def test_pages_that_are_not_a_whole_backup_say_what_is_missing(
    tmp_path: Path, make, words: str, detail: str
) -> None:
    loaded = load(export(tmp_path, *make(small_backup())))

    assert loaded.phase == "failed"
    problem = snapshot_of(loaded).problem
    assert problem is not None
    assert (problem.words, problem.detail) == (words, detail)

    assert loaded.why_not("restore") == words


def _with_a_damaged_page(frames: tuple[Frame, ...]) -> list[Frame]:
    return [replace(frames[0], data=frames[0].data[::-1]), *frames[1:]]


def _without_the_pages_of_the_last_update(backup: SmallBackup) -> list[Frame]:
    return [frame for frame in backup.signed if frame not in backup.updates[-1].pages]


def test_a_backup_that_takes_too_much_work_to_unlock_is_refused(tmp_path: Path) -> None:
    header, stanza, rest = small_backup().original.ciphertext.split(b"\n", 2)
    too_hard = b"\n".join((header, stanza.rsplit(b" ", 1)[0] + b" 30", rest))
    doc_id, _ = doc_id_and_hash_from_ciphertext(too_hard)
    pages = chunk_payload(
        too_hard, doc_id=doc_id, frame_type=FrameType.MAIN_DOCUMENT, chunk_size=len(too_hard)
    )
    loaded = load(export(tmp_path, *pages), PASSPHRASE)

    loaded.allow_unsigned_pages(True)
    problem = read(loaded).problem

    assert problem is not None
    assert problem.words == "This is too much to open at once"
    assert "Unlocking it takes more work than Ethernity allows." in problem.detail
    assert loaded.why_not("restore") == "This is too much to open at once"


def test_a_file_without_codes_is_not_a_backup(tmp_path: Path) -> None:
    folder = tmp_path / "photos"
    folder.mkdir()
    (folder / "holiday.png").write_bytes(b"not a picture")

    problem = snapshot_of(load(BackupSource.from_paths([folder]))).problem

    assert problem is not None
    assert problem.words == "These pages can't be read"


def test_text_that_is_not_recovery_text_says_so() -> None:
    problem = snapshot_of(load(BackupSource("text", text="to be or not to be"))).problem

    assert problem is not None
    assert problem.words == "This text can't be read"


def test_a_folder_that_is_gone_says_so(tmp_path: Path) -> None:
    problem = snapshot_of(load(BackupSource("folder", (tmp_path / "gone",)))).problem

    assert problem is not None
    assert problem.words == "This isn't there any more"


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="needs a folder that can be closed"
)
@pytest.mark.parametrize("inside", [False, True], ids=["the folder", "a file in it"])
def test_a_folder_that_may_not_be_read_says_so(tmp_path: Path, inside: bool) -> None:
    folder = tmp_path / "locked"
    file = codes(folder, *small_backup().signed)
    folder.chmod(0o000)
    try:
        problem = snapshot_of(load(BackupSource("files", (file if inside else folder,)))).problem
    finally:
        folder.chmod(0o700)

    assert problem is not None
    assert problem.words == "Ethernity isn't allowed to read this"


def test_sheets_unlock_once_there_are_enough(tmp_path: Path) -> None:
    backup, stranger = small_backup(), small_backup(seed=b"o" * 32)
    one, two, _ = (
        codes(tmp_path, sheet, name=f"sheet-{number}.txt")
        for number, sheet in enumerate(backup.sheets(), start=1)
    )
    other = codes(tmp_path, stranger.sheets()[0], name="other.txt")

    loaded = load(export(tmp_path, *backup.signed), None, one, other)
    assert loaded.phase == "locked"
    snapshot = snapshot_of(loaded)
    assert snapshot.problem is None
    assert snapshot.needs == "1 more shard needed: 2 or 3"
    assert [sheet.words for sheet in snapshot.sheets] == [
        "Shard 1 of 3",
        "Shard 1 of another backup",
    ]

    loaded.add_sheets([two])
    read(loaded)
    assert loaded.phase == "open"
    state = RestoreRequest()
    loaded.activate("restore", state)
    assert state.inputs.recovery_payload_files == [one, two]


def test_a_file_of_sheets_that_is_not_there_is_named(tmp_path: Path) -> None:
    loaded = load(export(tmp_path, *small_backup().signed), None, tmp_path / "gone.pdf")

    assert loaded.phase == "locked"
    assert [sheet.words for sheet in snapshot_of(loaded).sheets] == ["This file can't be opened"]


def test_sheets_of_an_update_unlock_the_whole_backup(tmp_path: Path) -> None:
    backup = small_backup(updates=1)
    sheet = codes(tmp_path, *backup.sheets(of=1)[:2], name="sheets.txt")

    loaded = load(export(tmp_path, *backup.signed), None, sheet)

    assert loaded.phase == "open"
    assert snapshot_of(loaded).newest == snapshot_of(loaded).versions[1]


def test_a_wrong_sheet_among_the_pages_stops_the_unlocking(tmp_path: Path) -> None:
    backup, stranger = small_backup(), small_backup(seed=b"o" * 32)
    source = export(tmp_path, *backup.signed, *backup.sheets()[:2], stranger.sheets()[0])

    loaded = load(source)
    problem = snapshot_of(loaded).problem
    assert problem is not None
    assert problem.words == "A shard among these pages doesn't fit"

    loaded.use_passphrase(PASSPHRASE)
    assert read(loaded).phase == "open"


def test_a_passphrase_takes_the_place_of_the_sheets_and_the_other_way_round(
    tmp_path: Path,
) -> None:
    backup = small_backup()
    sheet = codes(tmp_path, backup.sheets()[0], name="sheet.txt")
    signing = codes(tmp_path, backup.signing_sheets()[0], name="signing.txt")
    loaded = load(export(tmp_path, *backup.signed), None, sheet, signing)

    loaded.use_passphrase(PASSPHRASE)
    assert loaded.sheet_files == (signing,)

    loaded.add_sheets([sheet])
    assert not loaded.has_passphrase


def test_a_late_answer_is_not_taken_over(tmp_path: Path) -> None:
    backup = OpenBackup()
    backup.load(export(tmp_path, *small_backup().signed))
    reading = backup.reading()
    found = read_backup(reading)
    backup.use_passphrase(PASSPHRASE)

    assert not backup.store(reading, found)
    assert backup.phase == "reading"


def test_allowing_unsigned_pages_rejects_an_earlier_pending_reading() -> None:
    backup = OpenBackup()
    backup.load(BackupSource("text", text="an original"))
    reading = backup.reading()
    found = OpenBackupSnapshot(phase="locked", form="text", signatures="verified")

    backup.allow_unsigned_pages(True)
    assert not backup.store(reading, found)
    assert backup.needs_reading
    assert backup.store(backup.reading(), found)
    backup.allow_unsigned_pages(False)
    assert not backup.needs_reading


def test_the_number_is_new_for_each_backup_and_not_for_a_change_of_it(tmp_path: Path) -> None:
    opened, source = OpenBackup(), BackupSource("files", (tmp_path / "page.pdf",))
    assert opened.number is None
    opened.load(source)
    first = opened.number
    opened.use_signatures(text=tmp_path / "signatures.txt")
    opened.use_passphrase("words")
    opened.add_pages((tmp_path / "other.pdf",))
    assert opened.number == first is not None
    # The same pages once more are another opening.
    opened.load(source)
    second = opened.number
    opened.close()
    assert len({first, second, opened.number, None}) == 4


def test_an_answer_for_a_closed_backup_is_not_taken_over(tmp_path: Path) -> None:
    source = export(tmp_path, *small_backup().signed)
    backup = OpenBackup()
    backup.load(source)
    reading = backup.reading()
    found = read_backup(reading)
    backup.load(source)

    assert not backup.store(reading, found)


def test_the_question_names_the_update_that_may_exist(
    updated: OpenBackup, single: OpenBackup
) -> None:
    snapshot = snapshot_of(updated)
    question = snapshot.newest_question("add_files")

    assert question is not None
    assert snapshot.next_update == "update 03"
    assert question.words == "Did you ever print an update 03?"
    assert question.said_last == "No, 02 is the last one"
    assert snapshot.newest_question("restore") is None
    shards = snapshot.newest_question("replace_recovery_docs")
    assert shards is not None
    assert shards.detail == "Load it first, so the new shards are made for all of it."
    first = snapshot_of(single).newest_question("rebuild")
    assert first is not None
    assert first.words == "Did you ever print an update 01?"
    assert snapshot_of(single).newest_question("replace_recovery_docs") is None


def test_the_user_can_say_that_nothing_newer_was_printed(updated: OpenBackup) -> None:
    assert updated.asks_newest("add_files")
    assert not updated.asks_newest("restore")

    updated.say_newest_is_last()

    assert updated.newest_answer == "said_last"
    assert updated.answer_words == "You said 02 is the last one."
    assert not updated.asks_newest("add_files")
    updated.forget_answer()
    assert updated.newest_answer is None


def test_the_question_waits_until_everything_that_is_loaded_can_be_used(
    updated: OpenBackup,
) -> None:
    original, _, last = snapshot_of(updated).versions
    versions = (replace(original, is_newest=True), replace(last, state="needs_earlier"))
    backup = opened_with(replace(snapshot_of(updated), versions=versions, newest_works=False))

    assert backup.why_not("add_files") is not None
    assert not backup.asks_newest("add_files")
    assert backup.snapshot is not None
    assert backup.snapshot.newest_question("add_files") is None


def test_only_the_fingerprint_of_the_newest_version_answers(updated: OpenBackup) -> None:
    versions = snapshot_of(updated).versions
    older, newest = versions[1].fingerprint or "", versions[2].fingerprint or ""

    assert not updated.newest_matches(compare_fingerprint(older, versions))
    assert not updated.newest_matches(compare_fingerprint(newest[:12], versions))
    assert updated.newest_answer is None
    assert updated.newest_matches(compare_fingerprint(newest, versions))
    assert updated.newest_answer == "fingerprint"
    assert updated.answer_words == "The fingerprint matches 02."


def opened_with(snapshot: OpenBackupSnapshot) -> OpenBackup:
    """A backup that was read before, without reading it again."""

    backup = OpenBackup()
    backup.load(BackupSource("files", (Path("page-1.pdf"),)))
    backup.use_passphrase(PASSPHRASE)
    backup.store(backup.reading(), snapshot)
    return backup


def with_newest(snapshot: OpenBackupSnapshot, index: int) -> OpenBackupSnapshot:
    versions = snapshot.versions[: index + 1]
    return replace(snapshot, versions=(*versions[:-1], replace(versions[-1], is_newest=True)))


def test_the_newest_that_can_be_used_is_compared_while_another_one_is_left_out(
    updated: OpenBackup,
) -> None:
    original, middle, last = snapshot_of(updated).versions
    versions = (
        original,
        replace(middle, is_newest=True),
        replace(last, state="not_signed", is_newest=False),
    )
    backup = opened_with(replace(snapshot_of(updated), versions=versions, newest_works=False))

    assert not backup.newest_matches(compare_fingerprint(last.fingerprint or "", versions))
    assert backup.newest_matches(compare_fingerprint(middle.fingerprint or "", versions))


def test_the_answer_is_gone_when_a_newer_update_is_loaded(updated: OpenBackup) -> None:
    backup = opened_with(with_newest(snapshot_of(updated), 1))
    backup.say_newest_is_last()

    backup.add_pages([Path("page-2.pdf")])
    backup.store(backup.reading(), snapshot_of(updated))

    assert backup.phase == "open"
    assert backup.newest_answer is None
    assert backup.asks_newest("add_files")


def test_the_answer_stays_when_only_the_unlocking_changes(updated: OpenBackup) -> None:
    backup = opened_with(snapshot_of(updated))
    backup.say_newest_is_last()

    backup.add_sheets([Path("sheets.pdf")])
    assert backup.newest_answer is None
    backup.store(backup.reading(), snapshot_of(updated))

    assert backup.newest_answer == "said_last"


def test_an_update_that_was_just_made_answers_for_itself(updated: OpenBackup) -> None:
    backup = opened_with(with_newest(snapshot_of(updated), 1))
    backup.expect_newest(snapshot_of(updated).versions[2].fingerprint or "")
    assert backup.newest_answer is None

    backup.add_pages([Path("update-02.pdf")])
    backup.store(backup.reading(), snapshot_of(updated))

    assert backup.newest_answer == "fingerprint"


@pytest.fixture(scope="module")
def sealed(tmp_path_factory: pytest.TempPathFactory) -> OpenBackup:
    folder = tmp_path_factory.mktemp("sealed")
    return load(export(folder, *small_backup(sealed=True).signed), PASSPHRASE)


def test_a_sealed_backup_can_not_be_updated_or_get_new_sheets(sealed: OpenBackup) -> None:
    assert snapshot_of(sealed).sealed is True
    assert sealed.why_not("restore") is None
    assert sealed.why_not("add_files") == "This backup is sealed. It can't be updated."
    assert sealed.why_not("replace_recovery_docs") == (
        "This backup is sealed. New shards need its signing-key shards."
    )


def test_a_sealed_backup_gets_new_sheets_with_its_signing_key_sheets(tmp_path: Path) -> None:
    backup = small_backup(sealed=True)
    one, two = (
        codes(tmp_path, sheet, name=f"signing-{number}.txt")
        for number, sheet in enumerate(backup.signing_sheets(), start=1)
    )
    loaded = load(export(tmp_path, *backup.signed), PASSPHRASE, one)
    assert loaded.why_not("replace_recovery_docs") == (
        "This backup is sealed. 1 more signing-key shard needed: 2."
    )

    loaded.add_sheets([two], keep_passphrase=True)
    read(loaded)

    assert loaded.why_not("replace_recovery_docs") is None
    state = ReplacementRecoveryRequest()
    loaded.activate("replace_recovery_docs", state)
    assert state.signing_key_recovery_payload_files == [one, two]
    assert state.inputs.recovery_payload_files == []


def test_a_wrong_signing_key_sheet_among_the_pages_stops_only_new_sheets(
    sealed: OpenBackup,
) -> None:
    backup, stranger = small_backup(sealed=True), small_backup(seed=b"o" * 32)
    target = SheetTarget(backup.original.doc_hash, backup.original.signer)
    among_pages = SheetsIn((*backup.signing_sheets(), stranger.signing_sheets()[0]))

    found = replace(snapshot_of(sealed), sheets=check_sheets([among_pages], [target]))

    assert found.why_not("replace_recovery_docs") == (
        "A signing-key shard among these pages doesn't fit. Move it out of the folder."
    )
    assert found.why_not("restore") is None


@pytest.mark.slow
@pytest.mark.parametrize(
    ("task", "make", "run"),
    [
        ("add_files", AddFilesRequest, add_files),
        ("replace_recovery_docs", ReplacementRecoveryRequest, replace_recovery_docs),
        ("rebuild", RebuildRequest, rebuild),
    ],
)
def test_a_task_runs_with_a_wrong_sheet_loaded_beside_enough_right_ones(
    tmp_path: Path, wrong_sheet: OpenBackup, task: OpenTask, make, run
) -> None:
    backup = wrong_sheet
    assert backup.why_not(task) is None
    if backup.asks_newest(task):
        backup.say_newest_is_last()
    state = make()
    if task == "add_files":
        new = tmp_path / "new.txt"
        new.write_text("new", encoding="utf-8")
        state.input_paths = [new]
    state.output_dir = tmp_path / "out"

    backup.activate(task, state)

    result = run(state)
    if task == "add_files":
        assert not result.partial
    elif task == "rebuild":
        result = result.backup
    assert result.output_paths and all(path.is_file() for path in result.output_paths)


def test_new_sheets_for_a_sealed_backup_with_a_wrong_signing_key_sheet_loaded(
    tmp_path: Path,
) -> None:
    backup, stranger = small_backup(sealed=True), small_backup(seed=b"o" * 32)
    right = codes(tmp_path, *backup.signing_sheets(), name="signing.txt")
    wrong = codes(tmp_path, stranger.signing_sheets()[0], name="wrong.txt")
    loaded = load(export(tmp_path, *backup.signed), PASSPHRASE, right, wrong)
    assert loaded.why_not("replace_recovery_docs") is None
    state = ReplacementRecoveryRequest(output_dir=tmp_path / "out")

    loaded.activate("replace_recovery_docs", state)

    assert state.signing_key_recovery_payload_files == [right]
    result = replace_recovery_docs(state)
    assert result.output_paths and all(path.is_file() for path in result.output_paths)


def test_a_loaded_sheet_of_another_set_does_not_stop_a_rebuild(single: OpenBackup) -> None:
    backup = small_backup()
    target = SheetTarget(backup.original.doc_hash, backup.original.signer)
    right = SheetsIn(backup.sheets()[:2], Path("right.pdf"))
    other = SheetsIn(backup.sheets()[2:], Path("other-set.pdf"))

    found = replace(
        snapshot_of(single), form="folder", sheets=check_sheets([right, other], [target])
    )

    assert [sheet.fits for sheet in found.sheets] == [True, True, False]
    assert found.why_not("rebuild") is None


def test_sheets_among_the_pages_are_counted_when_a_passphrase_opened_it(
    scanned: OpenBackup,
) -> None:
    count = snapshot_of(scanned).sheet_count("passphrase", among_pages_only=True)

    assert count is not None
    assert (count.loaded, count.needed, count.total) == ((1, 2), 2, 3)
    assert not snapshot_of(scanned).rebuild_sheets.passphrase_is_printed


@pytest.mark.parametrize(
    ("make", "reason"),
    [
        (
            lambda backup: backup.sheets()[:1],
            "Found 1 of the 2 shards needed. Load another, or move it out of the folder.",
        ),
        (
            lambda backup: (*backup.sheets(), backup.sheets(needed=3, total=5)[0]),
            "Some shards don't belong together. Move the wrong ones out of the folder.",
        ),
        (
            lambda backup: backup.signing_sheets(),
            "It has signing-key shards, but none for the passphrase. Load those too.",
        ),
        (lambda backup: (), None),
    ],
    ids=["too few", "two sets", "only signing-key shards", "none"],
)
def test_rebuild_needs_all_or_none_of_the_sheets(
    single: OpenBackup, make, reason: str | None
) -> None:
    backup = small_backup()
    target = SheetTarget(backup.original.doc_hash, backup.original.signer)
    sheets = check_sheets([SheetsIn(make(backup))], [target])

    found = replace(snapshot_of(single), form="folder", sheets=sheets)

    assert found.why_not("rebuild") == reason
    assert found.why_not("add_files") is None


def test_a_task_gets_the_backup_in_its_own_fields(scanned: OpenBackup) -> None:
    assert {scanned.why_not(task) for task in TASKS} == {None}
    source = scanned.source
    assert source is not None
    folder = source.paths[0]
    restore, rebuild = RestoreRequest(), RebuildRequest()

    scanned.activate("restore", restore)
    session = restore.recovery_session
    assert restore.inputs.source_paths == [folder]
    assert restore.inputs.passphrase == PASSPHRASE

    scanned.activate("rebuild", rebuild)

    assert restore.inputs.passphrase is None and not restore.inputs.source_paths
    assert (rebuild.backup_folder, rebuild.inputs.source_paths) == (folder, [])
    assert restore.recovery_session is not session
    assert rebuild.recovery_session is session


def test_a_task_gets_the_answer_about_the_newest_version(updated: OpenBackup) -> None:
    state = AddFilesRequest()
    updated.activate("add_files", state)
    assert (state.allow_stale_head, state.expected_head_doc_hash) == (False, None)

    updated.say_newest_is_last()
    updated.activate("add_files", state)
    assert (state.allow_stale_head, state.expected_head_doc_hash) == (True, None)

    versions = snapshot_of(updated).versions
    updated.newest_matches(compare_fingerprint(versions[2].fingerprint or "", versions))
    updated.activate("add_files", state)
    assert (state.allow_stale_head, state.expected_head_doc_hash) == (
        False,
        versions[2].fingerprint,
    )


def test_new_sheets_for_a_single_document_need_no_answer(single: OpenBackup) -> None:
    state = ReplacementRecoveryRequest()

    single.activate("replace_recovery_docs", state)

    assert state.allow_stale_head


@pytest.mark.parametrize(
    ("task", "make"),
    [
        ("restore", RestoreRequest),
        ("add_files", AddFilesRequest),
        ("replace_recovery_docs", ReplacementRecoveryRequest),
        ("rebuild", RebuildRequest),
    ],
)
def test_a_closed_backup_leaves_a_task_as_it_was_before(
    tmp_path: Path, task: OpenTask, make
) -> None:
    folder = tmp_path / "backup"
    folder.mkdir()
    backup, state, defaults = OpenBackup(), make(), SettingsTaskState()
    backup.load(BackupSource.from_paths([folder]))
    backup.use_passphrase(PASSPHRASE)
    backup.activate(task, state)
    assert held_work({task: state}, defaults) != ()

    backup.close()
    assert backup.active_task is None
    assert state.recovery_session.scans is None

    assert held_work({task: state}, defaults) == ()
    assert backup.phase == "nothing"


def test_what_updates_hold_is_chosen_for_one_backup() -> None:
    backup, state = OpenBackup(), AddFilesRequest()
    source = BackupSource("text", text=small_backup().original.text)
    backup.load(source)
    backup.activate("add_files", state)
    state.update_mode = UpdateMode.INCREMENTAL

    # Changes refresh the active request. Switching tabs detaches it.
    backup.use_passphrase(PASSPHRASE)
    backup.activate("add_files", state)
    backup.activate("restore", RestoreRequest())
    backup.activate("add_files", state)
    assert state.update_mode == UpdateMode.INCREMENTAL

    backup.load(BackupSource("text", text="another original"))
    backup.activate("add_files", state)
    assert state.update_mode is None

    state.update_mode = UpdateMode.INCREMENTAL
    backup.close()
    assert state.update_mode is None


def test_editing_the_open_backup_changes_the_active_request_but_not_its_worker() -> None:
    backup, state = OpenBackup(), RestoreRequest()
    backup.load(BackupSource("files", (Path("page.pdf"),)))
    backup.use_passphrase("old")
    backup.activate("restore", state)
    worker = state.model_copy()

    backup.add_pages([Path("next.pdf")])
    backup.add_sheets([Path("sheet.pdf")])

    assert state.inputs.source_paths == [Path("page.pdf"), Path("next.pdf")]
    assert state.inputs.recovery_documents == [Path("sheet.pdf")]
    assert state.inputs.passphrase is None
    assert worker.inputs.source_paths == [Path("page.pdf")]
    assert worker.inputs.recovery_documents == []
    assert worker.inputs.passphrase == "old"


def test_an_inactive_tab_drops_its_secrets_and_keeps_its_choices() -> None:
    backup, state = OpenBackup(), AddFilesRequest(input_paths=[Path("new.txt")])
    backup.load(BackupSource("text", text=small_backup().original.text))
    backup.use_passphrase(PASSPHRASE)
    backup.activate("add_files", state)
    session = state.recovery_session
    text = state.inputs.parsed_recovery_text()
    state.store_review(
        state.assessment_key(),
        AddFilesAssessment(request=state, issues=(JobIssue(code="INPUT", message="Missing file"),)),
    )
    assert state.has_review

    backup.activate("restore", RestoreRequest())

    assert state.inputs.passphrase is None and state.inputs.recovery_text is None
    assert state.inputs.parsed_recovery_text().text is None
    assert state.recovery_session is not session
    assert state.recovery_session.scans is None
    assert not state.has_review
    assert state.input_paths == [Path("new.txt")]
    backup.activate("add_files", state)
    assert state.inputs.passphrase == PASSPHRASE
    assert state.recovery_session is session
    assert state.inputs.parsed_recovery_text() is text


def test_saving_settings_transfers_the_backup_to_the_replacement_request() -> None:
    app = DeskApp(TaskModels.fresh(SettingsTaskState()))
    backup, previous = app.opened_backup, app.tasks.add_files
    backup.load(BackupSource("text", text="an original"))
    backup.use_passphrase(PASSPHRASE)
    backup.activate("add_files", previous)
    previous.update_mode = UpdateMode.INCREMENTAL
    session = previous.recovery_session

    changed = SettingsTaskState()
    changed.set_setting_value("page_size", "LETTER")
    app.apply_defaults(changed)
    current = app.tasks.add_files

    assert previous.inputs.passphrase is None and previous.inputs.recovery_text is None
    assert previous.recovery_session is not session
    assert current.inputs.passphrase == PASSPHRASE and current.recovery_session is session
    assert (current.paper_size, current.update_mode) == ("LETTER", UpdateMode.INCREMENTAL)
    backup.activate("restore", app.tasks.restore)
    assert current.inputs.passphrase is None and current.recovery_session is not session


def test_a_finished_task_releases_the_backup_until_it_is_needed_again() -> None:
    app = DeskApp(TaskModels.fresh(SettingsTaskState()))
    backup, previous = app.opened_backup, app.tasks.restore
    backup.load(BackupSource("text", text="an original"))
    backup.use_passphrase(PASSPHRASE)
    backup.activate("restore", previous)
    story = RunStory(title="Restored", sentence="The files were saved.")
    ending = RunEnding(kind="done", story=story, saved="there")
    app.empty_finished_task(RunScreen.Ended("restore", ending))

    assert backup.active_task is None
    assert previous.inputs.passphrase is None and previous.inputs.recovery_text is None
    assert app.tasks.restore.inputs.passphrase is None
    backup.activate("restore", app.tasks.restore)
    assert app.tasks.restore.inputs.passphrase == PASSPHRASE


def test_saved_settings_do_not_take_what_updates_hold_to_another_backup() -> None:
    before, after = SettingsTaskState(), SettingsTaskState()
    after.set_setting_value("page_size", "LETTER")
    backup, state = OpenBackup(), AddFilesRequest()
    backup.load(BackupSource("text", text="an original"))
    backup.activate("add_files", state)
    state.update_mode = UpdateMode.INCREMENTAL

    followed = follow_saved_settings(state, before, after)
    assert (followed.paper_size, followed.update_mode) == ("LETTER", UpdateMode.INCREMENTAL)

    backup.load(BackupSource("text", text="another original"))
    backup.activate("add_files", followed)
    assert followed.update_mode is None


def test_secrets_are_not_shown_when_something_is_printed(single: OpenBackup) -> None:
    text = small_backup().original.text
    source = BackupSource("text", text=text)
    backup = OpenBackup()
    backup.load(source)
    backup.use_passphrase(PASSPHRASE)

    shown = "".join(map(repr, (source, backup, backup.reading(), snapshot_of(single))))

    assert PASSPHRASE not in shown
    assert text[20:60] not in shown
    assert "legal/will.txt" not in shown
