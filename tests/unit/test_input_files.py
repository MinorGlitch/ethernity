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
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ethernity.workflows.shared import file_inputs
from ethernity.workflows.shared.file_inputs import directory_root_label, load_input_files


class _FakeProgress:
    def __init__(self) -> None:
        self._next_id = 0
        self.events: list[tuple[str, object]] = []

    def add_task(self, description: str, total=None) -> int:
        self._next_id += 1
        self.events.append(("add", (description, total)))
        return self._next_id

    def update(self, task_id: int, **kwargs) -> None:
        self.events.append(("update", (task_id, kwargs)))

    def refresh(self) -> None:
        self.events.append(("refresh", None))

    def advance(self, task_id: int) -> None:
        self.events.append(("advance", task_id))


def _changed(**names: object):
    """Give names of the loader, such as its limits, other values for a while."""

    return mock.patch.multiple(file_inputs, **names)


def _never_read(_plan: object) -> bytes:
    raise AssertionError("should not read")


def _typed(text: str):
    """Put ``text`` on the standard input."""

    return mock.patch("sys.stdin", new=io.StringIO(text))


class TestInputFiles(unittest.TestCase):
    def setUp(self) -> None:
        # Not tmp_path: on macOS a folder above this one is a link, and a load must accept that.
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def _file(self, name: str, data: bytes = b"data") -> Path:
        path = self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def _link(self, name: str, target: Path) -> Path:
        link = self.folder / name
        try:
            link.symlink_to(target, target_is_directory=target.is_dir())
        except OSError as exc:
            self.skipTest(f"symlinks unavailable: {exc}")
        return link

    def test_directory_root_label_accepts_filesystem_root(self) -> None:
        root_anchor = Path.cwd().anchor or "/"
        label = directory_root_label(Path(root_anchor))
        self.assertTrue(label)
        self.assertNotIn("/", label)
        self.assertNotIn("\\", label)

    def test_directory_root_label_windows_drive_fallback(self) -> None:
        path = mock.MagicMock()
        path.expanduser.return_value = path
        resolved = mock.MagicMock()
        resolved.name = ""
        resolved.anchor = "C:\\"
        path.resolve.return_value = resolved
        self.assertEqual(directory_root_label(path), "drive-c")

    def test_directory_recursion_and_relative_paths(self) -> None:
        self._file("root/a.txt")
        self._file("root/nested/b.txt")
        root = self.folder / "root"

        entries, base, input_origin, input_roots = load_input_files(
            [], [str(root)], None, allow_stdin=False
        )

        self.assertEqual(base, root.resolve())
        self.assertEqual(input_origin, "directory")
        self.assertEqual(input_roots, ["root"])
        rels = [entry.relative_path for entry in entries]
        self.assertEqual(rels, ["a.txt", "nested/b.txt"])

    def test_directory_input_roots_preserve_leaf_whitespace(self) -> None:
        root_label = " demo" if os.name == "nt" else " demo "
        root = self._file(f"{root_label}/a.txt").parent

        _entries, _base, _input_origin, input_roots = load_input_files(
            [], [str(root)], None, allow_stdin=False
        )

        self.assertEqual(input_roots, [root_label])

    def test_duplicate_relative_paths_error(self) -> None:
        path = self._file("file.txt")
        with self.assertRaisesRegex(ValueError, "duplicate relative path"):
            load_input_files([str(path), str(path)], [], None, allow_stdin=False)

    def test_base_dir_outside_error(self) -> None:
        path = self._file("file.txt")
        base = self.folder / "other"
        base.mkdir()
        with self.assertRaisesRegex(ValueError, "outside base dir"):
            load_input_files([str(path)], [], str(base), allow_stdin=False)

    def test_stdin_not_allowed(self) -> None:
        with self.assertRaisesRegex(ValueError, "stdin input is not supported here"):
            load_input_files(["-"], [], None, allow_stdin=False)

    def test_no_input_files_found(self) -> None:
        with self.assertRaisesRegex(ValueError, "no input files found"):
            load_input_files([], [], None, allow_stdin=False)

    def test_input_dir_not_found(self) -> None:
        with self.assertRaisesRegex(FileNotFoundError, "input dir not found"):
            load_input_files([], ["/no/such/dir"], None, allow_stdin=False)

    def test_input_dir_not_directory(self) -> None:
        path = self._file("file.txt")
        with self.assertRaisesRegex(ValueError, "input dir is not a directory"):
            load_input_files([], [str(path)], None, allow_stdin=False)

    def test_input_file_not_found(self) -> None:
        with self.assertRaisesRegex(FileNotFoundError, "input file not found"):
            load_input_files(["/no/such/file"], [], None, allow_stdin=False)

    def test_input_path_not_a_file(self) -> None:
        with mock.patch("pathlib.Path.is_dir", return_value=False):
            with self.assertRaisesRegex(ValueError, "input path is not a file"):
                load_input_files([str(self.folder)], [], None, allow_stdin=False)

    def test_rejects_symlinked_input_file(self) -> None:
        link = self._link("link.txt", self._file("target.txt"))
        with self.assertRaisesRegex(ValueError, "input path must not be a symlink"):
            load_input_files([str(link)], [], None, allow_stdin=False)

    def test_rejects_symlinked_input_dir(self) -> None:
        target = self.folder / "target"
        target.mkdir()
        link = self._link("link", target)
        with self.assertRaisesRegex(ValueError, "input dir must not be a symlink"):
            load_input_files([], [str(link)], None, allow_stdin=False)

    def test_rejects_symlinked_file_inside_input_dir(self) -> None:
        input_dir = self.folder / "input"
        input_dir.mkdir()
        self._link("input/linked.txt", self._file("outside.txt"))
        with self.assertRaisesRegex(ValueError, "input file must not be a symlink"):
            load_input_files([], [str(input_dir)], None, allow_stdin=False)

    def test_rejects_symlinked_base_dir(self) -> None:
        path = self._file("target/file.txt")
        base_link = self._link("base-link", path.parent)
        with self.assertRaisesRegex(ValueError, "base dir must not be a symlink"):
            load_input_files([str(path)], [], str(base_link), allow_stdin=False)

    def test_empty_stdin_rejected(self) -> None:
        with _typed(""), self.assertRaisesRegex(ValueError, "stdin input is empty"):
            load_input_files(["-"], [], None, allow_stdin=True)

    def test_duplicate_relative_path_from_stdin(self) -> None:
        path = self._file("data.txt")
        with _typed("stdin-data"):
            with self.assertRaisesRegex(ValueError, "duplicate relative path 'data.txt'"):
                load_input_files([str(path), "-"], [], None, allow_stdin=True)

    def test_input_file_accepts_size_at_payload_bound(self) -> None:
        path = self._file("big.bin", b"abcde")
        with _changed(MAX_DECOMPRESSED_PAYLOAD_BYTES=5):
            entries, _, _, _ = load_input_files([str(path)], [], None, allow_stdin=False)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].relative_path, "big.bin")
        self.assertEqual(entries[0].data, b"abcde")

    def test_input_files_of_the_exact_cumulative_size_are_read_whole_and_in_order(self) -> None:
        first, second = self._file("one.bin", b"abc"), self._file("two.bin", b"de")
        with _changed(MAX_DECOMPRESSED_PAYLOAD_BYTES=5):
            entries, _base, input_origin, input_roots = load_input_files(
                [str(first), str(second)], [], None, allow_stdin=False
            )
        self.assertEqual([entry.data for entry in entries], [b"abc", b"de"])
        self.assertEqual(input_origin, "file")
        self.assertEqual(input_roots, [])

    def test_input_file_rejects_size_over_payload_bound_before_read(self) -> None:
        path = self._file("big.bin", b"abcde")
        with _changed(MAX_DECOMPRESSED_PAYLOAD_BYTES=4, _read_planned_input_file=_never_read):
            with self.assertRaisesRegex(ValueError, "MAX_DECOMPRESSED_PAYLOAD_BYTES"):
                load_input_files([str(path)], [], None, allow_stdin=False)

    def test_input_files_reject_cumulative_size_over_payload_bound_before_read(self) -> None:
        first, second = self._file("one.bin", b"abc"), self._file("two.bin", b"def")
        with _changed(MAX_DECOMPRESSED_PAYLOAD_BYTES=5, _read_planned_input_file=_never_read):
            with self.assertRaisesRegex(ValueError, "MAX_DECOMPRESSED_PAYLOAD_BYTES"):
                load_input_files([str(first), str(second)], [], None, allow_stdin=False)

    def test_input_files_reject_manifest_file_count_before_read(self) -> None:
        first, second = self._file("one.bin", b"a"), self._file("two.bin", b"b")
        with _changed(MAX_MANIFEST_FILES=1, _read_planned_input_file=_never_read):
            with self.assertRaisesRegex(ValueError, "MAX_MANIFEST_FILES"):
                load_input_files([str(first), str(second)], [], None, allow_stdin=False)

    def test_rejects_input_file_swapped_for_symlink_before_open(self) -> None:
        path, target = self._file("input.txt", b"original"), self._file("target.txt", b"target")
        real_open = os.open

        def _swap_then_open(opened, flags):
            path.unlink()
            self._link("input.txt", target)
            return real_open(opened, flags)

        with mock.patch.object(file_inputs.os, "open", side_effect=_swap_then_open):
            with self.assertRaisesRegex(
                ValueError,
                "input file must not be a symlink|input file changed while opening",
            ):
                load_input_files([str(path)], [], None, allow_stdin=False)

    def test_stdin_rejects_cumulative_size_over_payload_bound(self) -> None:
        path = self._file("one.bin", b"abc")
        with _changed(MAX_DECOMPRESSED_PAYLOAD_BYTES=5), _typed("def"):
            with self.assertRaisesRegex(ValueError, "MAX_DECOMPRESSED_PAYLOAD_BYTES"):
                load_input_files([str(path), "-"], [], None, allow_stdin=True)

    def test_stdin_counts_toward_manifest_file_bound(self) -> None:
        path = self._file("one.bin", b"abc")
        with _changed(MAX_MANIFEST_FILES=1), _typed("def"):
            with self.assertRaisesRegex(ValueError, "MAX_MANIFEST_FILES"):
                load_input_files([str(path), "-"], [], None, allow_stdin=True)

    def test_commonpath_error_reports_different_roots(self) -> None:
        left, right = self._file("left.txt"), self._file("right.txt")
        different_drives = ValueError("different drives")
        with mock.patch.object(file_inputs.os.path, "commonpath", side_effect=different_drives):
            with self.assertRaisesRegex(ValueError, "different roots"):
                load_input_files([str(left), str(right)], [], None, allow_stdin=False)

    def test_invalid_utf8_relative_path_is_reported(self) -> None:
        path = self._file("file.txt")
        with _changed(normalize_path=mock.Mock(side_effect=ValueError("invalid utf8"))):
            with self.assertRaisesRegex(ValueError, "not valid UTF-8"):
                load_input_files([str(path)], [], None, allow_stdin=False)

    def test_progress_updates_are_emitted(self) -> None:
        for idx in range(11):
            self._file(f"root/file-{idx}.txt")

        progress = _FakeProgress()
        entries, _, input_origin, input_roots = load_input_files(
            [], [str(self.folder / "root")], None, allow_stdin=False, progress=progress
        )

        self.assertEqual(len(entries), 11)
        self.assertEqual(input_origin, "directory")
        self.assertEqual(input_roots, ["root"])
        update_events = [event for event in progress.events if event[0] == "update"]
        self.assertTrue(update_events)
        descriptions = [payload[1].get("description", "") for _, payload in update_events]
        self.assertTrue(any("Scanning input files..." in desc for desc in descriptions))
        self.assertTrue(any("Reading input files..." in desc for desc in descriptions))

    def test_mixed_origin_file_and_directory(self) -> None:
        single = self._file("single.txt")
        folder = self._file("folder/nested.txt").parent

        _entries, _base, input_origin, input_roots = load_input_files(
            [str(single)], [str(folder)], None, allow_stdin=False
        )

        self.assertEqual(input_origin, "mixed")
        self.assertEqual(input_roots, ["folder"])

    def test_directory_roots_preserve_duplicates_and_order(self) -> None:
        first, second = self._file("a/data/one.txt").parent, self._file("b/data/two.txt").parent

        _entries, _base, input_origin, input_roots = load_input_files(
            [], [str(first), str(second)], None, allow_stdin=False
        )

        self.assertEqual(input_origin, "directory")
        self.assertEqual(input_roots, ["data", "data"])


if __name__ == "__main__":
    unittest.main()
