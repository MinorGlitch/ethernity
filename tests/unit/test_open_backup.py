"""One opened backup: what is read, what is still needed, and who can use it."""

from __future__ import annotations

import os
import sys
import weakref
from collections.abc import Iterator
from dataclasses import dataclass, replace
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
from ethernity.jobs.add_files.service import AddFilesAssessment, AddFilesIssue, add_files
from ethernity.jobs.rebuild.request import RebuildRequest
from ethernity.jobs.rebuild.service import rebuild
from ethernity.jobs.replace.request import ReplacementRecoveryRequest
from ethernity.jobs.replace.service import replace_recovery_docs
from ethernity.jobs.restore.service import RestoreRequest
from ethernity.jobs.shared.recovery.recovery_inputs import SheetsIn, SheetTarget, check_sheets
from ethernity.jobs.shared.recovery.session import RecoverySession
from tests.support.backups import (
    FILES,
    PASSPHRASE,
    SmallBackup,
    small_backup,
    write_codes,
    write_scans,
)

TASKS: tuple[OpenTask, ...] = ("restore", "add_files", "replace_recovery_docs", "rebuild")


@dataclass
class Loaded:
    """A backup that was loaded and read, as a screen does it."""

    backup: OpenBackup

    @property
    def snapshot(self) -> OpenBackupSnapshot:
        assert self.backup.snapshot is not None
        return self.backup.snapshot

    def read(self) -> OpenBackupSnapshot:
        reading = self.backup.reading()
        assert self.backup.store(reading, read_backup(reading))
        return self.snapshot


def load(source: BackupSource, passphrase: str | None = None, *sheets: Path) -> Loaded:
    loaded = Loaded(OpenBackup())
    loaded.backup.load(source)
    if passphrase is not None:
        loaded.backup.use_passphrase(passphrase)
    if sheets:
        loaded.backup.add_sheets(sheets, keep_passphrase=passphrase is not None)
    loaded.read()
    return loaded


def codes(folder: Path, *frames: Frame, name: str = "codes.txt") -> Path:
    return write_codes(folder / name, frames)


def export(folder: Path, *frames: Frame) -> BackupSource:
    return BackupSource("export", (codes(folder, *frames),))


@pytest.fixture(scope="module")
def shared_updated(tmp_path_factory: pytest.TempPathFactory) -> Loaded:
    backup = small_backup(updates=2)
    return load(export(tmp_path_factory.mktemp("updated"), *backup.signed), PASSPHRASE)


@pytest.fixture
def updated(shared_updated: Loaded) -> Iterator[Loaded]:
    """An original with two cumulative updates, opened with its passphrase."""

    yield shared_updated
    shared_updated.backup.forget_answer()


@pytest.fixture(scope="module")
def single(tmp_path_factory: pytest.TempPathFactory) -> Loaded:
    return load(export(tmp_path_factory.mktemp("single"), *small_backup().signed), PASSPHRASE)


@pytest.fixture(scope="module")
def scanned(tmp_path_factory: pytest.TempPathFactory) -> Loaded:
    """A folder with pictures of the pages and two sheets, opened with the passphrase."""

    backup = small_backup()
    folder = tmp_path_factory.mktemp("scanned") / "backup"
    write_scans(folder, will=backup.original.signed, sheet=backup.sheets()[:2])
    return load(BackupSource.from_paths([folder]), PASSPHRASE)


@pytest.fixture(scope="module")
def shared_wrong_sheet(tmp_path_factory: pytest.TempPathFactory) -> Loaded:
    folder = tmp_path_factory.mktemp("wrong-sheet")
    pages = write_scans(folder / "backup", will=small_backup().signed)
    right = codes(folder, *small_backup().sheets()[:2], name="right.txt")
    wrong = codes(folder, small_backup(seed=b"o" * 32).sheets()[0], name="wrong.txt")
    return load(BackupSource.from_paths([pages]), None, right, wrong)


@pytest.fixture
def wrong_sheet(shared_wrong_sheet: Loaded) -> Iterator[Loaded]:
    """Scanned pages, opened with two sheets while one of another backup is loaded too."""

    yield shared_wrong_sheet
    shared_wrong_sheet.backup.forget_answer()


