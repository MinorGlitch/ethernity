"""Backup destinations are always parents, regardless of whether they exist."""

import os
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from ethernity.app.desk.readiness import backup_readiness
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.rebuild.request import RebuildRequest
from ethernity.jobs.shared.file_summary import display_path
from ethernity.jobs.shared.output_checks import check_save_folder
from ethernity.jobs.shared.outputs import (
    backup_output_path,
    commit_prepared_output_dir,
    discard_prepared_output_dir,
    prepare_backup_output_dir,
)
from ethernity.run import output
from ethernity.run.commands.backup import _confirm_backup
from ethernity.run.commands.rebuild import _confirm_rebuild

pytestmark = pytest.mark.portability


@pytest.mark.parametrize("destination", [None, ".", "~", "~/new/nested", "existing", "new"])
def test_backup_always_publishes_in_a_named_child(
    tmp_path, monkeypatch, set_home, destination
) -> None:
    monkeypatch.chdir(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    set_home(home)
    (tmp_path / "existing").mkdir()
    parent = Path(destination).expanduser() if destination is not None else Path(".")
    if parent.is_dir():
        (parent / "keep.txt").write_text("existing content")

    final, staging = prepare_backup_output_dir(destination, "deadbeef")

    assert Path(final) == parent / "backup-deadbeef"
    assert Path(staging).parent.resolve() == Path(final).parent.resolve()
    assert not Path(final).exists()
    (Path(staging) / "qr_document.pdf").write_bytes(b"staged document")
    commit_prepared_output_dir(staging, final)
    assert (Path(final) / "qr_document.pdf").read_bytes() == b"staged document"
    assert not Path(staging).exists()
    if (parent / "keep.txt").exists():
        assert (parent / "keep.txt").read_text() == "existing content"

    next_final, next_staging = prepare_backup_output_dir(destination, "feedbeef")
    assert Path(next_final) == parent / "backup-feedbeef"
    discard_prepared_output_dir(next_staging)
    assert Path(final).is_dir()
    assert not Path(next_final).exists()


@pytest.mark.parametrize("kind", ["directory", "file", "symlink"])
def test_existing_backup_is_never_overwritten(tmp_path, kind) -> None:
    final = backup_output_path(tmp_path, "deadbeef")
    if kind == "directory":
        final.mkdir()
        (final / "keep.txt").write_text("original")
    elif kind == "file":
        final.write_text("original")
    else:
        try:
            final.symlink_to(tmp_path / "missing", target_is_directory=True)
        except OSError:
            pytest.skip("Symlink creation unavailable")
    before = tuple(tmp_path.iterdir())

    with pytest.raises(ValueError, match="backup output already exists"):
        prepare_backup_output_dir(tmp_path, "deadbeef")

    assert tuple(tmp_path.iterdir()) == before
    if kind == "directory":
        assert (final / "keep.txt").read_text() == "original"
    elif kind == "file":
        assert final.read_text() == "original"
    else:
        assert final.is_symlink()


def _review_destination(state: BackupRequest | RebuildRequest):
    if isinstance(state, BackupRequest):
        show, label = _confirm_backup, "Save documents to"
    else:
        show, label = _confirm_rebuild, "Save rebuilt backup to"
    with patch.object(output, "confirm") as confirm:
        show(state, preview=True, yes=False)
    review = confirm.call_args.kwargs
    _, status, summary = next(row for row in review["sections"] if row[0] == label)
    return status, summary, review["issues"], review["warnings"]


@pytest.mark.parametrize("state_type", [BackupRequest, RebuildRequest])
@pytest.mark.parametrize("existing", [False, True])
def test_task_preview_names_the_child_without_parent_overwrite_warning(
    tmp_path, state_type, existing
) -> None:
    parent = tmp_path / "backups"
    if existing:
        parent.mkdir()
    status, summary, _, warnings = _review_destination(state_type(output_dir=parent))

    assert status == "ready"
    assert summary == display_path(parent / "backup-<id>")
    assert not any(warning.section == "output" for warning in warnings)
    assert parent.exists() is existing


@pytest.mark.parametrize("state_type", [BackupRequest, RebuildRequest])
@pytest.mark.parametrize("nested", [False, True])
def test_task_rejects_file_as_destination_parent(tmp_path, state_type, nested) -> None:
    file = tmp_path / "file.txt"
    file.write_text("keep")
    parent = file / "new" if nested else file
    status, _, issues, _ = _review_destination(state_type(output_dir=parent))
    assert any(issue.code == "BACKUP_DESTINATION_NOT_DIRECTORY" for issue in issues)
    assert status == "blocked"
    with pytest.raises((FileExistsError, NotADirectoryError)):
        prepare_backup_output_dir(parent, "deadbeef")
    assert file.read_text() == "keep"


def test_saving_in_an_existing_folder_needs_no_word(tmp_path) -> None:
    assert check_save_folder(tmp_path) is None


def test_a_save_folder_that_is_not_there_yet_will_be_made(tmp_path) -> None:
    issue = check_save_folder(tmp_path / "new" / "deep")

    assert issue is not None
    assert (issue.code, issue.severity) == ("SAVE_FOLDER_NEW", "info")
    assert not (tmp_path / "new").exists()


@pytest.mark.parametrize("inside", ["", "backups"])
def test_a_file_can_not_be_saved_into(tmp_path, inside) -> None:
    note = tmp_path / "note.txt"
    note.write_text("note")

    issue = check_save_folder(note / inside)

    assert issue is not None
    assert (issue.code, issue.severity) == ("SAVE_FOLDER_IS_A_FILE", "error")
    assert issue.message == "this is a file, not a folder"


@pytest.mark.parametrize(
    ("folder", "words"),
    [("locked", "this folder is read-only"), ("locked/new", "this folder can't be made here")],
)
def test_a_read_only_save_folder_is_refused(tmp_path, folder, words) -> None:
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o500)
    try:
        if os.access(locked, os.W_OK):
            pytest.skip("this user can write everywhere")
        issue = check_save_folder(tmp_path / folder)
    finally:
        locked.chmod(0o700)

    assert issue is not None
    assert (issue.code, issue.severity) == ("SAVE_FOLDER_READ_ONLY", "error")
    assert issue.message == words


