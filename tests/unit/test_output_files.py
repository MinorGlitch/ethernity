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

import io
import os
import shutil
import stat
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from ethernity.jobs.shared.events import Destination, Event, FilesWritten, Phase, event_session
from ethernity.jobs.shared.outputs import (
    _safe_join,
    ensure_directory,
    prepare_backup_output_dir,
    write_recovered_outputs,
)
from tests.support.commands import home_environment


class TestOutputFiles(unittest.TestCase):
    def test_safe_join_rejects_unsafe_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            with self.assertRaisesRegex(ValueError, "unsafe output path"):
                _safe_join(base, "../outside.txt")
            absolute_path = str(Path(base.anchor) / "absolute" / "path.txt")
            with self.assertRaisesRegex(ValueError, "unsafe output path"):
                _safe_join(base, absolute_path)

    def test_write_output_expands_user_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            home = Path(tmpdir) / "home"
            home.mkdir()
            path = home / "out.bin"
            with mock.patch.dict("os.environ", home_environment(home), clear=False):
                written = write_recovered_outputs(
                    "~/out.bin", [(types.SimpleNamespace(path="a.txt"), b"payload")]
                )
                self.assertEqual(written, (path,))
            self.assertEqual(path.read_bytes(), b"payload")

    def test_permissions_hardened_on_posix(self) -> None:
        if os.name != "posix":
            self.skipTest("POSIX-only permission assertion")
        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir) / "secure"
            ensure_directory(out_dir, exist_ok=False)
            out_file = out_dir / "payload.bin"
            write_recovered_outputs(
                str(out_file), [(types.SimpleNamespace(path="a.txt"), b"payload")]
            )

            dir_mode = stat.S_IMODE(out_dir.stat().st_mode)
            file_mode = stat.S_IMODE(out_file.stat().st_mode)
            self.assertEqual(dir_mode, 0o700)
            self.assertEqual(file_mode, 0o600)

    def test_permission_hardening_failures_are_silent(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir) / "secure"
            out_file = out_dir / "payload.bin"
            with mock.patch("ethernity.jobs.shared.outputs._is_posix", return_value=True):
                with mock.patch("pathlib.Path.chmod", side_effect=OSError("denied")) as chmod:
                    ensure_directory(out_dir, exist_ok=False)
                    written = write_recovered_outputs(
                        str(out_file), [(types.SimpleNamespace(path="a.txt"), b"payload")]
                    )
            chmod.assert_any_call(0o700)
            chmod.assert_any_call(0o600)
            self.assertEqual(written, (out_file,))
            self.assertEqual(out_file.read_bytes(), b"payload")

    def test_prepare_backup_output_dir_does_not_harden_existing_parent_permissions(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            parent = Path(tmpdir)
            with mock.patch("ethernity.jobs.shared.outputs._harden_dir_permissions") as harden:
                final_dir, staging_dir = prepare_backup_output_dir(
                    parent,
                    "deadbeef",
                )
            self.assertEqual(final_dir, str(parent / "backup-deadbeef"))
            self.assertTrue(Path(staging_dir).is_dir())
            self.assertEqual(harden.call_count, 1)
            self.assertEqual(harden.call_args.args[0], Path(staging_dir))
            shutil.rmtree(staging_dir, ignore_errors=True)

    def test_write_output_writes_stdout_when_path_is_none(self) -> None:
        fake_stdout = types.SimpleNamespace(buffer=io.BytesIO())
        with mock.patch("sys.stdout", new=fake_stdout):
            written = write_recovered_outputs(
                None, [(types.SimpleNamespace(path="stdout.bin"), b"stdout-bytes")]
            )
        self.assertEqual(written, ())
        self.assertEqual(fake_stdout.buffer.getvalue(), b"stdout-bytes")

    def test_write_recovered_outputs_rejects_empty_entries(self) -> None:
        with self.assertRaisesRegex(ValueError, "no payloads to write"):
            write_recovered_outputs(None, [])

    def test_write_recovered_outputs_requires_output_for_multiple_files(self) -> None:
        entries = [
            (types.SimpleNamespace(path="a.txt"), b"A"),
            (types.SimpleNamespace(path="b.txt"), b"B"),
        ]
        with self.assertRaisesRegex(ValueError, "multiple files require --output"):
            write_recovered_outputs(None, entries)

    def test_write_recovered_outputs_single_entry_writes_target_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = Path(tmpdir) / "single.bin"
            entries = [(types.SimpleNamespace(path="ignored.txt"), b"single")]
            write_recovered_outputs(str(out_path), entries)
            self.assertEqual(out_path.read_bytes(), b"single")

    def test_write_recovered_outputs_single_entry_directory_mode_writes_under_directory(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir) / "vault"
            entries = [(types.SimpleNamespace(path="nested/file.txt"), b"single")]
            write_recovered_outputs(
                str(out_dir),
                entries,
                single_entry_output_is_directory=True,
            )
            self.assertEqual((out_dir / "nested" / "file.txt").read_bytes(), b"single")

    def test_write_recovered_outputs_single_entry_existing_directory_writes_under_directory(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir) / "vault"
            out_dir.mkdir()
            entries = [(types.SimpleNamespace(path="payload.bin"), b"single")]
            write_recovered_outputs(str(out_dir), entries)
            self.assertEqual((out_dir / "payload.bin").read_bytes(), b"single")

    def test_write_recovered_outputs_existing_empty_directory_writes_under_directory(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir) / "vault"
            out_dir.mkdir()
            entries = [
                (types.SimpleNamespace(path="dir/a.txt"), b"A"),
                (types.SimpleNamespace(path="b.txt"), b"B"),
            ]
            write_recovered_outputs(str(out_dir), entries)
            self.assertEqual((out_dir / "dir" / "a.txt").read_bytes(), b"A")
            self.assertEqual((out_dir / "b.txt").read_bytes(), b"B")

    def test_write_recovered_outputs_multiple_entries_writes_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir) / "recovered"
            entries = [
                (types.SimpleNamespace(path="dir/a.txt"), b"A"),
                (types.SimpleNamespace(path="b.txt"), b"B"),
            ]
            write_recovered_outputs(str(out_dir), entries)
            self.assertEqual((out_dir / "dir" / "a.txt").read_bytes(), b"A")
            self.assertEqual((out_dir / "b.txt").read_bytes(), b"B")

    def test_write_recovered_outputs_rejects_existing_non_empty_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir) / "recovered"
            out_dir.mkdir()
            (out_dir / "stale.txt").write_text("stale", encoding="utf-8")
            (out_dir / "kept.txt").write_text("old", encoding="utf-8")
            entries = [
                (types.SimpleNamespace(path="kept.txt"), b"new"),
                (types.SimpleNamespace(path="nested/fresh.txt"), b"fresh"),
            ]

            with self.assertRaisesRegex(ValueError, "already exists and is not empty"):
                write_recovered_outputs(str(out_dir), entries)

            self.assertEqual((out_dir / "stale.txt").read_text(encoding="utf-8"), "stale")
            self.assertEqual((out_dir / "kept.txt").read_text(encoding="utf-8"), "old")

    def test_write_recovered_outputs_rejects_unsafe_entry_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir) / "recovered"
            entries = [
                (types.SimpleNamespace(path="../escape.txt"), b"A"),
                (types.SimpleNamespace(path="ok.txt"), b"B"),
            ]
            with self.assertRaisesRegex(ValueError, "unsafe output path"):
                write_recovered_outputs(str(out_dir), entries)

    def test_write_recovered_outputs_rejects_case_colliding_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir) / "recovered"
            entries = [
                (types.SimpleNamespace(path="Readme.txt"), b"A"),
                (types.SimpleNamespace(path="README.txt"), b"B"),
            ]
            with mock.patch(
                "ethernity.jobs.shared.outputs._is_directory_case_sensitive",
                return_value=False,
            ):
                with self.assertRaisesRegex(ValueError, "collide on this filesystem"):
                    write_recovered_outputs(str(out_dir), entries)

    def test_write_progress_counts_entries_once_before_publication(self) -> None:
        events: list[Event] = []
        entries = [(types.SimpleNamespace(path=name), b"data") for name in ("b.txt", "a.txt")]
        with tempfile.TemporaryDirectory() as tmpdir, event_session(events.append):
            destination = Path(tmpdir) / "restored"
            written = write_recovered_outputs(str(destination), entries)

        self.assertEqual(written, (destination / "b.txt", destination / "a.txt"))
        self.assertEqual(
            events,
            [
                Destination(destination.absolute()),
                FilesWritten(0, 2),
                FilesWritten(1, 2),
                FilesWritten(2, 2),
                Phase.SAVE,
            ],
        )

    def test_ensure_directory_expands_user_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            home = Path(tmpdir) / "home"
            home.mkdir()
            with mock.patch.dict("os.environ", home_environment(home), clear=False):
                out_dir = ensure_directory("~/vault", exist_ok=False)
            self.assertEqual(out_dir, home / "vault")
            self.assertTrue((home / "vault").is_dir())


if __name__ == "__main__":
    unittest.main()
