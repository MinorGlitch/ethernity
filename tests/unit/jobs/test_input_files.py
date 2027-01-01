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

import io
import os
import sys
import tempfile
from pathlib import Path, PureWindowsPath
from unittest import mock

import pytest

from ethernity.jobs.shared import file_inputs
from ethernity.jobs.shared.events import FilesRead, event_session
from ethernity.jobs.shared.file_inputs import directory_root_label, load_input_files

pytestmark = pytest.mark.portability


@pytest.fixture
def folder():
    # Keep macOS's symlinked temporary ancestor. A load must accept it.
    with tempfile.TemporaryDirectory() as name:
        yield Path(name)


def _file(path: Path, data: bytes = b"data") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _link(path: Path, target: Path) -> Path:
    try:
        path.symlink_to(target, target_is_directory=target.is_dir())
    except OSError as exc:
        pytest.skip(f"symlinks unavailable: {exc}")
    return path


def test_directory_root_label_accepts_filesystem_root():
    label = directory_root_label(Path(Path.cwd().anchor or "/"))
    assert label and "/" not in label and "\\" not in label


def test_directory_root_label_windows_drive_fallback():
    with mock.patch.object(Path, "resolve", return_value=PureWindowsPath("C:\\")):
        assert directory_root_label(Path()) == "drive-c"


def test_recursive_selection_preserves_root_whitespace_and_reports_each_file(folder):
    name = " demo" if os.name == "nt" else " demo "
    root = folder / name
    paths = ["a.txt", *(f"nested/{i}.txt" for i in range(10))]
    for relative in paths:
        _file(root / relative)

    events = []
    with event_session(events.append):
        entries, base, origin, roots = load_input_files([], [root], None, allow_stdin=False)

    assert base == root.resolve()
    assert (origin, roots) == ("directory", [name])
    assert [entry.relative_path for entry in entries] == paths
    assert events == [FilesRead(i) for i in range(1, 12)] + [FilesRead(i, 11) for i in range(11)]


def test_directory_roots_preserve_duplicates_and_order(folder):
    directories = [
        _file(folder / name / "one.txt").parent for name in ("a/data", "b/files", "c/data")
    ]
    _, _, origin, roots = load_input_files([], directories, None, allow_stdin=False)
    assert (origin, roots) == ("directory", ["data", "files", "data"])


def test_mixed_origin_file_and_directory(folder):
    single = _file(folder / "single.txt")
    nested = _file(folder / "folder/nested.txt")
    _, _, origin, roots = load_input_files([single], [nested.parent], None, allow_stdin=False)
    assert (origin, roots) == ("mixed", ["folder"])


@pytest.mark.parametrize(
    "files,dirs,base,message",
    [
        (["f", "f"], [], None, "duplicate relative path"),
        (["f"], [], "other", "outside base dir"),
        ([], [], None, "no input files found"),
        ([], ["f"], None, "input dir is not a directory"),
    ],
)
def test_invalid_selections_fail_before_reading(folder, monkeypatch, files, dirs, base, message):
    monkeypatch.chdir(folder)
    _file(folder / "f")
    (folder / "other").mkdir()
    with pytest.raises(ValueError, match=message):
        load_input_files(files, dirs, base, allow_stdin=False)


@pytest.mark.parametrize("kind", ["file", "dir"])
def test_missing_input_names_its_kind(folder, kind):
    missing = [folder / "absent"]
    with pytest.raises(FileNotFoundError, match=f"input {kind} not found"):
        load_input_files(
            missing if kind == "file" else [],
            missing if kind == "dir" else [],
            None,
            allow_stdin=False,
        )


def test_input_path_not_a_file(folder):
    with (
        mock.patch.object(Path, "is_dir", return_value=False),
        pytest.raises(ValueError, match="input path is not a file"),
    ):
        load_input_files([folder], [], None, allow_stdin=False)


def test_rejects_symlinked_input_file(folder):
    link = _link(folder / "link", _file(folder / "target.txt"))
    with pytest.raises(ValueError, match="input path must not be a symlink"):
        load_input_files([link], [], None, allow_stdin=False)


def test_rejects_symlinked_input_dir(folder):
    target = folder / "target"
    target.mkdir()
    link = _link(folder / "link", target)
    with pytest.raises(ValueError, match="input dir must not be a symlink"):
        load_input_files([], [link], None, allow_stdin=False)


def test_rejects_symlinked_file_inside_input_dir(folder):
    root = folder / "input"
    root.mkdir()
    _link(root / "linked.txt", _file(folder / "outside.txt"))
    with pytest.raises(ValueError, match="input file must not be a symlink"):
        load_input_files([], [root], None, allow_stdin=False)


