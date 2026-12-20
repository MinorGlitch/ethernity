from __future__ import annotations

import tempfile
import tomllib
from pathlib import Path
from typing import Any, cast
from unittest import mock

import pytest

import ethernity.config.install as installer
from ethernity.config.editing import service
from ethernity.config.editing.models import ConfigPatchError
from ethernity.config.editing.service import apply_config_patch
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from tests.unit.config.editing._support import isolated_user_config, temporary_config_path


def test_patch_updates_values_and_onboarding_marker() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        config_root = Path(tmpdir) / "config"
        with isolated_user_config(config_root):
            snapshot = apply_config_patch(
                None,
                {
                    "values": {
                        "render": {"style": "ledger"},
                        "page": {"size": "LETTER"},
                        "extension": {
                            "chunking": {
                                "target_size": 32768,
                                "min_size": 8192,
                                "max_size": 131072,
                            }
                        },
                        "defaults": {
                            "backup": {"output_dir": "/tmp/backups"},
                            "add_files": {
                                "base_dir": "/tmp/add-files-base",
                                "qr_payload_codec": "base64",
                            },
                        },
                    },
                    "onboarding": {
                        "mark_complete": True,
                        "configured_fields": ["page_size", "backup_output_dir"],
                    },
                },
            )
            parsed = tomllib.loads(Path(snapshot.path).read_text(encoding="utf-8"))

    defaults = cast(dict[str, Any], snapshot.values["defaults"])
    render = cast(dict[str, Any], snapshot.values["render"])
    backup = cast(dict[str, Any], defaults["backup"])
    add_files = cast(dict[str, Any], defaults["add_files"])
    extension = cast(dict[str, Any], snapshot.values["extension"])
    extension_chunking = cast(dict[str, Any], extension["chunking"])

    assert snapshot.values["page"] == {"size": "LETTER"}
    assert render["style"] == "ledger"
    assert backup["output_dir"] == "/tmp/backups"
    assert add_files["base_dir"] == "/tmp/add-files-base"
    assert add_files["qr_payload_codec"] == "base64"
    assert extension_chunking == {
        "target_size": 32768,
        "min_size": 8192,
        "max_size": 131072,
    }
    assert not snapshot.onboarding["needed"]
    assert snapshot.onboarding["configured_fields"] == ["backup_output_dir", "page_size"]
    assert parsed["page"]["size"] == "LETTER"
    assert parsed["render"]["style"] == "ledger"
    assert parsed["defaults"]["backup"]["output_dir"] == "/tmp/backups"
    assert parsed["defaults"]["add_files"]["base_dir"] == "/tmp/add-files-base"
    assert parsed["defaults"]["add_files"]["qr_payload_codec"] == "base64"
    assert parsed["extension"]["chunking"] == extension_chunking


def test_patch_repairs_invalid_current_values() -> None:
    with temporary_config_path(
        DEFAULT_CONFIG_PATH.read_text(encoding="utf-8").replace(
            'size = "A4"',
            'size = "Letter"',
            1,
        )
    ) as path:
        snapshot = apply_config_patch(path, {"values": {"ui": {"quiet": True}}})
        parsed = tomllib.loads(path.read_text(encoding="utf-8"))

    assert snapshot.status == "valid"
    assert parsed["page"]["size"] == "LETTER"
    assert parsed["ui"]["quiet"] is True


def test_patch_repairs_invalid_toml() -> None:
    with temporary_config_path('[defaults.backup\noutput_dir = "oops"\n') as path:
        snapshot = apply_config_patch(path, {"values": {"page": {"size": "LETTER"}}})
        parsed = tomllib.loads(path.read_text(encoding="utf-8"))

    assert snapshot.status == "valid"
    assert parsed["page"]["size"] == "LETTER"


INVALID_TOML = '[defaults.backup\r\noutput_dir = "my only copy of this path"\r\n'


def test_repairing_invalid_toml_keeps_the_unreadable_file() -> None:
    with temporary_config_path() as path:
        path.write_bytes(INVALID_TOML.encode())
        snapshot = apply_config_patch(path, {"values": {"page": {"size": "LETTER"}}})
        kept_path = path.with_name("config.toml.invalid")

        assert snapshot.status == "valid"
        assert snapshot.kept_invalid_path == str(kept_path)
        assert kept_path.read_bytes() == INVALID_TOML.encode()
        assert tomllib.loads(path.read_text(encoding="utf-8"))["page"]["size"] == "LETTER"


