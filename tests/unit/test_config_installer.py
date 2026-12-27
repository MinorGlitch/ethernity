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

import json
import os
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

import ethernity.config.install as installer
import ethernity.config.paths as config_paths
from ethernity.core import app_paths
from tests.support.environment import home_environment


def _create_design(root: Path, name: str) -> Path:
    design_dir = root / name
    design_dir.mkdir(parents=True, exist_ok=True)
    for filename in installer.RENDER_STYLE_FILENAMES:
        (design_dir / filename).write_text(f"{name}:{filename}", encoding="utf-8")
    return design_dir


class TestConfigInstaller(unittest.TestCase):
    def test_first_run_onboarding_marker_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            config_root = Path(tmpdir) / "config"
            with mock.patch.object(installer, "user_config_dir_path", return_value=config_root):
                self.assertTrue(installer.first_run_onboarding_needed())
                marker = installer.mark_first_run_onboarding_complete()
                self.assertEqual(marker, config_root / ".first_run_onboarding_v1.done")
                self.assertTrue(marker.is_file())
                self.assertFalse(installer.first_run_onboarding_needed())
                self.assertEqual(installer.first_run_onboarding_configured_fields(), frozenset())

    def test_first_run_onboarding_marker_tracks_configured_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            config_root = Path(tmpdir) / "config"
            with mock.patch.object(installer, "user_config_dir_path", return_value=config_root):
                installer.mark_first_run_onboarding_complete(
                    configured_fields={
                        installer.ONBOARDING_FIELD_RENDER_STYLE,
                        installer.ONBOARDING_FIELD_SHARDING,
                    }
                )
                self.assertEqual(
                    installer.first_run_onboarding_configured_fields(),
                    frozenset(
                        {
                            installer.ONBOARDING_FIELD_RENDER_STYLE,
                            installer.ONBOARDING_FIELD_SHARDING,
                        }
                    ),
                )

    def test_first_run_onboarding_marker_replaces_configured_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            config_root = Path(tmpdir) / "config"
            with mock.patch.object(installer, "user_config_dir_path", return_value=config_root):
                installer.mark_first_run_onboarding_complete(
                    configured_fields={installer.ONBOARDING_FIELD_RENDER_STYLE}
                )
                installer.mark_first_run_onboarding_complete(
                    configured_fields={installer.ONBOARDING_FIELD_SHARDING}
                )
                self.assertEqual(
                    installer.first_run_onboarding_configured_fields(),
                    frozenset({installer.ONBOARDING_FIELD_SHARDING}),
                )

    def test_invalid_first_run_onboarding_marker_requires_onboarding(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            config_root = Path(tmpdir) / "config"
            marker = config_root / ".first_run_onboarding_v1.done"
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text("{not-json}\n", encoding="utf-8")
            with mock.patch.object(installer, "user_config_dir_path", return_value=config_root):
                self.assertTrue(installer.first_run_onboarding_needed())
                self.assertEqual(installer.first_run_onboarding_configured_fields(), frozenset())

    def test_first_run_onboarding_filters_unknown_marker_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            config_root = Path(tmpdir) / "config"
            marker = config_root / ".first_run_onboarding_v1.done"
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "configured_fields": [
                            installer.ONBOARDING_FIELD_PAGE_SIZE,
                            "unknown_field",
                        ],
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            with mock.patch.object(installer, "user_config_dir_path", return_value=config_root):
                self.assertFalse(installer.first_run_onboarding_needed())
                self.assertEqual(
                    installer.first_run_onboarding_configured_fields(),
                    frozenset({installer.ONBOARDING_FIELD_PAGE_SIZE}),
                )

    def test_apply_first_run_defaults_updates_existing_config(self) -> None:
        initial = (
            """
[render]
style = "sentinel"

[defaults.backup]
payload_codec = "auto"
qr_payload_codec = "raw"
""".strip()
            + "\n"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.toml"
            config_path.write_text(initial, encoding="utf-8")
            with mock.patch.object(
                installer,
                "resolve_render_style_path",
                return_value=Path("/tmp/forge"),
            ):
                updated_path = installer.apply_first_run_defaults(
                    config_path,
                    design="forge",
                    payload_codec="gzip",
                    qr_payload_codec="base64",
                    qr_error_correction="Q",
                    page_size=" letter ",
                    backup_output_dir="/tmp/backups",
                    qr_chunk_size=384,
                    shard_threshold=2,
                    shard_count=3,
                    signing_key_mode="sharded",
                )
            self.assertEqual(updated_path, config_path)
            parsed = tomllib.loads(config_path.read_text(encoding="utf-8"))

        self.assertEqual(parsed["render"]["style"], "forge")
        self.assertEqual(parsed["defaults"]["backup"]["payload_codec"], "gzip")
        self.assertEqual(parsed["defaults"]["backup"]["qr_payload_codec"], "base64")
        self.assertEqual(parsed["qr"]["error"], "Q")
        self.assertEqual(parsed["page"]["size"], "LETTER")
        self.assertEqual(parsed["defaults"]["backup"]["output_dir"], "/tmp/backups")
        self.assertEqual(parsed["qr"]["chunk_size"], 384)
        self.assertEqual(parsed["defaults"]["backup"]["shard_threshold"], 2)
        self.assertEqual(parsed["defaults"]["backup"]["shard_count"], 3)
        self.assertEqual(parsed["defaults"]["backup"]["signing_key_mode"], "sharded")

    def test_upsert_table_key_updates_dotted_assignment(self) -> None:
        text = 'defaults.backup.payload_codec = "raw"\n'
        updated = installer._upsert_table_key(
            text,
            table="defaults.backup",
            key="payload_codec",
            value='"gzip"',
        )
        self.assertEqual(tomllib.loads(updated)["defaults"]["backup"]["payload_codec"], "gzip")

    def test_upsert_table_key_preserves_dotted_table_style_without_header(self) -> None:
        text = 'defaults.backup.payload_codec = "raw"\ndefaults.backup.qr_payload_codec = "raw"\n'
        updated = installer._upsert_table_key(
            text,
            table="defaults.backup",
            key="output_dir",
            value='"/tmp/backups"',
        )
        self.assertNotIn("[defaults.backup]", updated)
        parsed = tomllib.loads(updated)
        self.assertEqual(parsed["defaults"]["backup"]["output_dir"], "/tmp/backups")

    def test_upsert_table_key_ignores_hash_inside_string_values(self) -> None:
        text = '[defaults.backup]\noutput_dir = "C:/tmp/#archive"\n'
        updated = installer._upsert_table_key(
            text,
            table="defaults.backup",
            key="output_dir",
            value='"D:/target"',
        )
        parsed = tomllib.loads(updated)
        self.assertEqual(parsed["defaults"]["backup"]["output_dir"], "D:/target")

    def test_upsert_table_key_adds_below_the_last_key_of_the_table(self) -> None:
        text = "[ui]\nquiet = true\n\n# About updates.\n[updates]\ncheck = true\n"
        added = installer._upsert_table_key(text, table="ui", key="new", value="1")
        self.assertEqual(added, text.replace("quiet = true\n", "quiet = true\nnew = 1\n"))

        empty = "[ui]\n\n# About updates.\n[updates]\n"
        added = installer._upsert_table_key(empty, table="ui", key="new", value="1")
        self.assertEqual(added, empty.replace("[ui]\n", "[ui]\nnew = 1\n"))

    def test_user_config_dir_precedence(self) -> None:
        with mock.patch.dict(
            os.environ,
            {app_paths.XDG_CONFIG_ENV: "/tmp/xdg"},
            clear=False,
        ):
            with mock.patch.object(app_paths.sys, "platform", "linux"):
                self.assertEqual(app_paths.user_config_dir_path(), Path("/tmp/xdg/ethernity"))

        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(app_paths.XDG_CONFIG_ENV, None)
            with mock.patch.object(app_paths.sys, "platform", "darwin"):
                with mock.patch.object(app_paths.Path, "home", return_value=Path("/Users/example")):
                    self.assertEqual(
                        app_paths.user_config_dir_path(),
                        Path("/Users/example/.config/ethernity"),
                    )

        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(app_paths.XDG_CONFIG_ENV, None)
            with mock.patch.object(app_paths.sys, "platform", "linux"):
                with mock.patch.object(
                    app_paths,
                    "user_config_dir",
                    return_value="/opt/config/ethernity",
                ):
                    self.assertEqual(
                        app_paths.user_config_dir_path(),
                        Path("/opt/config/ethernity"),
                    )

    def test_build_paths_contains_expected_required_files(self) -> None:
        user_cfg = Path("/tmp/usercfg")
        with mock.patch.object(config_paths, "user_config_dir_path", return_value=user_cfg):
            with mock.patch.object(
                config_paths,
                "user_config_file_path",
                return_value=user_cfg / "config.toml",
            ):
                paths = config_paths.build_config_paths()

        self.assertEqual(paths.user_config_dir, Path("/tmp/usercfg"))
        self.assertEqual(paths.user_config_path, Path("/tmp/usercfg/config.toml"))
        self.assertEqual(len(paths.user_required_files), 1)
        self.assertIn(paths.user_config_path, paths.user_required_files)

    def test_list_render_styles_handles_missing_and_filters_entries(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            designs_root = Path(tmpdir) / "package-designs"
            with mock.patch.object(installer, "DESIGNS_RESOURCE_ROOT", designs_root):
                self.assertEqual(installer.list_render_styles(), {})

                designs_root.mkdir(parents=True, exist_ok=True)

                _create_design(designs_root, "ledger")
                _create_design(designs_root, "maritime")
                _create_design(designs_root, "archive_stack")
                _create_design(designs_root, "maritime_ledger")
                _create_design(designs_root, "shadow_archive")
                _create_design(designs_root, ".hidden")
                (designs_root / "file.txt").write_text("x", encoding="utf-8")
                (designs_root / "invalid").mkdir(parents=True, exist_ok=True)
                (designs_root / "_shared").mkdir(parents=True, exist_ok=True)

                result = installer.list_render_styles()

        self.assertEqual(set(result.keys()), {"ledger", "maritime"})
        self.assertEqual(result["ledger"], designs_root / "ledger")
        self.assertEqual(result["maritime"], designs_root / "maritime")
        self.assertNotIn("archive_stack", result)
        self.assertNotIn("maritime_ledger", result)
        self.assertNotIn("shadow_archive", result)

    def test_resolve_render_style_path_variants(self) -> None:
        designs = {
            "Ledger": Path("/tmp/ledger"),
            "forge": Path("/tmp/forge"),
        }
        with mock.patch.object(installer, "list_render_styles", return_value=designs):
            self.assertEqual(installer.resolve_render_style_path("forge"), Path("/tmp/forge"))
            self.assertEqual(installer.resolve_render_style_path("ledger"), Path("/tmp/ledger"))
            with self.assertRaisesRegex(ValueError, "cannot be empty"):
                installer.resolve_render_style_path("   ")
            with self.assertRaisesRegex(ValueError, "unknown render style"):
                installer.resolve_render_style_path("nope")

    def test_init_user_config_success_and_failure(self) -> None:
        paths = installer.ConfigPaths(
            user_config_dir=Path("/tmp/config"),
            user_config_path=Path("/tmp/config/config.toml"),
            user_required_files=(),
        )
        with mock.patch.object(installer, "build_config_paths", return_value=paths):
            with mock.patch.object(installer, "_ensure_user_config", return_value=True):
                self.assertEqual(installer.init_user_config(), Path("/tmp/config"))
            with mock.patch.object(installer, "_ensure_user_config", return_value=False):
                with self.assertRaisesRegex(OSError, "unable to create config dir"):
                    installer.init_user_config()

    def test_user_config_needs_init_true_and_false(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            existing = root / "existing.txt"
            missing = root / "missing.txt"
            existing.write_text("ok", encoding="utf-8")
            paths = installer.ConfigPaths(
                user_config_dir=root,
                user_config_path=root / "config.toml",
                user_required_files=(existing, missing),
            )
            with mock.patch.object(installer, "build_config_paths", return_value=paths):
                self.assertTrue(installer.user_config_needs_init())
            missing.write_text("ok", encoding="utf-8")
            with mock.patch.object(installer, "build_config_paths", return_value=paths):
                self.assertFalse(installer.user_config_needs_init())

    def test_resolve_config_path_paths(self) -> None:
        explicit = installer.resolve_config_path("custom.toml")
        self.assertEqual(explicit, Path("custom.toml"))
        with tempfile.TemporaryDirectory() as tmpdir:
            home = Path(tmpdir) / "home"
            home.mkdir()
            with mock.patch.dict(os.environ, home_environment(home), clear=False):
                self.assertEqual(
                    installer.resolve_config_path("~/custom.toml"),
                    home / "custom.toml",
                )

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            config_path = root / "config.toml"
            config_path.write_text("x", encoding="utf-8")
            paths = installer.ConfigPaths(
                user_config_dir=root,
                user_config_path=config_path,
                user_required_files=(),
            )
            with mock.patch.object(installer, "build_config_paths", return_value=paths):
                with mock.patch.object(installer, "_ensure_user_config", return_value=True):
                    self.assertEqual(installer.resolve_config_path(), config_path)
            with mock.patch.object(installer, "build_config_paths", return_value=paths):
                with mock.patch.object(installer, "_ensure_user_config", return_value=False):
                    self.assertEqual(installer.resolve_config_path(), installer.DEFAULT_CONFIG_PATH)

    def test_ensure_user_config_success_and_oserror(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            paths = installer.ConfigPaths(
                user_config_dir=root / "cfg",
                user_config_path=root / "cfg" / "config.toml",
                user_required_files=(),
            )
            with mock.patch.object(installer, "_copy_if_missing") as copy_mock:
                with mock.patch.object(
                    installer,
                    "_migrate_user_config",
                    return_value=False,
                ) as migrate_mock:
                    self.assertTrue(installer._ensure_user_config(paths))
            copy_mock.assert_called_once()
            migrate_mock.assert_called_once_with(paths.user_config_path)
            self.assertTrue(paths.user_config_dir.is_dir())

            with mock.patch.object(installer, "_copy_if_missing", side_effect=OSError("denied")):
                self.assertFalse(installer._ensure_user_config(paths))

    def test_ensure_user_config_migrates_stale_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            config_path = root / "cfg" / "config.toml"
            config_path.parent.mkdir(parents=True, exist_ok=True)
            original = '[defaults.backup]\npayload_codec = "auto"\n'
            config_path.write_text(original, encoding="utf-8")

            paths = installer.ConfigPaths(
                user_config_dir=root / "cfg",
                user_config_path=config_path,
                user_required_files=(),
            )

            self.assertTrue(installer._ensure_user_config(paths))

            migrated = config_path.read_text(encoding="utf-8")
            self.assertIn('qr_payload_codec = "raw"', migrated)

            backup_path = config_path.with_name("config.toml.bak")
            self.assertTrue(backup_path.is_file())
            self.assertEqual(backup_path.read_text(encoding="utf-8"), original)

    def test_inject_missing_backup_qr_payload_codec_when_section_missing(self) -> None:
        text = "[ui]\nquiet = false\n"
        migrated = installer._inject_missing_backup_qr_payload_codec(text)
        self.assertIsNotNone(migrated)
        migrated_text = "" if migrated is None else migrated
        self.assertIn("[defaults.backup]", migrated_text)
        self.assertIn('qr_payload_codec = "raw"', migrated_text)

    def test_inject_missing_backup_qr_payload_codec_skips_malformed_defaults_shape(self) -> None:
        text = "defaults = 3\n"
        self.assertIsNone(installer._inject_missing_backup_qr_payload_codec(text))

    def test_inject_missing_backup_qr_payload_codec_supports_dotted_keys(self) -> None:
        text = 'defaults.backup.payload_codec = "auto"\n'
        migrated = installer._inject_missing_backup_qr_payload_codec(text)
        self.assertIsNotNone(migrated)
        migrated_text = "" if migrated is None else migrated
        self.assertNotIn("[defaults.backup]", migrated_text)
        self.assertIn('defaults.backup.qr_payload_codec = "raw"', migrated_text)
        self.assertEqual(
            tomllib.loads(migrated_text)["defaults"]["backup"]["qr_payload_codec"],
            "raw",
        )

    def test_inject_missing_backup_qr_payload_codec_skips_inline_backup_table(self) -> None:
        text = '[defaults]\nbackup = { payload_codec = "auto" }\n'
        self.assertIsNone(installer._inject_missing_backup_qr_payload_codec(text))

    def test_migrate_user_config_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "config.toml"
            path.write_text('[defaults.backup]\npayload_codec = "auto"\n', encoding="utf-8")

            self.assertTrue(installer._migrate_user_config(path))
            self.assertFalse(installer._migrate_user_config(path))

            backup_path = path.with_name("config.toml.bak")
            self.assertTrue(backup_path.is_file())

    def test_add_missing_update_check_keeps_the_rest(self) -> None:
        cases = {
            "missing": "[ui]\nquiet = true # mine\n",
            "no key": "[updates]\n# mine\n\n[ui]\nquiet = true\n",
            "dotted": "updates.other = 1\n",
            "empty": "",
        }
        for name, text in cases.items():
            with self.subTest(name):
                migrated = installer._add_missing_update_check(text) or ""
                data = tomllib.loads(migrated)
                self.assertIs(data["updates"].pop("check"), False)
                before = tomllib.loads(text)
                self.assertEqual(data, {**before, "updates": before.get("updates", {})})
                self.assertEqual("# mine" in migrated, "# mine" in text)
                self.assertIsNone(installer._add_missing_update_check(migrated))

    def test_add_missing_update_check_leaves_other_files_alone(self) -> None:
        for text in (
            "[updates]\ncheck = true\n",
            "updates.check = true\n",
            "updates = { other = 1 }\n",
            "updates = 3\n",
            "[ui\n",
        ):
            with self.subTest(text):
                self.assertIsNone(installer._add_missing_update_check(text))

    def test_add_missing_theme_keeps_the_rest(self) -> None:
        cases = {
            "no table": "[page]\nsize = 'A4' # mine\n",
            "no keys": "[ui]\nquiet = true # mine\n\n[updates]\ncheck = true\n",
            "one of them": '[ui]\ntheme = "nord" # mine\n',
            "dotted": "ui.quiet = true # mine\n",
            "Windows": "[ui]\r\nquiet = true # mine\r\n[page]\r\n",
            "empty": "",
        }
        for name, text in cases.items():
            with self.subTest(name):
                migrated = installer._add_missing_theme(text) or ""
                before = tomllib.loads(text)
                usual = {"theme": "ethernity", "see_through": False}
                self.assertEqual(
                    tomllib.loads(migrated), {**before, "ui": {**usual, **before.get("ui", {})}}
                )
                self.assertEqual("# mine" in migrated, "# mine" in text)
                self.assertEqual(migrated.count("\r\n") > 0, "\r\n" in text)
                self.assertIsNone(installer._add_missing_theme(migrated))

    def test_add_missing_theme_leaves_other_files_alone(self) -> None:
        for text in (
            '[ui]\ntheme = "nord"\nsee_through = true\n',
            "ui = { quiet = true }\n",
            "ui = 3\n",
            "[ui\n",
        ):
            with self.subTest(text):
                self.assertIsNone(installer._add_missing_theme(text))

    def test_the_new_table_is_the_one_in_the_shipped_config(self) -> None:
        shipped = installer.DEFAULT_CONFIG_PATH.read_text(encoding="utf-8")
        self.assertIn("\n".join(installer._UPDATES_TABLE) + "\n", shipped)
        self.assertEqual(
            installer._apply_config_migrations(shipped, installer._CONFIG_MIGRATIONS), (shipped, ())
        )

    def test_migrate_existing_user_config_changes_only_a_file_that_is_there(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            with mock.patch.dict("os.environ", {"XDG_CONFIG_HOME": tmpdir}):
                path = Path(tmpdir) / "ethernity" / "config.toml"
                installer.migrate_existing_user_config()
                self.assertFalse(path.parent.exists())

                path.parent.mkdir()
                path.write_bytes(b"\xff")
                installer.migrate_existing_user_config()
                self.assertEqual(path.read_bytes(), b"\xff")

                original = '[page]\nsize = "LETTER"\n'
                path.write_text(original, encoding="utf-8")
                installer.migrate_existing_user_config()
                migrated = tomllib.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(migrated["page"], {"size": "LETTER"})
                self.assertEqual(migrated["updates"], {"check": False})
                self.assertEqual(migrated["ui"], {"theme": "ethernity", "see_through": False})
                kept = path.with_name("config.toml.bak")
                self.assertEqual(kept.read_text(encoding="utf-8"), original)

    @unittest.skipIf(sys.platform == "win32", "Windows needs a right to make links")
    def test_a_migrated_file_keeps_its_line_endings_and_stays_a_link(self) -> None:
        for ending in ("\n", "\r\n"):
            with self.subTest(ending), tempfile.TemporaryDirectory() as tmpdir:
                kept = Path(tmpdir) / "dotfiles" / "ethernity.toml"
                path = Path(tmpdir) / "ethernity" / "config.toml"
                kept.parent.mkdir()
                path.parent.mkdir()
                kept.write_text('[page]\nsize = "A5" # mine\n', encoding="utf-8", newline=ending)
                path.symlink_to(kept)

                with mock.patch.dict("os.environ", {"XDG_CONFIG_HOME": tmpdir}):
                    installer.migrate_existing_user_config()

                self.assertTrue(path.is_symlink())
                migrated = kept.read_bytes().decode()
                self.assertIn('theme = "ethernity"', migrated)
                self.assertIn(f'size = "A5" # mine{ending}', migrated)
                self.assertEqual(migrated.replace(ending, ""), "".join(migrated.splitlines()))
                self.assertEqual(sorted(kept.parent.iterdir()), [kept])

    @unittest.skipIf(sys.platform == "win32", "Windows keeps no such rights")
    def test_a_migrated_file_keeps_who_may_read_it(self) -> None:
        for rights in (0o600, 0o640, 0o644):
            with self.subTest(oct(rights)), tempfile.TemporaryDirectory() as tmpdir:
                path = Path(tmpdir) / "ethernity" / "config.toml"
                path.parent.mkdir()
                path.write_text('[page]\nsize = "A5"\n', encoding="utf-8")
                path.chmod(rights)

                with mock.patch.dict("os.environ", {"XDG_CONFIG_HOME": tmpdir}):
                    installer.migrate_existing_user_config()

                self.assertIn('theme = "ethernity"', path.read_text(encoding="utf-8"))
                self.assertEqual(path.stat().st_mode & 0o777, rights)

    @unittest.skipIf(sys.platform == "win32" or os.geteuid() == 0, "Nothing is locked here")
    def test_a_link_into_a_locked_folder_is_replaced(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            kept = Path(tmpdir) / "store" / "ethernity.toml"
            path = Path(tmpdir) / "ethernity" / "config.toml"
            kept.parent.mkdir()
            path.parent.mkdir()
            kept.write_text('[page]\nsize = "A5"\n', encoding="utf-8")
            path.symlink_to(kept)
            kept.parent.chmod(0o500)
            try:
                with mock.patch.dict("os.environ", {"XDG_CONFIG_HOME": tmpdir}):
                    installer.migrate_existing_user_config()
            finally:
                kept.parent.chmod(0o700)

            self.assertFalse(path.is_symlink())
            self.assertIn('size = "A5"', path.read_text(encoding="utf-8"))
            self.assertIn('theme = "ethernity"', path.read_text(encoding="utf-8"))
            self.assertNotIn("theme", kept.read_text(encoding="utf-8"))

    def test_apply_config_migrations_runs_in_order(self) -> None:
        steps = (
            installer.ConfigMigrationStep(
                migration_id="first",
                apply=lambda text: text.replace("[x]", "[y]") if "[x]" in text else None,
            ),
            installer.ConfigMigrationStep(
                migration_id="second",
                apply=(
                    lambda text: (
                        text + 'qr_payload_codec = "raw"\n' if text.endswith("[y]\n") else None
                    )
                ),
            ),
        )
        updated, applied = installer._apply_config_migrations("[x]\n", steps)
        self.assertEqual(updated, '[y]\nqr_payload_codec = "raw"\n')
        self.assertEqual(applied, ("first", "second"))

    def test_apply_config_migrations_ignores_noop_changes(self) -> None:
        steps = (
            installer.ConfigMigrationStep(
                migration_id="noop",
                apply=lambda text: text,
            ),
        )
        updated, applied = installer._apply_config_migrations("[defaults.backup]\n", steps)
        self.assertEqual(updated, "[defaults.backup]\n")
        self.assertEqual(applied, ())

    def test_copy_if_missing_respects_existing_and_copies_when_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            source = root / "source.txt"
            source.write_text("new", encoding="utf-8")
            existing_dest = root / "existing" / "dest.txt"
            existing_dest.parent.mkdir(parents=True, exist_ok=True)
            existing_dest.write_text("old", encoding="utf-8")

            installer._copy_if_missing(source, existing_dest)
            self.assertEqual(existing_dest.read_text(encoding="utf-8"), "old")

            fresh_dest = root / "fresh" / "dest.txt"
            installer._copy_if_missing(source, fresh_dest)
            self.assertEqual(fresh_dest.read_text(encoding="utf-8"), "new")


if __name__ == "__main__":
    unittest.main()
