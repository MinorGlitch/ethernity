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

import hashlib
import io
from pathlib import Path

import pytest

from ethernity.extensions import ReconstructedFile
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.add_files.scope import load_selected_scope, summarize_scope_diff


def _reconstructed_file(path: str, data: bytes, *, mtime: int | None) -> ReconstructedFile:
    return ReconstructedFile(
        path=path,
        size=len(data),
        sha256=hashlib.sha256(data).digest(),
        mtime=mtime,
        data=data,
    )


@pytest.mark.parametrize("as_directory", [True, False], ids=["directory", "input"])
def test_changes_only_include_the_selected_file_and_subtree(
    tmp_path: Path, as_directory: bool
) -> None:
    selected = tmp_path / "docs" / "nested"
    selected.mkdir(parents=True)
    note = tmp_path / "note.txt"
    note.write_bytes(b"unchanged")
    item = selected / "item.txt"
    item.write_bytes(b"new")
    (selected / "extra.txt").write_bytes(b"added")
    request = AddFilesRequest(input_paths=[note], base_dir=tmp_path)
    if as_directory:
        request.input_dirs = [selected]
    else:
        request.input_paths.append(selected)

    scope = load_selected_scope(request)
    assert scope is not None
    assert scope.exact_paths == ("note.txt",)
    assert scope.directory_prefixes == ("docs/nested",)
    current = (
        _reconstructed_file("note.txt", b"unchanged", mtime=int(note.stat().st_mtime)),
        _reconstructed_file("docs/nested/item.txt", b"old", mtime=int(item.stat().st_mtime)),
        _reconstructed_file("docs/nested/missing.txt", b"gone", mtime=None),
        _reconstructed_file("docs/nested-other/item.txt", b"outside", mtime=None),
        _reconstructed_file("outside.txt", b"outside", mtime=None),
    )
    diff = summarize_scope_diff(current, scope)
    assert diff.new_paths == ("docs/nested/extra.txt",)
    assert diff.changed_paths == ("docs/nested/item.txt",)
    assert diff.unchanged_paths == ("note.txt",)
    assert diff.missing_paths == ("docs/nested/missing.txt",)
    assert not diff.ambiguous_path_aliases


def test_load_selected_scope_rejects_symlinks_before_resolving_selectors(tmp_path: Path) -> None:
    source = tmp_path / "source.txt"
    source.write_bytes(b"selected")
    link = tmp_path / "link.txt"
    try:
        link.symlink_to(source)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"symlinks unavailable: {exc}")

    with pytest.raises(ValueError, match="input path must not be a symlink"):
        load_selected_scope(AddFilesRequest(input_paths=[link], base_dir=tmp_path))


def test_exact_file_path_alias_without_base_dir(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "a.txt").write_bytes(b"new")
    scope = load_selected_scope(
        AddFilesRequest(input_paths=[docs / "a.txt"], use_saved_base_dir=False)
    )
    assert scope is not None
    diff = summarize_scope_diff((_reconstructed_file("docs/a.txt", b"old", mtime=1),), scope)
    assert diff.new_paths == ("a.txt",)
    assert not diff.missing_paths
    assert diff.ambiguous_path_aliases == (("a.txt", "docs/a.txt"),)


def test_stdin_does_not_select_an_existing_file(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("stdin payload"))
    scope = load_selected_scope(AddFilesRequest(input_paths=[Path("-")], use_saved_base_dir=False))
    assert scope is not None
    assert scope.base_dir_arg is None
    assert not scope.exact_paths and not scope.directory_prefixes
    (item,) = scope.input_files
    assert (item.relative_path, item.data) == ("data.txt", b"stdin payload")


def test_load_selected_scope_does_not_reserve_backup_output_names(tmp_path: Path) -> None:
    nested = tmp_path / "extensions" / "01"
    nested.mkdir(parents=True)
    (tmp_path / "qr_document.pdf").write_bytes(b"a selected document")
    (nested / "notes.txt").write_bytes(b"nested selected content")

    scope = load_selected_scope(AddFilesRequest(input_dirs=[tmp_path], base_dir=tmp_path))
    assert scope is not None
    assert {item.relative_path: item.data for item in scope.input_files} == {
        "qr_document.pdf": b"a selected document",
        "extensions/01/notes.txt": b"nested selected content",
    }
