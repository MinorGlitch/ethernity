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

import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

from ethernity.app.desk.preferences import SettingsTaskState
from ethernity.config import (
    DEFAULT_PAPER_SIZE,
    DEFAULT_RENDER_STYLE,
    AppConfig,
    apply_render_style,
    load_app_config,
    load_cli_defaults,
)
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.config.types import DEFAULT_EXTENSION_CHUNKING_PROFILE
from ethernity.encoding.chunking import DEFAULT_CHUNK_SIZE
from ethernity.page_sizes import paper_size_names
from ethernity.qr.codec import QrConfig

_Read = TypeVar("_Read")


class TestConfig(unittest.TestCase):
    def test_qr_code_defaults_match_the_shipped_config(self) -> None:
        """Documents rendered without a config must look like ones rendered with the shipped one.

        The forge recovery kit cannot be scanned without a quiet zone, and it shipped broken
        while the code default was 4 and the shipped border was 0.
        """
        shipped = load_app_config(path=DEFAULT_CONFIG_PATH).qr_config
        code_default = QrConfig()

        for field in ("error", "scale", "border", "kind", "version", "mask", "micro"):
            with self.subTest(field=field):
                self.assertEqual(getattr(shipped, field), getattr(code_default, field))
        self.assertGreaterEqual(shipped.border, 1)

    def test_chunk_size_code_default_matches_the_shipped_config(self) -> None:
        """A config file without qr.chunk_size must behave like the shipped one."""
        shipped = load_app_config(path=DEFAULT_CONFIG_PATH)
        settings = SettingsTaskState.from_current(DEFAULT_CONFIG_PATH)
        settings.set_setting_value("qr_chunk_size", 128)
        settings.clear_setting("qr_chunk_size")

        self.assertEqual(shipped.qr_chunk_size, DEFAULT_CHUNK_SIZE)
        self.assertEqual(settings.setting_value("qr_chunk_size"), DEFAULT_CHUNK_SIZE)

    @staticmethod
    def _with_required_qr_payload_codec(toml: str) -> str:
        marker = "[defaults.backup]"
        if marker in toml:
            backup_section = toml.split(marker, 1)[1].split("\n[", 1)[0]
            if "qr_payload_codec" in backup_section:
                return toml
            return toml.replace(marker, f'{marker}\nqr_payload_codec = "raw"', 1)
        return toml.rstrip() + '\n\n[defaults.backup]\nqr_payload_codec = "raw"\n'

    @staticmethod
    def _read(toml: str, read: Callable[..., _Read]) -> _Read:
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "config.toml"
            path.write_text(toml, encoding="utf-8")
            return read(path=path)

    def _load(self, toml: str) -> AppConfig:
        return self._read(self._with_required_qr_payload_codec(toml), load_app_config)

    def _refused(
        self,
        toml: str,
        words: str,
        *,
        read: Callable[..., object] = load_app_config,
        as_it_is: bool = False,
    ) -> None:
        """Without ``as_it_is`` the text gets the one setting that every file must have."""

        with self.subTest(toml=toml, read=read.__name__):
            with self.assertRaisesRegex(ValueError, words):
                self._read(toml if as_it_is else self._with_required_qr_payload_codec(toml), read)

    def test_load_app_config_parses_qr_config(self) -> None:
        toml = """
[page]
size = "A4"

[qr]
scale = 6
border = 2
version = 3
mask = 2
micro = true
boost_error = false
dark = [1, 2, 3]
light = [4, 5, 6, 7]
"""
        config = self._load(toml)

        self.assertEqual(config.design_name, DEFAULT_RENDER_STYLE)
        self.assertEqual(config.paper_size, DEFAULT_PAPER_SIZE)
        self.assertEqual(config.qr_config.scale, 6)
        self.assertEqual(config.qr_config.border, 2)
        self.assertEqual(config.qr_config.version, 3)
        self.assertEqual(config.qr_config.mask, 2)
        self.assertEqual(config.qr_config.micro, True)
        self.assertEqual(config.qr_config.dark, (1, 2, 3))
        self.assertEqual(config.qr_config.light, (4, 5, 6, 7))
        self.assertFalse(config.qr_config.boost_error)
        self.assertEqual(config.qr_chunk_size, DEFAULT_CHUNK_SIZE)

    def test_load_app_config_with_defaults(self) -> None:
        """Test loading config with minimal content uses defaults."""
        toml = """
[page]
size = "A4"
"""
        config = self._load(toml)

        self.assertEqual(config.paper_size, "A4")
        self.assertEqual(config.design_name, DEFAULT_RENDER_STYLE)
        self.assertEqual(config.qr_chunk_size, DEFAULT_CHUNK_SIZE)
        self.assertEqual(config.extension_chunking, DEFAULT_EXTENSION_CHUNKING_PROFILE)

    def test_load_app_config_various_paper_sizes(self) -> None:
        """Test loading config with supported paper sizes."""
        cases = tuple(
            (candidate, registered)
            for registered in paper_size_names()
            for candidate in (registered, registered.title())
        )
        for paper_size, expected in cases:
            toml = f"""
[page]
size = "{paper_size}"
"""
            config = self._load(toml)
            self.assertEqual(config.paper_size, expected)

    def test_load_app_config_parses_custom_extension_chunking_profile(self) -> None:
        toml = """
[extension.chunking]
target_size = 32768
min_size = 8192
max_size = 131072
"""
        config = self._load(toml)

        self.assertEqual(config.extension_chunking.target_size, 32768)
        self.assertEqual(config.extension_chunking.min_size, 8192)
        self.assertEqual(config.extension_chunking.max_size, 131072)

    def test_load_app_config_ignores_removed_sections_and_keys(self) -> None:
        toml = """
[qr]
payload_encoding = "base64url"

[template]
name = "sentinel"
path = "templates/ledger/legacy-template.html"

[recovery_template]
name = "sentinel"

[shard_template]
name = "sentinel"

[signing_key_shard_template]
name = "maritime"

[kit_template]
name = "sentinel"
"""
        config = self._load(toml)

        self.assertEqual(config.design_name, DEFAULT_RENDER_STYLE)
        self.assertEqual(config.qr_config, QrConfig())

    def test_load_app_config_reads_single_render_style(self) -> None:
        toml = """
[render]
style = "forge"
"""
        config = self._load(toml)

        self.assertEqual(config.design_name, "forge")

    def test_apply_render_style_overrides_render_style(self) -> None:
        toml = """
[render]
style = "sentinel"
"""
        config = self._load(toml)

        overridden = apply_render_style(config, "forge")
        self.assertEqual(overridden.design_name, "forge")

    def test_load_app_config_parses_cli_defaults_sections(self) -> None:
        toml = """
[defaults.backup]
base_dir = "/tmp/base"
output_dir = "/tmp/out"
shard_threshold = 2
shard_count = 3
signing_key_mode = "sharded"
signing_key_shard_threshold = 2
signing_key_shard_count = 3
payload_codec = "raw"
qr_payload_codec = "base64"

[defaults.recover]
output = "/tmp/recovered"

[defaults.add_files]
base_dir = "/tmp/add-files-base"
qr_payload_codec = "base64"

[ui]
quiet = true
no_color = true
no_animations = true
show_internals = true
theme = " nord "
see_through = true

[updates]
check = true

[debug]
max_bytes = 4096
"""
        config = self._load(toml)

        self.assertEqual(config.cli_defaults.backup.base_dir, "/tmp/base")
        self.assertEqual(config.cli_defaults.backup.output_dir, "/tmp/out")
        self.assertEqual(config.cli_defaults.backup.shard_threshold, 2)
        self.assertEqual(config.cli_defaults.backup.shard_count, 3)
        self.assertEqual(config.cli_defaults.backup.signing_key_mode, "sharded")
        self.assertEqual(config.cli_defaults.backup.signing_key_shard_threshold, 2)
        self.assertEqual(config.cli_defaults.backup.signing_key_shard_count, 3)
        self.assertEqual(config.cli_defaults.backup.payload_codec, "raw")
        self.assertEqual(config.cli_defaults.backup.qr_payload_codec, "base64")
        self.assertEqual(config.cli_defaults.recover.output, "/tmp/recovered")
        self.assertEqual(config.cli_defaults.add_files.base_dir, "/tmp/add-files-base")
        self.assertEqual(config.cli_defaults.add_files.qr_payload_codec, "base64")
        self.assertTrue(config.cli_defaults.ui.quiet)
        self.assertTrue(config.cli_defaults.ui.no_color)
        self.assertTrue(config.cli_defaults.ui.no_animations)
        self.assertTrue(config.cli_defaults.ui.show_internals)
        self.assertEqual(config.cli_defaults.ui.theme, "nord")
        self.assertTrue(config.cli_defaults.ui.see_through)
        self.assertTrue(config.cli_defaults.updates.check)
        self.assertEqual(config.cli_defaults.debug.max_bytes, 4096)

    def test_the_usual_look_needs_no_theme_in_the_file(self) -> None:
        for section in (
            "",
            "[ui]\nquiet = true\n",
            "ui = { quiet = true }\n",
            '[ui]\ntheme = ""\n',
        ):
            with self.subTest(section):
                look = self._load(section or "[ui]\n").cli_defaults.ui
                self.assertEqual((look.theme, look.see_through), ("ethernity", False))

    def test_load_cli_defaults_parses_unset_sentinels(self) -> None:
        toml = """
[defaults.backup]
base_dir = ""
output_dir = ""
shard_threshold = 0
shard_count = 0
signing_key_mode = ""
signing_key_shard_threshold = 0
signing_key_shard_count = 0
qr_payload_codec = "raw"

[defaults.recover]
output = ""

[defaults.add_files]
base_dir = ""
qr_payload_codec = "raw"

[debug]
max_bytes = 0
"""
        defaults = self._read(self._with_required_qr_payload_codec(toml), load_cli_defaults)

        self.assertIsNone(defaults.backup.base_dir)
        self.assertIsNone(defaults.backup.output_dir)
        self.assertIsNone(defaults.backup.shard_threshold)
        self.assertIsNone(defaults.backup.shard_count)
        self.assertIsNone(defaults.backup.signing_key_mode)
        self.assertIsNone(defaults.backup.signing_key_shard_threshold)
        self.assertIsNone(defaults.backup.signing_key_shard_count)
        self.assertEqual(defaults.backup.payload_codec, "auto")
        self.assertEqual(defaults.backup.qr_payload_codec, "raw")
        self.assertIsNone(defaults.recover.output)
        self.assertIsNone(defaults.add_files.base_dir)
        self.assertEqual(defaults.add_files.qr_payload_codec, "raw")
        self.assertIsNone(defaults.debug.max_bytes)

    def test_load_app_config_takes_the_smallest_and_the_largest_qr_values(self) -> None:
        for values, expected in (
            (
                "scale = 1\nborder = 0\nversion = 1\nmask = 0\nchunk_size = 512",
                (1, 0, 1, 0, 512),
            ),
            (
                "scale = 20\nborder = 10\nversion = 40\nmask = 7",
                (20, 10, 40, 7, DEFAULT_CHUNK_SIZE),
            ),
        ):
            with self.subTest(values=values):
                config = self._load(f"[qr]\n{values}")
                qr = config.qr_config
                self.assertEqual(
                    (qr.scale, qr.border, qr.version, qr.mask, config.qr_chunk_size), expected
                )

    def test_page_and_qr_values_that_can_not_be_used_are_refused(self) -> None:
        paper_sizes = ", ".join(paper_size_names())
        for toml, words in (
            (
                '[page]\nsize = "NOT_A_REGISTERED_PAPER_SIZE"',
                f"page.size must be one of: {paper_sizes}",
            ),
            ("[qr]\nchunk_size = 0", "qr.chunk_size must be a positive integer"),
            ('[qr]\nscale = "6"', "qr.scale must be an integer"),
            ("[qr]\nborder = 2.0", "qr.border must be an integer"),
            ('[qr]\nversion = "3"', "qr.version must be an integer"),
            ('[qr]\nchunk_size = "512"', "qr.chunk_size must be an integer"),
            ('[qr]\nmicro = "maybe"', r"qr\.micro must be a boolean"),
            ("[qr]\nmicro = 2", r"qr\.micro must be a boolean"),
            ('[qr]\nboost_error = "maybe"', r"qr\.boost_error must be a boolean"),
            ("[qr]\ndark = [1, 2]", "qr.dark must be a color string or RGB/RGBA tuple"),
            ("qr = 7", "qr must be a table"),
        ):
            self._refused(toml, words)

    def test_a_design_that_can_not_be_used_is_refused(self) -> None:
        for toml, words in (
            ('[render]\nstyle = "   "', "render.style must be a non-empty string"),
            ('[render]\nstyle = "does-not-exist"', "unknown render style"),
            ("[render]\nstyle = 123", "render.style must be a non-empty string"),
        ):
            self._refused(toml, words)

    def test_extension_chunking_sizes_that_can_not_be_used_are_refused(self) -> None:
        for sizes, words in (
            ('target_size = "32768"\nmin_size = 8192\nmax_size = 131072', "must be an integer"),
            ("target_size = 32768\nmin_size = 2048\nmax_size = 131072", ">= 4096"),
            (
                "target_size = 32768\nmin_size = 65536\nmax_size = 131072",
                "min_size <= target_size <= max_size",
            ),
        ):
            self._refused(f"[extension.chunking]\n{sizes}", words)

    def test_backup_defaults_that_can_not_be_used_are_refused(self) -> None:
        qr_codec = "defaults.backup.qr_payload_codec must be 'raw' or 'base64'"
        qr_codec_missing = (
            "defaults.backup.qr_payload_codec is required and must be 'raw' or 'base64'"
        )
        codec = "defaults.backup.payload_codec must be 'auto', 'raw', or 'gzip'"
        key_mode = "defaults.backup.signing_key_mode must be 'embedded', 'sharded', or empty"

        self._refused("", qr_codec_missing, as_it_is=True)
        for line, words in (
            ('payload_codec = "auto"', qr_codec_missing),
            ('qr_payload_codec = ""', qr_codec),
            ('qr_payload_codec = "hex"', qr_codec),
        ):
            self._refused(
                f"[defaults.backup]\n{line}", words, read=load_cli_defaults, as_it_is=True
            )
        for line, words in (
            ('payload_codec = "brotli"', codec),
            ('payload_codec = ""', codec),
            ('signing_key_mode = "invalid"', key_mode),
        ):
            self._refused(f"[defaults.backup]\n{line}", words, read=load_cli_defaults)

    def test_app_settings_and_sections_that_can_not_be_used_are_refused(self) -> None:
        for toml, words in (
            ("[ui]\ntheme = 3", "^ui[.]theme must be a string"),
            ("[ui]\ntheme = ['nord']", "^ui[.]theme must be a string"),
            ("[ui]\nsee_through = 'yes'", "^ui[.]see_through must be a boolean"),
        ):
            self._refused(toml, words)
        for toml, words in (
            ('[ui]\nno_color = "maybe"', "ui.no_color must be a boolean"),
            ("ui = 3", "ui must be a table"),
            ("debug = 3", "debug must be a table"),
        ):
            self._refused(toml, words, read=load_cli_defaults)
        self._refused(
            "defaults = 3", "defaults must be a table", read=load_cli_defaults, as_it_is=True
        )


if __name__ == "__main__":
    unittest.main()