def test_nothing_is_open_at_first() -> None:
    backup = OpenBackup()

    assert backup.phase == "nothing"
    assert not backup.needs_reading
    assert {backup.why_not(task) for task in TASKS} == {"Open a backup first"}


def test_a_backup_is_being_read_until_the_answer_is_stored(tmp_path: Path) -> None:
    backup = OpenBackup()
    backup.load(export(tmp_path, *small_backup().signed))

    assert backup.phase == "reading"
    assert backup.why_not("restore") == "Still reading it"


def test_without_a_passphrase_it_is_locked_and_says_what_it_needs(tmp_path: Path) -> None:
    loaded = load(export(tmp_path, *small_backup(updates=2).signed))

    assert loaded.backup.phase == "locked"
    assert loaded.snapshot.documents == 3
    assert loaded.snapshot.backup_id is None
    assert loaded.snapshot.status == "signed, locked"
    assert loaded.snapshot.needs == "Type the passphrase or load shards"
    assert {loaded.backup.why_not(task) for task in TASKS} == {"Unlock it first"}


def test_an_opened_backup_lists_its_versions_with_their_files(updated: Loaded) -> None:
    found = updated.snapshot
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
    replayed: list[int | None] = []

    def observe(session, plan):
        result = recover(session, plan)
        replayed.append(plan.extension_index)
        if plan.extension_index is not None:
            previous.append(weakref.ref(result))
        else:
            assert all(ref() is None for ref in previous)
        return result

    monkeypatch.setattr(RecoverySession, "recover_chain", observe)
    found = load(export(tmp_path, *small_backup(updates=2).signed), PASSPHRASE).snapshot

    assert replayed == [0, 1, 2, None]
    assert found.newest_works
    assert [len(version.files) for version in found.versions] == [3, 4, 5]


def test_a_single_document_has_only_the_original(single: Loaded) -> None:
    assert [version.name for version in single.snapshot.versions] == ["original"]
    assert single.snapshot.newest == single.snapshot.versions[0]
    assert single.snapshot.update_mode is None


def test_an_opened_backup_can_be_used_by_every_task(scanned: Loaded) -> None:
    assert {scanned.backup.why_not(task) for task in TASKS} == {None}


def test_pasted_text_opens_too() -> None:
    text = small_backup().original.text

    loaded = load(BackupSource("text", text=text), PASSPHRASE)

    assert loaded.backup.phase == "open"
    assert loaded.backup.why_not("rebuild") == "Load the pages as files to rebuild."


def test_a_file_with_typed_text_opens_too(tmp_path: Path) -> None:
    file = tmp_path / "typed.txt"
    file.write_text(small_backup().original.text, encoding="utf-8")

    assert load(BackupSource("text_file", (file,)), PASSPHRASE).snapshot.phase == "open"


def test_pages_can_not_be_added_to_pasted_text() -> None:
    backup = OpenBackup()
    backup.load(BackupSource("text", text=small_backup().original.text))

    with pytest.raises(ValueError, match="Pages can't be added"):
        backup.add_pages([Path("page-2.pdf")])


def test_a_cumulative_update_opens_without_the_one_before(tmp_path: Path) -> None:
    backup = small_backup(updates=2)

    found = load(
        export(tmp_path, *backup.original.signed, *backup.updates[1].signed), PASSPHRASE
    ).snapshot

    assert [(item.name, item.state, item.words) for item in found.versions] == [
        ("original", "usable", ""),
        ("update 01", "not_loaded", "not loaded"),
        ("update 02", "usable", "newest you loaded"),
    ]
    assert found.why_not("add_files") is None


def test_an_incremental_update_needs_the_one_before(tmp_path: Path) -> None:
    backup = small_backup(updates=2, mode=UpdateMode.INCREMENTAL)

    found = load(
        export(tmp_path, *backup.original.signed, *backup.updates[1].signed), PASSPHRASE
    ).snapshot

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

    found = load(export(tmp_path, *frames), PASSPHRASE).snapshot

    assert [item.state for item in found.versions] == ["usable", "usable", "not_signed"]
    assert found.newest == found.versions[1]
    assert found.why_not("restore") is None
    assert found.why_not("add_files") == "Update 02 is not signed. Load its signed pages."
    assert found.left_out is not None
    assert found.left_out.detail == "Update 02 is not signed. Load its signed pages."


