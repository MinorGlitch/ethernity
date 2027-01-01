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

from __future__ import annotations

import os
import stat
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from ethernity.jobs.shared import outputs
from ethernity.jobs.shared.events import Destination, FilesWritten, Phase, event_session
from ethernity.jobs.shared.outputs import write_recovered_outputs

pytestmark = pytest.mark.portability


def entry(name: str, data: bytes = b"payload"):
    return SimpleNamespace(path=name), data


def test_directory_and_single_file_destinations_expand_home(tmp_path, set_home):
    set_home(tmp_path)
    folder = outputs.ensure_directory("~/vault", exist_ok=False)
    assert folder == tmp_path / "vault"
    assert folder.is_dir()

    written = write_recovered_outputs("~/vault/out.bin", [entry("ignored.txt")])
    assert written == (folder / "out.bin",)
    assert written[0].read_bytes() == b"payload"


@pytest.mark.skipif(os.name != "posix", reason="POSIX-only permission assertion")
def test_new_files_and_directories_are_private(tmp_path):
    folder = outputs.ensure_directory(tmp_path / "secure", exist_ok=False)
    path = folder / "payload.bin"
    write_recovered_outputs(str(path), [entry("a.txt")])
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_permission_hardening_failures_are_silent(tmp_path):
    with (
        mock.patch.object(outputs, "_is_posix", return_value=True),
        mock.patch.object(Path, "chmod", side_effect=OSError("denied")) as chmod,
    ):
        folder = outputs.ensure_directory(tmp_path / "secure", exist_ok=False)
        path = folder / "payload.bin"
        written = write_recovered_outputs(str(path), [entry("a.txt")])
    chmod.assert_any_call(0o700)
    chmod.assert_any_call(0o600)
    assert written == (path,)
    assert path.read_bytes() == b"payload"


def test_only_the_staging_folder_gets_new_permissions(tmp_path):
    with mock.patch.object(outputs, "_harden_dir_permissions") as harden:
        final, staging = outputs.prepare_backup_output_dir(tmp_path, "deadbeef")
    assert final == str(tmp_path / "backup-deadbeef")
    assert Path(staging).is_dir()
    harden.assert_called_once_with(Path(staging))


def test_a_single_file_can_be_recovered_to_stdout(capsysbinary):
    assert write_recovered_outputs(None, [entry("stdout.bin", b"\x00\xff")]) == ()
    assert capsysbinary.readouterr().out == b"\x00\xff"


@pytest.mark.parametrize(
    "entries,message",
    [
        ([], "no payloads to write"),
        ([entry("a.txt"), entry("b.txt")], "multiple files require --output"),
    ],
)
def test_stdout_requires_one_file(entries, message):
    with pytest.raises(ValueError, match=message):
        write_recovered_outputs(None, entries)


@pytest.mark.parametrize("existing", [False, True])
def test_single_file_keeps_its_path_in_a_directory(tmp_path, existing):
    folder = tmp_path / "vault"
    if existing:
        folder.mkdir()
    written = write_recovered_outputs(
        str(folder), [entry("nested/file.txt")], single_entry_output_is_directory=not existing
    )
    assert written == (folder / "nested/file.txt",)
    assert written[0].read_bytes() == b"payload"


@pytest.mark.parametrize("existing", [False, True])
def test_recovery_reports_progress_then_publishes_files_in_manifest_order(tmp_path, existing):
    destination = tmp_path / "restored"
    if existing:
        destination.mkdir()
    events = []
    entries = [entry("dir/b.txt", b"B"), entry("a.txt", b"A")]
    with event_session(events.append):
        written = write_recovered_outputs(str(destination), entries)

    assert written == (destination / "dir/b.txt", destination / "a.txt")
    assert [path.read_bytes() for path in written] == [b"B", b"A"]
    assert events == [
        Destination(destination.absolute()),
        FilesWritten(0, 2),
        FilesWritten(1, 2),
        FilesWritten(2, 2),
        Phase.SAVE,
    ]


def test_nonempty_directory_is_untouched(tmp_path):
    (tmp_path / "stale.txt").write_bytes(b"stale")
    (tmp_path / "kept.txt").write_bytes(b"old")
    with pytest.raises(ValueError, match="already exists and is not empty"):
        write_recovered_outputs(
            str(tmp_path), [entry("kept.txt", b"new"), entry("nested/fresh.txt")]
        )

    assert (tmp_path / "stale.txt").read_bytes() == b"stale"
    assert (tmp_path / "kept.txt").read_bytes() == b"old"
    assert not (tmp_path / "nested").exists()


@pytest.mark.parametrize("absolute", [False, True])
def test_unsafe_manifest_paths_are_rejected_before_publication(tmp_path, absolute):
    bad = str(tmp_path / "escape.txt") if absolute else "../escape.txt"
    folder = tmp_path / "recovered"
    with pytest.raises(ValueError, match="unsafe output path"):
        write_recovered_outputs(str(folder), [entry("ok.txt"), entry(bad)])
    assert not (tmp_path / "escape.txt").exists()
    assert not folder.exists()


def test_case_collisions_are_rejected_before_publication(tmp_path, monkeypatch):
    folder = tmp_path / "recovered"
    monkeypatch.setattr(outputs, "_is_directory_case_sensitive", lambda *_: False)
    with pytest.raises(ValueError, match="collide on this filesystem"):
        write_recovered_outputs(str(folder), [entry("Readme.txt"), entry("README.txt")])
    assert not folder.exists()