@pytest.mark.parametrize("folder", ["drive", "drive/papers", "drive/a/b"])
@pytest.mark.parametrize("target", ["not plugged in", "drive"])
def test_a_link_that_leads_nowhere_can_not_be_saved_into(tmp_path, folder, target) -> None:
    try:
        (tmp_path / "drive").symlink_to(tmp_path / target)
    except (NotImplementedError, OSError) as exc:
        pytest.skip(f"links are unavailable: {exc}")

    issue = check_save_folder(tmp_path / folder)

    assert issue is not None
    assert (issue.code, issue.severity) == ("SAVE_FOLDER_DEAD_LINK", "error")
    assert issue.message == "this link leads to a folder that is not there"
    state = BackupRequest(input_paths=[Path("note.txt")], output_dir=tmp_path / folder)
    assert backup_readiness(state, None, issue).words == "Can't save here"
    assert check_save_folder(tmp_path / folder, must_be_new=True) is not None


@pytest.mark.parametrize("name", ["bad\0name", "x" * 5000])
def test_a_name_that_no_folder_can_have_is_refused(tmp_path, name) -> None:
    if len(name) > 255 and sys.platform == "win32":
        pytest.skip("Windows says that a name this long is not there")
    issue = check_save_folder(tmp_path / name)

    assert issue is not None
    assert (issue.code, issue.severity) == ("SAVE_FOLDER_BAD_NAME", "error")
    state = BackupRequest(input_paths=[Path("note.txt")], output_dir=tmp_path / name)
    assert backup_readiness(state, None, issue).words == "Can't save here"


def test_the_home_folder_of_nobody_can_not_be_saved_into(tmp_path) -> None:
    folder = Path("~no-such-user") / "papers"
    if Path(os.path.expanduser(folder)) != folder:
        pytest.skip("this system makes up a home folder for any name")

    issue = check_save_folder(folder)

    assert issue is not None
    assert (issue.code, issue.severity) == ("SAVE_FOLDER_NO_HOME", "error")
    assert issue.message == "there is no user with this name"
    state = BackupRequest(input_paths=[Path("note.txt")], output_dir=folder)
    assert state.destination().parent.is_absolute()
    # The last one is an answer about the folder that was chosen before.
    for check in (issue, None, check_save_folder(tmp_path / "new")):
        assert backup_readiness(state, None, check).words == "Can't save here"


def test_a_folder_that_must_be_new_may_not_be_there(tmp_path) -> None:
    taken = tmp_path / "replacement-recovery-docs"

    assert check_save_folder(taken, must_be_new=True) is None
    taken.mkdir()
    issue = check_save_folder(taken, must_be_new=True)

    assert issue is not None
    assert (issue.code, issue.severity) == ("SAVE_FOLDER_EXISTS", "error")
    assert issue.message == "it won't be replaced"