def test_pages_of_another_backup_stop_every_task_but_restore(tmp_path: Path) -> None:
    backup, other = small_backup(updates=2), small_backup(updates=1, seed=b"o" * 32)

    found = load(export(tmp_path, *backup.signed, *other.updates[0].signed), PASSPHRASE).snapshot

    assert found.foreign_documents == 1
    assert found.newest == found.versions[2]
    assert found.why_not("restore") is None
    assert found.why_not("add_files") == "Pages of another backup are among these. Take them out."


def test_two_different_updates_with_the_same_number_are_told_apart(tmp_path: Path) -> None:
    found = load(export(tmp_path, *small_backup(updates=1, twice=True).signed), PASSPHRASE).snapshot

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
    updated: Loaded, state: VersionState, reason: str
) -> None:
    *before, last = updated.snapshot.versions
    versions = (*before, replace(last, state=state))

    found = replace(updated.snapshot, versions=versions, newest_works=False)

    assert found.why_not("restore") is None
    assert found.why_not("rebuild") == reason


def test_a_wrong_passphrase_leaves_it_locked_and_is_not_repeated(tmp_path: Path) -> None:
    wrong = " ".join(["marmalade"] * 23)

    loaded = load(export(tmp_path, *small_backup().signed), wrong)
    problem = loaded.snapshot.problem

    assert loaded.backup.phase == "locked"
    assert problem is not None
    assert problem.words == "This didn't open the backup"
    assert "You typed 23 words. Ethernity makes 12, 15, 18, 21 or 24." in problem.detail
    assert loaded.backup.why_not("restore") == "This didn't open the backup"
    assert "marmalade" not in repr(loaded.snapshot)


def test_unsigned_pages_open_only_after_they_were_allowed(tmp_path: Path) -> None:
    backup = small_backup(updates=1)
    frames = (*backup.original.pages, *backup.updates[0].pages)
    loaded = load(export(tmp_path, *frames), PASSPHRASE)

    problem = loaded.snapshot.problem
    assert problem is not None
    assert problem.words == "These pages are not signed"
    assert "allow_unsigned" in [way.key for way in problem.ways]

    loaded.backup.allow_unsigned_pages(True)
    assert loaded.backup.phase == "reading"
    found = loaded.read()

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

    problem = loaded.snapshot.problem
    assert problem is not None
    assert problem.words == "The signature does not belong to these pages"

    loaded.backup.allow_unsigned_pages(True)
    found = loaded.read()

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
    assert loaded.backup.why_not("restore") == "These pages are not signed"

    loaded.backup.use_signatures(**{kind: text})
    assert loaded.backup.phase == "reading"
    assert loaded.read().status == "signed, unlocked"

    loaded.backup.use_signatures()
    assert loaded.read().signatures == "missing"


def test_only_one_file_of_signatures_is_taken(tmp_path: Path) -> None:
    backup = OpenBackup()
    backup.load(BackupSource.from_paths([tmp_path]))

    with pytest.raises(ValueError, match="Choose one file with signatures, not two."):
        backup.use_signatures(text=Path("a.txt"), codes=Path("b.txt"))


def test_allowing_unsigned_pages_changes_nothing_for_signed_ones(single: Loaded) -> None:
    single.backup.allow_unsigned_pages(True)
    try:
        assert single.backup.phase == "open"
        assert not single.snapshot.unsigned
    finally:
        single.backup.allow_unsigned_pages(False)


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

    assert loaded.backup.phase == "failed"
    assert loaded.snapshot.problem is not None
    assert (loaded.snapshot.problem.words, loaded.snapshot.problem.detail) == (words, detail)
    assert loaded.backup.why_not("restore") == words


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

    loaded.backup.allow_unsigned_pages(True)
    problem = loaded.read().problem

    assert problem is not None
    assert problem.words == "This is too much to open at once"
    assert "Unlocking it takes more work than Ethernity allows." in problem.detail
    assert loaded.backup.why_not("restore") == "This is too much to open at once"