def test_repairing_invalid_toml_never_overwrites_an_earlier_kept_file() -> None:
    with temporary_config_path() as path:
        earlier = path.with_name("config.toml.invalid")
        earlier.write_text("kept by an earlier repair", encoding="utf-8")
        path.write_bytes(INVALID_TOML.encode())

        snapshot = apply_config_patch(path, {"values": {"page": {"size": "LETTER"}}})

        assert earlier.read_text(encoding="utf-8") == "kept by an earlier repair"
        assert snapshot.kept_invalid_path == str(path.with_name("config.toml.invalid-2"))
        assert Path(snapshot.kept_invalid_path).read_bytes() == INVALID_TOML.encode()


def test_saving_a_readable_config_keeps_no_extra_file() -> None:
    wrong_value = DEFAULT_CONFIG_PATH.read_text(encoding="utf-8").replace(
        'size = "A4"', 'size = "A0"', 1
    )
    for initial_text in (DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"), wrong_value):
        with temporary_config_path(initial_text) as path:
            snapshot = apply_config_patch(path, {"values": {"page": {"size": "LETTER"}}})

            assert snapshot.status == "valid"
            assert snapshot.kept_invalid_path is None
            assert sorted(item.name for item in path.parent.iterdir()) == ["config.toml"]


def test_failed_repair_restores_the_unreadable_file_and_drops_the_copy() -> None:
    with temporary_config_path() as path:
        path.write_bytes(INVALID_TOML.encode())
        real_write = service.write_text_atomic
        failed = []

        def fail_once(target: Path, text: str) -> None:
            if not failed:
                failed.append(target)
                raise OSError("disk is full")
            real_write(target, text)

        with mock.patch.object(service, "write_text_atomic", side_effect=fail_once):
            with pytest.raises(OSError, match="disk is full"):
                apply_config_patch(path, {"values": {"page": {"size": "LETTER"}}})

        assert sorted(item.name for item in path.parent.iterdir()) == ["config.toml"]
        assert "my only copy of this path" in path.read_text(encoding="utf-8")


def test_patch_resets_onboarding_marker() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        config_root = Path(tmpdir) / "config"
        with isolated_user_config(config_root):
            apply_config_patch(
                None,
                {
                    "onboarding": {
                        "mark_complete": True,
                        "configured_fields": ["page_size"],
                    }
                },
            )
            snapshot = apply_config_patch(
                None,
                {"onboarding": {"mark_complete": False}},
            )

    assert snapshot.onboarding["needed"]
    assert snapshot.onboarding["configured_fields"] == []


def test_patch_preserves_existing_render_style() -> None:
    initial = DEFAULT_CONFIG_PATH.read_text(encoding="utf-8").replace(
        '[render]\nstyle = "sentinel"',
        '[render]\nstyle = "ledger"',
        1,
    )
    with temporary_config_path(initial) as path:
        snapshot = apply_config_patch(path, {"values": {"ui": {"quiet": True}}})
        parsed = tomllib.loads(path.read_text(encoding="utf-8"))

    render = cast(dict[str, Any], snapshot.values["render"])
    assert render["style"] == "ledger"
    assert parsed["render"]["style"] == "ledger"


def test_patch_reverts_config_when_marker_write_fails() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        config_root = Path(tmpdir) / "config"
        with isolated_user_config(config_root):
            config_path = installer.resolve_writable_config_path(None)
            original = config_path.read_text(encoding="utf-8")
            original_write_text_atomic = installer._write_text_atomic

            def _fail_on_marker(path: Path, text: str) -> None:
                if path.name == ".first_run_onboarding_v1.done":
                    raise OSError("marker write failed")
                original_write_text_atomic(path, text)

            with (
                mock.patch(
                    "ethernity.config.editing.service.write_text_atomic",
                    side_effect=_fail_on_marker,
                ),
                mock.patch.object(
                    installer,
                    "_write_text_atomic",
                    side_effect=_fail_on_marker,
                ),
                pytest.raises(OSError),
            ):
                apply_config_patch(
                    None,
                    {
                        "values": {"page": {"size": "LETTER"}},
                        "onboarding": {"mark_complete": True, "configured_fields": []},
                    },
                )

            assert config_path.read_text(encoding="utf-8") == original


def test_invalid_values_do_not_initialize_user_config() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        config_root = Path(tmpdir) / "config"
        config_path = config_root / "config.toml"
        with isolated_user_config(config_root):
            with pytest.raises(ConfigPatchError) as raised:
                apply_config_patch(None, {"values": "not-an-object"})

    assert raised.value.code == "CONFIG_INVALID_VALUE"
    assert not config_path.exists()
