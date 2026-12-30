"""What Restore offers for an opened backup, and what it restores."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from ethernity.app.desk.held_work import held_work
from ethernity.app.desk.opening.backup_snapshot import Signatures
from ethernity.app.desk.opening.open_backup import (
    BackupSource,
    LoadedVersion,
    OpenBackup,
    OpenBackupSnapshot,
    read_backup,
)
from ethernity.app.desk.panels.restore_facts import (
    check_restore_folder,
    chosen_version,
    files_inside,
    find_files,
    new_restore_folder,
    restore_choices,
    restore_folder_in,
    restore_readiness,
    restore_to_run,
    step_restore_choice,
)
from ethernity.app.desk.preferences import SettingsTaskState
from ethernity.formats.extension_mode import UpdateMode
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.restore.service import RestoreRequest, restore
from tests.support.backups import FILES, PASSPHRASE, UPDATES, small_backup, write_codes


def opened(source: BackupSource, *, passphrase: str | None, allow_unsigned=False) -> OpenBackup:
    backup = OpenBackup()
    backup.load(source)
    backup.use_passphrase(passphrase)
    backup.allow_unsigned_pages(allow_unsigned)
    reading = backup.reading()
    backup.store(reading, read_backup(reading))
    return backup


def snapshot_of(backup: OpenBackup) -> OpenBackupSnapshot:
    assert backup.snapshot is not None
    return backup.snapshot


@pytest.fixture
def updated(tmp_path: Path) -> OpenBackup:
    """An original with two updates."""

    path = tmp_path / "codes.txt"
    write_codes(path, small_backup(updates=2).signed)
    return opened(BackupSource("export", (path,)), passphrase=PASSPHRASE)


@pytest.fixture(scope="module")
def unsigned(tmp_path_factory: pytest.TempPathFactory) -> OpenBackup:
    """An original with an update, both without signatures, and allowed."""

    path = tmp_path_factory.mktemp("unsigned") / "codes.txt"
    write_codes(path, [page for one in small_backup(updates=1).documents for page in one.pages])
    source = BackupSource("export", (path,))
    return opened(source, passphrase=PASSPHRASE, allow_unsigned=True)


def restore_from(backup: OpenBackup, folder: Path | None = None) -> RestoreRequest:
    state = RestoreRequest(output_path=folder)
    backup.activate("restore", state)
    return state


def written(folder: Path) -> dict[str, bytes]:
    return {
        path.relative_to(folder).as_posix(): path.read_bytes()
        for path in folder.rglob("*")
        if path.is_file()
    }


def test_the_newest_version_is_restored_unless_another_is_chosen(
    updated: OpenBackup, tmp_path: Path
) -> None:
    state = restore_from(updated, tmp_path / "out")

    result = restore(restore_to_run(state, snapshot_of(updated)))

    assert written(tmp_path / "out") == {**FILES, **UPDATES[0], **UPDATES[1]}
    assert result.trust_basis == "internally_consistent"


@pytest.mark.parametrize(
    ("index", "files"), [(0, FILES), (1, {**FILES, **UPDATES[0]})], ids=["original", "update 01"]
)
def test_an_older_version_can_be_restored(
    updated: OpenBackup, tmp_path: Path, index: int, files: dict[str, bytes]
) -> None:
    assert updated.choose_version(index) is None
    state, snapshot = restore_from(updated, tmp_path / "out"), snapshot_of(updated)
    state.expected_head_doc_hash = snapshot.versions[2].fingerprint

    restore(restore_to_run(state, snapshot))

    assert written(tmp_path / "out") == files
    assert chosen_version(state, snapshot) == snapshot.versions[index]
    assert len(snapshot.versions) == 3


def test_unsigned_pages_restore_the_original_and_say_so(
    unsigned: OpenBackup, tmp_path: Path
) -> None:
    state, snapshot = restore_from(unsigned, tmp_path / "out"), snapshot_of(unsigned)

    refused = unsigned.choose_version(1)
    ready = restore_readiness(state, unsigned, None)
    result = restore(restore_to_run(state, snapshot))

    assert refused == "Update 01: needs signatures."
    assert ready.detail == ("Update 01 is left out. Nobody can tell if these pages were changed")
    assert written(tmp_path / "out") == FILES
    assert result.trust_basis == "unauthenticated"


@pytest.mark.parametrize(
    ("signatures", "words"),
    [
        ("missing", "Nobody can tell if these pages were changed"),
        ("wrong", "The signature does not belong to these pages"),
    ],
)
def test_a_wrong_signature_is_not_called_a_missing_one(
    updated: OpenBackup, tmp_path: Path, signatures: Signatures, words: str
) -> None:
    backup = OpenBackup()
    backup.load(BackupSource("files", (Path("page.pdf"),)))
    found = replace(snapshot_of(updated), signatures=signatures, unsigned=True)
    backup.store(backup.reading(), found)

    ready = restore_readiness(RestoreRequest(output_path=tmp_path), backup, None)

    assert (ready.blocks, ready.detail) == (False, words)


def test_a_version_before_a_gap_can_be_restored(tmp_path: Path) -> None:
    backup = small_backup(updates=2, mode=UpdateMode.INCREMENTAL)
    frames = (*backup.original.signed, *backup.updates[1].signed)
    source = BackupSource("export", (write_codes(tmp_path / "codes.txt", frames),))
    found = opened(source, passphrase=PASSPHRASE)
    state = restore_from(found, tmp_path / "out")

    ready = restore_readiness(state, found, None)
    restore(restore_to_run(state, snapshot_of(found)))

    assert (ready.blocks, ready.detail) == (False, "Update 02 is left out")
    assert written(tmp_path / "out") == FILES


def test_sheets_that_can_not_be_used_do_not_stop_the_right_ones(tmp_path: Path) -> None:
    backup, stranger = small_backup(), small_backup(seed=b"o" * 32)
    found = OpenBackup()
    found.load(BackupSource("export", (write_codes(tmp_path / "codes.txt", backup.signed),)))
    junk = tmp_path / "junk.txt"
    junk.write_text("hello", encoding="utf-8")
    sheets = {
        "right": backup.sheets()[:2],
        "another-backup": stranger.sheets()[:1],
        "another-set": backup.sheets()[2:],
        "signing": backup.signing_sheets()[:1],
    }
    files = [write_codes(tmp_path / f"{name}.txt", frames) for name, frames in sheets.items()]
    found.add_sheets([*files, junk])
    found.store(found.reading(), read_backup(found.reading()))
    state = restore_from(found, tmp_path / "out")
    assert not restore_readiness(state, found, None).blocks

    restore(restore_to_run(state, snapshot_of(found)))

    assert written(tmp_path / "out") == FILES


def test_sheets_among_the_pages_are_enough_to_restore(tmp_path: Path) -> None:
    backup = small_backup()
    pages = write_codes(tmp_path / "codes.txt", (*backup.signed, *backup.sheets()[:2]))
    found = opened(BackupSource("export", (pages,)), passphrase=None)
    state = restore_from(found, tmp_path / "out")

    restore(restore_to_run(state, snapshot_of(found)))

    assert written(tmp_path / "out") == FILES


def test_an_unloaded_version_leaves_the_current_choice_alone(updated: OpenBackup) -> None:
    assert updated.choose_version(0) is None
    assert updated.choose_version(99) == "It isn't loaded."
    state = restore_from(updated)
    assert state.target == "original"

    assert updated.choose_version(2) is None
    updated.activate("restore", state)
    assert (state.target, state.extension_index) == ("latest", None)


def test_only_the_same_backup_keeps_the_chosen_version_across_tabs(updated: OpenBackup) -> None:
    assert updated.choose_version(1) is None
    state = restore_from(updated)
    assert state.extension_index == 1

    other = AddFilesRequest()
    updated.activate("add_files", other)
    assert (state.target, state.extension_index) == ("latest", None)
    updated.activate("restore", state)
    assert state.extension_index == 1

    updated.activate("add_files", other)
    updated.close()
    assert held_work({"restore": state, "add_files": other}, SettingsTaskState()) == ()
    updated.load(BackupSource("files", (Path("other.pdf"),)))
    updated.activate("restore", state)
    assert (state.target, state.extension_index) == ("latest", None)


def version_with(*files: tuple[str, int]) -> LoadedVersion:
    return LoadedVersion(index=0, name="original", state="usable", fingerprint="aa", files=files)


def test_every_folder_of_a_version_can_be_listed() -> None:
    inside = files_inside(
        version_with(("b.txt", 10), ("letters/old/one.md", 40), ("letters/two.md", 80))
    )

    assert not inside.many
    listed = {folder: [row.key for row in rows] for folder, rows in inside.listed.items()}
    assert listed == {
        "": ["letters", "b.txt"],
        "letters": ["letters/old", "letters/two.md"],
        "letters/old": ["letters/old/one.md"],
    }
    top = {row.name: (row.size, row.count) for row in inside.rows}
    assert top == {"letters": (120, 2), "b.txt": (10, None)}
    # An open folder gets no bar: its files have their own.
    shares = {row.key: row.share for rows in inside.listed.values() for row in rows}
    assert shares == {
        "letters": None,
        "letters/old": None,
        "b.txt": 0.125,
        "letters/two.md": 1,
        "letters/old/one.md": 0.5,
    }


def test_interleaved_folders_keep_the_order_and_totals_of_their_first_entries() -> None:
    version = version_with(
        ("initial", 0),
        ("z/plain", 10),
        ("a/inside", 12),
        ("last", 3),
        ("z/sub/b", 4),
        ("z/sub/a", 0),
    )
    inside = files_inside(version)

    assert tuple(inside.listed) == ("", "z", "z/sub", "a")
    assert [(row.key, row.folder, row.size, row.count) for row in inside.rows] == [
        ("z", True, 14, 3),
        ("a", True, 12, 1),
        ("initial", False, 0, None),
        ("last", False, 3, None),
    ]
    assert [row.name for row in inside.listed["z"]] == ["sub", "plain"]
    assert [(row.name, row.share) for row in inside.listed["z/sub"]] == [("b", 4 / 12), ("a", 0)]


def test_an_empty_version_keeps_the_root_and_zero_bytes_have_no_bar() -> None:
    assert files_inside(version_with()).listed == {"": ()}
    empty = files_inside(version_with(("empty", 0), ("dir/empty", 0)))
    assert all(row.share is None for rows in empty.listed.values() for row in rows)


def test_of_many_files_the_folders_are_compared() -> None:
    files = [(f"letters/{number}.md", 10) for number in range(30)]
    inside = files_inside(version_with(*files, ("will.pdf", 150)))

    assert inside.many
    assert [(row.key, row.share) for row in inside.rows] == [("letters", 1), ("will.pdf", 0.5)]


def test_a_file_is_found_by_a_part_of_its_name() -> None:
    version = version_with(("letters/A-one.md", 10), ("a-two.md", 20), ("a/three.md", 40))

    found = find_files(version, "a-")

    assert [(row.key, row.name, row.share) for row in found] == [
        ("letters/A-one.md", "A-one.md", 0.5),
        ("a-two.md", "a-two.md", 1),
    ]
    assert len(find_files(version, "")) == 3


def test_an_empty_folder_is_used_and_in_any_other_a_new_one_is_made(tmp_path: Path) -> None:
    empty, full = tmp_path / "empty", tmp_path / "full"
    empty.mkdir()
    (full / "restored-files").mkdir(parents=True)

    assert restore_folder_in(empty) == empty
    assert restore_folder_in(full) == full / "restored-files-2"
    assert restore_folder_in(tmp_path / "gone") == tmp_path / "gone" / "restored-files"


def test_a_new_folder_is_offered_and_does_not_count_as_a_choice(tmp_path: Path) -> None:
    (tmp_path / "restored-files").mkdir()
    state, defaults = RestoreRequest(), SettingsTaskState()

    state.take_default_folder(new_restore_folder(tmp_path))
    assert state.output_path == tmp_path / "restored-files-2"
    assert held_work({"restore": state}, defaults) == ()

    state.output_path = tmp_path / "mine"
    state.take_default_folder(new_restore_folder(tmp_path))
    assert state.output_path == tmp_path / "mine"
    assert held_work({"restore": state}, defaults) != ()


def test_an_opened_backup_is_held(updated: OpenBackup) -> None:
    held = held_work({"restore": restore_from(updated)}, SettingsTaskState())

    assert [work.words for work in held] == ["an opened backup, a typed passphrase"]


@pytest.mark.parametrize(
    ("make", "words"),
    [
        (lambda folder: None, None),
        (lambda folder: folder.mkdir(), None),
        (lambda folder: write_codes(folder / "old.txt", ()), "there are files in it already"),
        (lambda folder: folder.write_text("file"), "this is a file, not a folder"),
    ],
    ids=["new", "empty", "not empty", "a file"],
)
def test_the_folder_has_to_be_new_or_empty(tmp_path: Path, make, words: str | None) -> None:
    make(tmp_path / "out")

    issue = check_restore_folder(tmp_path / "out")

    problem = issue.message if issue is not None and issue.severity == "error" else None
    assert problem == words


def test_readiness_names_the_next_thing_to_do(updated: OpenBackup, tmp_path: Path) -> None:
    state, backup = RestoreRequest(), OpenBackup()
    assert restore_readiness(state, backup, None).words == "Open a backup first"

    backup.load(BackupSource("files", (Path("page.pdf"),)))
    assert restore_readiness(state, backup, None).words == "Reading the pages"

    locked = OpenBackupSnapshot(phase="locked", form="files", signatures="verified", documents=1)
    backup.store(backup.reading(), locked)
    waiting = restore_readiness(state, backup, None)
    assert (waiting.words, waiting.blocks) == ("Unlock it first", True)
    assert waiting.detail == "Type the passphrase or load shards"

    assert restore_readiness(state, updated, None).words == "Choose a folder"
    state.output_path = tmp_path
    ready = restore_readiness(state, updated, None)
    assert (ready.words, ready.kind, ready.blocks) == ("5 files, 34 B", "ready", False)


def test_a_folder_that_can_not_be_used_has_a_way_out(updated: OpenBackup, tmp_path: Path) -> None:
    write_codes(tmp_path / "old.txt", ())

    stuck = restore_readiness(
        RestoreRequest(output_path=tmp_path), updated, check_restore_folder(tmp_path)
    )

    assert (stuck.words, stuck.detail) == ("Can't save here", "there are files in it already")
    assert stuck.way_out is not None
    assert stuck.way_out.key == "change_folder"


def test_a_version_that_can_not_be_used_any_more_has_to_be_chosen_again(
    updated: OpenBackup,
) -> None:
    assert updated.choose_version(1) is None
    state, snapshot = restore_from(updated), snapshot_of(updated)
    without = replace(snapshot, versions=(snapshot.versions[0], snapshot.versions[2]))

    assert chosen_version(state, without) is None
    with pytest.raises(ValueError, match="Choose a version"):
        restore_to_run(state, without)


def test_unsigned_pages_are_allowed_by_a_step_and_only_when_that_matters(
    updated: OpenBackup,
) -> None:
    backup = OpenBackup()
    assert restore_choices(backup) == ()
    backup.load(BackupSource("text", text="typed"))

    row, signatures, source = restore_choices(backup)
    assert (row.value, row.can_go_down, row.can_go_up) == ("don't allow", False, True)
    assert (signatures.value, source.value, source.kind) == ("the backup", "typed text", "pick")

    assert step_restore_choice(backup, row.key, 1) is None
    row, *_ = restore_choices(backup)
    assert (row.value, row.changed, row.can_go_up) == ("allow", True, False)
    assert step_restore_choice(backup, "source", 1) is not None

    row, *_ = restore_choices(updated)
    assert (row.value, row.can_go_up) == ("all are signed", False)