def test_rejects_symlinked_base_dir(folder):
    path = _file(folder / "target/file.txt")
    base = _link(folder / "base", path.parent)
    with pytest.raises(ValueError, match="base dir must not be a symlink"):
        load_input_files([path], [], base, allow_stdin=False)


@pytest.mark.parametrize("contents", [(b"abcde",), (b"abc", b"de")])
def test_exact_payload_limit_reads_all_files_in_order(folder, monkeypatch, contents):
    monkeypatch.setattr(file_inputs, "MAX_DECOMPRESSED_PAYLOAD_BYTES", 5)
    files = [_file(folder / f"{i}.bin", data) for i, data in enumerate(contents)]
    entries, _, origin, roots = load_input_files(files[::-1], [], None, allow_stdin=False)
    assert (origin, roots) == ("file", [])
    assert [(entry.relative_path, entry.data) for entry in entries] == [
        (file.name, data) for file, data in zip(files, contents, strict=True)
    ]


@pytest.mark.parametrize(
    "contents,limit,value",
    [
        ((b"abcde",), "MAX_DECOMPRESSED_PAYLOAD_BYTES", 4),
        ((b"abc", b"def"), "MAX_DECOMPRESSED_PAYLOAD_BYTES", 5),
        ((b"a", b"b"), "MAX_MANIFEST_FILES", 1),
    ],
)
def test_limits_are_checked_before_reading(folder, monkeypatch, contents, limit, value):
    files = [_file(folder / f"{i}.bin", data) for i, data in enumerate(contents)]
    monkeypatch.setattr(file_inputs, limit, value)
    with (
        mock.patch.object(file_inputs, "_read_planned_input_file") as read,
        pytest.raises(ValueError, match=limit),
    ):
        load_input_files(files, [], None, allow_stdin=False)
    read.assert_not_called()


def test_rejects_input_file_swapped_for_symlink_before_open(folder):
    path = _file(folder / "input.txt", b"original")
    target = _file(folder / "target.txt", b"target")
    real_open = os.open

    def swap_then_open(opened, flags):
        path.unlink()
        _link(path, target)
        return real_open(opened, flags)

    with (
        mock.patch.object(file_inputs.os, "open", side_effect=swap_then_open),
        pytest.raises(
            ValueError, match="input file must not be a symlink|input file changed while opening"
        ),
    ):
        load_input_files([path], [], None, allow_stdin=False)


@pytest.mark.parametrize(
    "allowed,message",
    [(False, "stdin input is not supported here"), (True, "stdin input is empty")],
)
def test_rejects_disallowed_or_empty_stdin(monkeypatch, allowed, message):
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    with pytest.raises(ValueError, match=message):
        load_input_files(["-"], [], None, allow_stdin=allowed)


def test_duplicate_relative_path_from_stdin(folder, monkeypatch):
    file = _file(folder / "data.txt")
    monkeypatch.setattr(sys, "stdin", io.StringIO("stdin-data"))
    with pytest.raises(ValueError, match="duplicate relative path 'data.txt'"):
        load_input_files([file, "-"], [], None, allow_stdin=True)


@pytest.mark.parametrize(
    "limit,value", [("MAX_MANIFEST_FILES", 1), ("MAX_DECOMPRESSED_PAYLOAD_BYTES", 5)]
)
def test_stdin_counts_toward_limits(folder, monkeypatch, limit, value):
    file = _file(folder / "one.bin", b"abc")
    monkeypatch.setattr(file_inputs, limit, value)
    monkeypatch.setattr(sys, "stdin", io.StringIO("def"))
    with pytest.raises(ValueError, match=limit):
        load_input_files([file, "-"], [], None, allow_stdin=True)


def test_commonpath_error_reports_different_roots(folder):
    files = [_file(folder / "left.txt"), _file(folder / "right.txt")]
    with (
        mock.patch.object(os.path, "commonpath", side_effect=ValueError("different drives")),
        pytest.raises(ValueError, match="different roots"),
    ):
        load_input_files(files, [], None, allow_stdin=False)


def test_invalid_utf8_relative_path_is_reported(folder):
    file = _file(folder / "file.txt")
    with (
        mock.patch.object(file_inputs, "normalize_path", side_effect=ValueError("invalid utf8")),
        pytest.raises(ValueError, match="not valid UTF-8"),
    ):
        load_input_files([file], [], None, allow_stdin=False)