def test_a_file_without_codes_is_not_a_backup(tmp_path: Path) -> None:
    folder = tmp_path / "photos"
    folder.mkdir()
    (folder / "holiday.png").write_bytes(b"not a picture")

    problem = load(BackupSource.from_paths([folder])).snapshot.problem

    assert problem is not None
    assert problem.words == "These pages can't be read"


def test_text_that_is_not_recovery_text_says_so() -> None:
    problem = load(BackupSource("text", text="to be or not to be")).snapshot.problem

    assert problem is not None
    assert problem.words == "This text can't be read"


def test_a_folder_that_is_gone_says_so(tmp_path: Path) -> None:
    problem = load(BackupSource("folder", (tmp_path / "gone",))).snapshot.problem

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
        problem = load(BackupSource("files", (file if inside else folder,))).snapshot.problem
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
    assert loaded.backup.phase == "locked"
    assert loaded.snapshot.problem is None
    assert loaded.snapshot.needs == "1 more shard needed: 2 or 3"
    assert [sheet.words for sheet in loaded.snapshot.sheets] == [
        "Shard 1 of 3",
        "Shard 1 of another backup",
    ]

    loaded.backup.add_sheets([two])
    loaded.read()
    assert loaded.backup.phase == "open"
    state = RestoreRequest()
    loaded.backup.activate("restore", state)
    assert state.recovery_payload_files == [one, two]


def test_a_file_of_sheets_that_is_not_there_is_named(tmp_path: Path) -> None:
    loaded = load(export(tmp_path, *small_backup().signed), None, tmp_path / "gone.pdf")

    assert loaded.backup.phase == "locked"
    assert [sheet.words for sheet in loaded.snapshot.sheets] == ["This file can't be opened"]


def test_sheets_of_an_update_unlock_the_whole_backup(tmp_path: Path) -> None:
    backup = small_backup(updates=1)
    sheet = codes(tmp_path, *backup.sheets(of=1)[:2], name="sheets.txt")

    loaded = load(export(tmp_path, *backup.signed), None, sheet)

    assert loaded.backup.phase == "open"
    assert loaded.snapshot.newest == loaded.snapshot.versions[1]


def test_a_wrong_sheet_among_the_pages_stops_the_unlocking(tmp_path: Path) -> None:
    backup, stranger = small_backup(), small_backup(seed=b"o" * 32)
    source = export(tmp_path, *backup.signed, *backup.sheets()[:2], stranger.sheets()[0])

    loaded = load(source)
    assert loaded.snapshot.problem is not None
    assert loaded.snapshot.problem.words == "A shard among these pages doesn't fit"

    loaded.backup.use_passphrase(PASSPHRASE)
    assert loaded.read().phase == "open"


def test_a_passphrase_takes_the_place_of_the_sheets_and_the_other_way_round(
    tmp_path: Path,
) -> None:
    backup = small_backup()
    sheet = codes(tmp_path, backup.sheets()[0], name="sheet.txt")
    signing = codes(tmp_path, backup.signing_sheets()[0], name="signing.txt")
    loaded = load(export(tmp_path, *backup.signed), None, sheet, signing)

    loaded.backup.use_passphrase(PASSPHRASE)
    assert loaded.backup.sheet_files == (signing,)

    loaded.backup.add_sheets([sheet])
    assert not loaded.backup.has_passphrase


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


def test_the_question_names_the_update_that_may_exist(updated: Loaded, single: Loaded) -> None:
    question = updated.snapshot.newest_question("add_files")

    assert question is not None
    assert updated.snapshot.next_update == "update 03"
    assert question.words == "Did you ever print an update 03?"
    assert question.said_last == "No, 02 is the last one"
    assert updated.snapshot.newest_question("restore") is None
    shards = updated.snapshot.newest_question("replace_recovery_docs")
    assert shards is not None
    assert shards.detail == "Load it first, so the new shards are made for all of it."
    first = single.snapshot.newest_question("rebuild")
    assert first is not None
    assert first.words == "Did you ever print an update 01?"
    assert single.snapshot.newest_question("replace_recovery_docs") is None


