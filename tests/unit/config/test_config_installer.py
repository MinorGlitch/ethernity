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
import tomllib
from pathlib import Path
from unittest import mock

import pytest

from ethernity import resources
from ethernity.config import install as installer, paths as config_paths
from ethernity.core import app_paths
from tests.support.commands import home_environment


@pytest.fixture
def config(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv(app_paths.XDG_CONFIG_ENV, str(tmp_path))
    return tmp_path / "ethernity" / "config.toml"


def test_onboarding_marker_keeps_only_last_configured_fields(config) -> None:
    assert installer.first_run_onboarding_needed()
    marker = installer.mark_first_run_onboarding_complete()
    assert marker == config.with_name(".first_run_onboarding_v1.done")
    assert marker.is_file()
    assert not installer.first_run_onboarding_needed()
    assert installer.first_run_onboarding_configured_fields() == frozenset()

    style = installer.ONBOARDING_FIELD_RENDER_STYLE
    sharding = installer.ONBOARDING_FIELD_SHARDING
    for fields in ({style, sharding}, {style}, {sharding}):
        installer.mark_first_run_onboarding_complete(configured_fields=fields)
        assert installer.first_run_onboarding_configured_fields() == fields


def test_onboarding_ignores_unknown_fields_but_rejects_broken_markers(config) -> None:
    marker = config.with_name(".first_run_onboarding_v1.done")
    marker.parent.mkdir()
    marker.write_text("{not-json}\n", encoding="utf-8")
    assert installer.first_run_onboarding_needed()
    assert installer.first_run_onboarding_configured_fields() == frozenset()

    page = installer.ONBOARDING_FIELD_PAGE_SIZE
    data = {"version": 1, "configured_fields": [page, "unknown_field"]}
    marker.write_text(json.dumps(data), encoding="utf-8")
    assert not installer.first_run_onboarding_needed()
    assert installer.first_run_onboarding_configured_fields() == {page}


def test_first_run_defaults_update_existing_config(config) -> None:
    config.parent.mkdir()
    config.write_text(
        '[render]\nstyle = "sentinel"\n\n[defaults.backup]\n'
        'payload_codec = "auto"\nqr_payload_codec = "raw"\n',
        encoding="utf-8",
    )
    updated = installer.apply_first_run_defaults(
        config,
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
    assert updated == config
    parsed = tomllib.loads(config.read_text(encoding="utf-8"))
    assert parsed["render"]["style"] == "forge"
    assert parsed["page"]["size"] == "LETTER"
    assert parsed["qr"]["error"] == "Q"
    assert parsed["qr"]["chunk_size"] == 384
    backup = parsed["defaults"]["backup"]
    assert backup["payload_codec"] == "gzip"
    assert backup["qr_payload_codec"] == "base64"
    assert backup["output_dir"] == "/tmp/backups"
    assert backup["shard_threshold"] == 2
    assert backup["shard_count"] == 3
    assert backup["signing_key_mode"] == "sharded"


def test_update_and_insert_keep_dotted_style() -> None:
    original = 'defaults.backup.payload_codec = "raw"\ndefaults.backup.qr_payload_codec = "raw"\n'
    changed = installer._upsert_table_key(
        original, table="defaults.backup", key="payload_codec", value='"gzip"'
    )
    updated = installer._upsert_table_key(
        changed, table="defaults.backup", key="output_dir", value='"/tmp/backups"'
    )
    assert "[defaults.backup]" not in updated
    assert tomllib.loads(updated)["defaults"]["backup"] == {
        "payload_codec": "gzip",
        "qr_payload_codec": "raw",
        "output_dir": "/tmp/backups",
    }


def test_upsert_table_key_adds_below_the_last_key_of_the_table() -> None:
    text = "[ui]\nquiet = true\n\n# About updates.\n[updates]\ncheck = true\n"
    added = installer._upsert_table_key(text, table="ui", key="new", value="1")
    assert added == text.replace("quiet = true\n", "quiet = true\nnew = 1\n")

    empty = "[ui]\n\n# About updates.\n[updates]\n"
    added = installer._upsert_table_key(empty, table="ui", key="new", value="1")
    assert added == empty.replace("[ui]\n", "[ui]\nnew = 1\n")


def test_user_config_dir_precedence(monkeypatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv(app_paths.XDG_CONFIG_ENV, "/tmp/xdg")
    assert app_paths.user_config_dir_path() == Path("/tmp/xdg/ethernity")

    monkeypatch.delenv(app_paths.XDG_CONFIG_ENV)
    monkeypatch.setattr(
        app_paths, "user_config_dir", lambda *args, **kwargs: "/opt/config/ethernity"
    )
    assert app_paths.user_config_dir_path() == Path("/opt/config/ethernity")

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(Path, "home", lambda: Path("/Users/example"))
    assert app_paths.user_config_dir_path() == Path("/Users/example/.config/ethernity")


def test_only_supported_installed_designs_are_listed(tmp_path, monkeypatch) -> None:
    root = tmp_path / "designs"
    monkeypatch.setattr(installer, "DESIGNS_RESOURCE_ROOT", root)
    assert installer.list_render_styles() == {}
    for name in (
        "ledger",
        "maritime",
        "archive_stack",
        "maritime_ledger",
        "shadow_archive",
        ".hidden",
    ):
        (root / name).mkdir(parents=True)
        for filename in installer.RENDER_STYLE_FILENAMES:
            (root / name / filename).write_text(f"{name}:{filename}", encoding="utf-8")
    (root / "file.txt").touch()
    (root / "invalid").mkdir()
    (root / "_shared").mkdir()
    assert installer.list_render_styles() == {
        "ledger": root / "ledger",
        "maritime": root / "maritime",
    }


def test_resolve_render_style_path_variants(monkeypatch) -> None:
    designs = {"Ledger": Path("/tmp/ledger"), "forge": Path("/tmp/forge")}
    monkeypatch.setattr(installer, "list_render_styles", lambda: designs)
    assert installer.resolve_render_style_path("forge") == designs["forge"]
    assert installer.resolve_render_style_path("ledger") == designs["Ledger"]
    with pytest.raises(ValueError, match="cannot be empty"):
        installer.resolve_render_style_path("   ")
    with pytest.raises(ValueError, match="unknown render style"):
        installer.resolve_render_style_path("nope")


def test_only_the_user_config_is_required_for_initialization(config) -> None:
    assert (
        installer.DEFAULT_CONFIG_PATH
        == Path(resources.__file__).resolve().parent / "config" / "config.toml"
    )
    paths = config_paths.build_config_paths()
    assert paths == config_paths.ConfigPaths(config.parent, config, (config,))
    assert installer.user_config_needs_init()
    assert installer.init_user_config() == config.parent
    assert config.read_bytes() == installer.DEFAULT_CONFIG_PATH.read_bytes()
    assert not installer.user_config_needs_init()
    assert installer.resolve_config_path() == config


def test_all_required_files_must_exist(config, monkeypatch) -> None:
    config.parent.mkdir()
    config.touch()
    missing = config.with_name("another.toml")
    paths = config_paths.ConfigPaths(config.parent, config, (config, missing))
    monkeypatch.setattr(installer, "build_config_paths", lambda: paths)
    assert installer.user_config_needs_init()
    missing.touch()
    assert not installer.user_config_needs_init()


def test_explicit_config_path_resolves_without_initialization(tmp_path) -> None:
    with mock.patch.dict(os.environ, home_environment(tmp_path)):
        assert installer.resolve_config_path("custom.toml") == Path("custom.toml")
        assert installer.resolve_config_path("~/custom.toml") == tmp_path / "custom.toml"


def test_init_failure_falls_back_to_shipped_config_even_when_user_file_exists(config) -> None:
    config.parent.mkdir()
    config.write_text("x", encoding="utf-8")
    with mock.patch.object(installer, "_copy_if_missing", side_effect=OSError("denied")):
        with pytest.raises(OSError, match="unable to create config dir"):
            installer.init_user_config()
        assert installer.resolve_config_path() == installer.DEFAULT_CONFIG_PATH


def test_initialization_migrates_existing_config_only_once(config) -> None:
    config.parent.mkdir()
    original = '[defaults.backup]\npayload_codec = "auto"\n'
    config.write_text(original, encoding="utf-8")
    assert installer.init_user_config() == config.parent
    assert 'qr_payload_codec = "raw"' in config.read_text(encoding="utf-8")
    assert config.with_suffix(".toml.bak").read_text(encoding="utf-8") == original
    config.write_text(original, encoding="utf-8")
    assert installer._migrate_user_config(config)
    assert not installer._migrate_user_config(config)


def test_missing_qr_codec_respects_table_style() -> None:
    inject = installer._inject_missing_backup_qr_payload_codec
    migrated = inject("[ui]\nquiet = false\n")
    assert migrated and "[defaults.backup]" in migrated and 'qr_payload_codec = "raw"' in migrated
    dotted = inject('defaults.backup.payload_codec = "auto"\n')
    assert dotted and "[defaults.backup]" not in dotted
    assert 'defaults.backup.qr_payload_codec = "raw"' in dotted
    assert tomllib.loads(dotted)["defaults"]["backup"]["qr_payload_codec"] == "raw"
    assert inject("defaults = 3\n") is None
    assert inject('[defaults]\nbackup = { payload_codec = "auto" }\n') is None


def test_add_missing_update_check_keeps_the_rest(subtests) -> None:
    cases = {
        "missing": "[ui]\nquiet = true # mine\n",
        "no key": "[updates]\n# mine\n\n[ui]\nquiet = true\n",
        "dotted": "updates.other = 1\n",
        "empty": "",
    }
    for name, text in cases.items():
        with subtests.test(case=name):
            migrated = installer._add_missing_update_check(text) or ""
            data = tomllib.loads(migrated)
            assert data["updates"].pop("check") is False
            before = tomllib.loads(text)
            assert data == {**before, "updates": before.get("updates", {})}
            assert ("# mine" in migrated) == ("# mine" in text)
            assert installer._add_missing_update_check(migrated) is None


def test_add_missing_update_check_leaves_other_files_alone(subtests) -> None:
    for text in (
        "[updates]\ncheck = true\n",
        "updates.check = true\n",
        "updates = { other = 1 }\n",
        "updates = 3\n",
        "[ui\n",
    ):
        with subtests.test(case=text):
            assert installer._add_missing_update_check(text) is None


def test_add_missing_theme_keeps_the_rest(subtests) -> None:
    cases = {
        "no table": "[page]\nsize = 'A4' # mine\n",
        "no keys": "[ui]\nquiet = true # mine\n\n[updates]\ncheck = true\n",
        "one of them": '[ui]\ntheme = "nord" # mine\n',
        "dotted": "ui.quiet = true # mine\n",
        "Windows": "[ui]\r\nquiet = true # mine\r\n[page]\r\n",
        "empty": "",
    }
    for name, text in cases.items():
        with subtests.test(case=name):
            migrated = installer._add_missing_theme(text) or ""
            before = tomllib.loads(text)
            usual = {"theme": "ethernity", "see_through": False}
            assert tomllib.loads(migrated) == {**before, "ui": {**usual, **before.get("ui", {})}}
            assert ("# mine" in migrated) == ("# mine" in text)
            assert ("\r\n" in migrated) == ("\r\n" in text)
            assert installer._add_missing_theme(migrated) is None


def test_add_missing_theme_leaves_other_files_alone(subtests) -> None:
    for text in (
        '[ui]\ntheme = "nord"\nsee_through = true\n',
        "ui = { quiet = true }\n",
        "ui = 3\n",
        "[ui\n",
    ):
        with subtests.test(case=text):
            assert installer._add_missing_theme(text) is None


def test_shipped_config_includes_update_table_and_needs_no_migrations() -> None:
    shipped = installer.DEFAULT_CONFIG_PATH.read_text(encoding="utf-8")
    assert "\n".join(installer._UPDATES_TABLE) + "\n" in shipped
    assert installer._apply_config_migrations(shipped, installer._CONFIG_MIGRATIONS) == (
        shipped,
        (),
    )


def test_migration_only_updates_existing_utf8_files(config) -> None:
    installer.migrate_existing_user_config()
    assert not config.parent.exists()
    config.parent.mkdir()
    config.write_bytes(b"\xff")
    installer.migrate_existing_user_config()
    assert config.read_bytes() == b"\xff"

    original = '[page]\nsize = "LETTER"\n'
    config.write_text(original, encoding="utf-8")
    installer.migrate_existing_user_config()
    migrated = tomllib.loads(config.read_text(encoding="utf-8"))
    assert migrated["page"] == {"size": "LETTER"}
    assert migrated["updates"] == {"check": False}
    assert migrated["ui"] == {"theme": "ethernity", "see_through": False}
    assert config.with_suffix(".toml.bak").read_text(encoding="utf-8") == original


@pytest.mark.skipif(sys.platform == "win32", reason="Windows needs permission to make symlinks")
def test_migrated_file_keeps_line_endings_and_stays_a_link(config, subtests) -> None:
    config.parent.mkdir()
    kept = config.parent.parent / "dotfiles" / "ethernity.toml"
    kept.parent.mkdir()
    config.symlink_to(kept)
    for ending in ("\n", "\r\n"):
        with subtests.test(ending=ending):
            kept.write_text('[page]\nsize = "A5" # mine\n', encoding="utf-8", newline=ending)
            installer.migrate_existing_user_config()
            assert config.is_symlink()
            migrated = kept.read_bytes().decode()
            assert 'theme = "ethernity"' in migrated
            assert f'size = "A5" # mine{ending}' in migrated
            assert migrated.replace(ending, "") == "".join(migrated.splitlines())
            assert list(kept.parent.iterdir()) == [kept]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
def test_migration_preserves_permissions(config, subtests) -> None:
    config.parent.mkdir()
    for rights in (0o600, 0o640, 0o644):
        with subtests.test(rights=oct(rights)):
            config.write_text('[page]\nsize = "A5"\n', encoding="utf-8")
            config.chmod(rights)
            installer.migrate_existing_user_config()
            assert 'theme = "ethernity"' in config.read_text(encoding="utf-8")
            assert config.stat().st_mode & 0o777 == rights


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="Folder cannot be locked")
def test_link_into_locked_folder_is_replaced(config) -> None:
    kept = config.parent.parent / "store" / "ethernity.toml"
    kept.parent.mkdir()
    config.parent.mkdir()
    kept.write_text('[page]\nsize = "A5"\n', encoding="utf-8")
    config.symlink_to(kept)
    kept.parent.chmod(0o500)
    try:
        installer.migrate_existing_user_config()
    finally:
        kept.parent.chmod(0o700)

    assert not config.is_symlink()
    assert 'size = "A5"' in config.read_text(encoding="utf-8")
    assert 'theme = "ethernity"' in config.read_text(encoding="utf-8")
    assert "theme" not in kept.read_text(encoding="utf-8")


def test_config_migrations_record_changes_in_order_and_skip_noops() -> None:
    steps = (
        installer.ConfigMigrationStep("first", lambda text: text.replace("[x]", "[y]")),
        installer.ConfigMigrationStep("noop", lambda text: text),
        installer.ConfigMigrationStep("second", lambda text: text.replace("[y]", "[z]")),
    )
    assert installer._apply_config_migrations("[x]\n", steps) == ("[z]\n", ("first", "second"))