def test_the_user_can_say_that_nothing_newer_was_printed(updated: Loaded) -> None:
    assert updated.backup.asks_newest("add_files")
    assert not updated.backup.asks_newest("restore")

    updated.backup.say_newest_is_last()

    assert updated.backup.newest_answer == "said_last"
    assert updated.backup.answer_words == "You said 02 is the last one."
    assert not updated.backup.asks_newest("add_files")
    updated.backup.forget_answer()
    assert updated.backup.newest_answer is None


def test_the_question_waits_until_everything_that_is_loaded_can_be_used(updated: Loaded) -> None:
    original, _, last = updated.snapshot.versions
    versions = (replace(original, is_newest=True), replace(last, state="needs_earlier"))
    backup = opened_with(replace(updated.snapshot, versions=versions, newest_works=False))

    assert backup.why_not("add_files") is not None
    assert not backup.asks_newest("add_files")
    assert backup.snapshot is not None
    assert backup.snapshot.newest_question("add_files") is None


def test_only_the_fingerprint_of_the_newest_version_answers(updated: Loaded) -> None:
    versions = updated.snapshot.versions
    older, newest = versions[1].fingerprint or "", versions[2].fingerprint or ""

    assert not updated.backup.newest_matches(compare_fingerprint(older, versions))
    assert not updated.backup.newest_matches(compare_fingerprint(newest[:12], versions))
    assert updated.backup.newest_answer is None
    assert updated.backup.newest_matches(compare_fingerprint(newest, versions))
    assert updated.backup.newest_answer == "fingerprint"
    assert updated.backup.answer_words == "The fingerprint matches 02."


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
    updated: Loaded,
) -> None:
    original, middle, last = updated.snapshot.versions
    versions = (
        original,
        replace(middle, is_newest=True),
        replace(last, state="not_signed", is_newest=False),
    )
    backup = opened_with(replace(updated.snapshot, versions=versions, newest_works=False))

    assert not backup.newest_matches(compare_fingerprint(last.fingerprint or "", versions))
    assert backup.newest_matches(compare_fingerprint(middle.fingerprint or "", versions))


def test_the_answer_is_gone_when_a_newer_update_is_loaded(updated: Loaded) -> None:
    backup = opened_with(with_newest(updated.snapshot, 1))
    backup.say_newest_is_last()

    backup.add_pages([Path("page-2.pdf")])
    backup.store(backup.reading(), updated.snapshot)

    assert backup.phase == "open"
    assert backup.newest_answer is None
    assert backup.asks_newest("add_files")


def test_the_answer_stays_when_only_the_unlocking_changes(updated: Loaded) -> None:
    backup = opened_with(updated.snapshot)
    backup.say_newest_is_last()

    backup.add_sheets([Path("sheets.pdf")])
    assert backup.newest_answer is None
    backup.store(backup.reading(), updated.snapshot)

    assert backup.newest_answer == "said_last"


def test_an_update_that_was_just_made_answers_for_itself(updated: Loaded) -> None:
    backup = opened_with(with_newest(updated.snapshot, 1))
    backup.expect_newest(updated.snapshot.versions[2].fingerprint or "")
    assert backup.newest_answer is None

    backup.add_pages([Path("update-02.pdf")])
    backup.store(backup.reading(), updated.snapshot)

    assert backup.newest_answer == "fingerprint"


@pytest.fixture(scope="module")
def sealed(tmp_path_factory: pytest.TempPathFactory) -> Loaded:
    folder = tmp_path_factory.mktemp("sealed")
    return load(export(folder, *small_backup(sealed=True).signed), PASSPHRASE)


def test_a_sealed_backup_can_not_be_updated_or_get_new_sheets(sealed: Loaded) -> None:
    assert sealed.snapshot.sealed is True
    assert sealed.backup.why_not("restore") is None
    assert sealed.backup.why_not("add_files") == "This backup is sealed. It can't be updated."
    assert sealed.backup.why_not("replace_recovery_docs") == (
        "This backup is sealed. New shards need its signing-key shards."
    )


def test_a_sealed_backup_gets_new_sheets_with_its_signing_key_sheets(tmp_path: Path) -> None:
    backup = small_backup(sealed=True)
    one, two = (
        codes(tmp_path, sheet, name=f"signing-{number}.txt")
        for number, sheet in enumerate(backup.signing_sheets(), start=1)
    )
    loaded = load(export(tmp_path, *backup.signed), PASSPHRASE, one)
    assert loaded.backup.why_not("replace_recovery_docs") == (
        "This backup is sealed. 1 more signing-key shard needed: 2."
    )

    loaded.backup.add_sheets([two], keep_passphrase=True)
    loaded.read()

    assert loaded.backup.why_not("replace_recovery_docs") is None
    state = ReplacementRecoveryRequest()
    loaded.backup.activate("replace_recovery_docs", state)
    assert state.signing_key_recovery_payload_files == [one, two]
    assert state.recovery_payload_files == []


def test_a_wrong_signing_key_sheet_among_the_pages_stops_only_new_sheets(sealed: Loaded) -> None:
    backup, stranger = small_backup(sealed=True), small_backup(seed=b"o" * 32)
    target = SheetTarget(backup.original.doc_hash, backup.original.signer)
    among_pages = SheetsIn((*backup.signing_sheets(), stranger.signing_sheets()[0]))

    found = replace(sealed.snapshot, sheets=check_sheets([among_pages], [target]))

    assert found.why_not("replace_recovery_docs") == (
        "A signing-key shard among these pages doesn't fit. Move it out of the folder."
    )
    assert found.why_not("restore") is None


@pytest.mark.parametrize(
    ("task", "make", "run"),
    [
        ("add_files", AddFilesRequest, add_files),
        ("replace_recovery_docs", ReplacementRecoveryRequest, replace_recovery_docs),
        ("rebuild", RebuildRequest, rebuild),
    ],
)
def test_a_task_runs_with_a_wrong_sheet_loaded_beside_enough_right_ones(
    tmp_path: Path, wrong_sheet: Loaded, task: OpenTask, make, run
) -> None:
    backup = wrong_sheet.backup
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
    assert result.output_paths and all(path.is_file() for path in result.output_paths)


def test_new_sheets_for_a_sealed_backup_with_a_wrong_signing_key_sheet_loaded(
    tmp_path: Path,
) -> None:
    backup, stranger = small_backup(sealed=True), small_backup(seed=b"o" * 32)
    right = codes(tmp_path, *backup.signing_sheets(), name="signing.txt")
    wrong = codes(tmp_path, stranger.signing_sheets()[0], name="wrong.txt")
    loaded = load(export(tmp_path, *backup.signed), PASSPHRASE, right, wrong)
    assert loaded.backup.why_not("replace_recovery_docs") is None
    state = ReplacementRecoveryRequest(output_dir=tmp_path / "out")

    loaded.backup.activate("replace_recovery_docs", state)

    assert state.signing_key_recovery_payload_files == [right]
    result = replace_recovery_docs(state)
    assert result.output_paths and all(path.is_file() for path in result.output_paths)


def test_a_loaded_sheet_of_another_set_does_not_stop_a_rebuild(single: Loaded) -> None:
    backup = small_backup()
    target = SheetTarget(backup.original.doc_hash, backup.original.signer)
    right = SheetsIn(backup.sheets()[:2], Path("right.pdf"))
    other = SheetsIn(backup.sheets()[2:], Path("other-set.pdf"))

    found = replace(single.snapshot, form="folder", sheets=check_sheets([right, other], [target]))

    assert [sheet.fits for sheet in found.sheets] == [True, True, False]
    assert found.why_not("rebuild") is None


def test_sheets_among_the_pages_are_counted_when_a_passphrase_opened_it(scanned: Loaded) -> None:
    count = scanned.snapshot.sheet_count("passphrase", among_pages_only=True)

    assert count is not None
    assert (count.loaded, count.needed, count.total) == ((1, 2), 2, 3)
    assert not scanned.snapshot.rebuild_prints_passphrase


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
def test_rebuild_needs_all_or_none_of_the_sheets(single: Loaded, make, reason: str | None) -> None:
    backup = small_backup()
    target = SheetTarget(backup.original.doc_hash, backup.original.signer)
    sheets = check_sheets([SheetsIn(make(backup))], [target])

    found = replace(single.snapshot, form="folder", sheets=sheets)

    assert found.why_not("rebuild") == reason
    assert found.why_not("add_files") is None


def test_a_task_gets_the_backup_in_its_own_fields(scanned: Loaded) -> None:
    source = scanned.backup.source
    assert source is not None
    folder = source.paths[0]
    restore, rebuild = RestoreRequest(), RebuildRequest()

    scanned.backup.activate("restore", restore)
    session = restore.recovery_session
    assert restore.source_paths == [folder]
    assert restore.passphrase == PASSPHRASE

    scanned.backup.activate("rebuild", rebuild)

    assert restore.passphrase is None and not restore.source_paths
    assert (rebuild.backup_folder, rebuild.source_paths) == (folder, [])
    assert restore.recovery_session is not session
    assert rebuild.recovery_session is session


def test_a_task_gets_the_answer_about_the_newest_version(updated: Loaded) -> None:
    state = AddFilesRequest()
    updated.backup.activate("add_files", state)
    assert (state.allow_stale_head, state.expected_head_doc_hash) == (False, None)

    updated.backup.say_newest_is_last()
    updated.backup.activate("add_files", state)
    assert (state.allow_stale_head, state.expected_head_doc_hash) == (True, None)

    versions = updated.snapshot.versions
    updated.backup.newest_matches(compare_fingerprint(versions[2].fingerprint or "", versions))
    updated.backup.activate("add_files", state)
    assert (state.allow_stale_head, state.expected_head_doc_hash) == (
        False,
        versions[2].fingerprint,
    )


def test_new_sheets_for_a_single_document_need_no_answer(single: Loaded) -> None:
    state = ReplacementRecoveryRequest()

    single.backup.activate("replace_recovery_docs", state)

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


def test_an_inactive_tab_drops_its_secrets_and_keeps_its_choices() -> None:
    backup, state = OpenBackup(), AddFilesRequest(input_paths=[Path("new.txt")])
    backup.load(BackupSource("text", text=small_backup().original.text))
    backup.use_passphrase(PASSPHRASE)
    backup.activate("add_files", state)
    session = state.recovery_session
    text = state.parsed_recovery_text()
    state.store_review(
        state.assessment_key(),
        AddFilesAssessment(request=state, issues=(AddFilesIssue("INPUT", "Missing file"),)),
    )
    assert state.has_review

    backup.activate("restore", RestoreRequest())

    assert state.passphrase is None and state.recovery_text is None
    assert state.recovery_session is not session
    assert state.recovery_session.scans is None
    assert not state.has_review
    assert state.input_paths == [Path("new.txt")]
    backup.activate("add_files", state)
    assert state.passphrase == PASSPHRASE
    assert state.recovery_session is session
    assert state.parsed_recovery_text() is not text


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

    assert previous.passphrase is None and previous.recovery_text is None
    assert previous.recovery_session is not session
    assert current.passphrase == PASSPHRASE and current.recovery_session is session
    assert (current.paper_size, current.update_mode) == ("LETTER", UpdateMode.INCREMENTAL)
    backup.activate("restore", app.tasks.restore)
    assert current.passphrase is None and current.recovery_session is not session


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
    assert previous.passphrase is None and previous.recovery_text is None
    assert app.tasks.restore.passphrase is None
    backup.activate("restore", app.tasks.restore)
    assert app.tasks.restore.passphrase == PASSPHRASE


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


def test_secrets_are_not_shown_when_something_is_printed(single: Loaded) -> None:
    text = small_backup().original.text
    source = BackupSource("text", text=text)
    backup = OpenBackup()
    backup.load(source)
    backup.use_passphrase(PASSPHRASE)

    shown = "".join(map(repr, (source, backup, backup.reading(), single.snapshot)))

    assert PASSPHRASE not in shown
    assert text[20:60] not in shown
    assert "legal/will.txt" not in shown
