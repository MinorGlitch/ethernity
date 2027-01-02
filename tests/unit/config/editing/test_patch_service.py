"""Read and update the user's settings and explicit config files through the public service."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from ethernity.config import install
from ethernity.config.editing import service
from ethernity.config.editing.models import ConfigPatchError
from ethernity.config.editing.service import apply_config_patch, get_config_snapshot
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.core.app_paths import user_config_file_path

LETTER = {"values": {"page": {"size": "LETTER"}}}
INVALID_TOML = b'[defaults.backup\r\noutput_dir = "my only copy of this path"\r\n'


@pytest.fixture
def config(tmp_path: Path) -> Path:
    path = tmp_path / "config.toml"
    path.write_bytes(DEFAULT_CONFIG_PATH.read_bytes())
    return path


def test_reading_shipped_and_user_settings() -> None:
    initial = get_config_snapshot()
    assert initial.source == "default"
    assert initial.status == "valid" and initial.errors == ()
    assert initial.path == str(DEFAULT_CONFIG_PATH)
    assert initial.options["render_styles"] == [
        "archive",
        "forge",
        "ledger",
        "maritime",
        "sentinel",
    ]
    assert initial.options["onboarding_fields"] == list(install.ONBOARDING_FIELDS)
    assert not initial.onboarding["needed"]
    assert initial.onboarding["configured_fields"] == []
    assert initial.values["render"]["style"] == "sentinel"
    assert not user_config_file_path().exists()

    path = install.resolve_writable_config_path()
    current = get_config_snapshot()
    assert current.source == "user" and current.status == "valid"
    assert current.path == str(path) == str(user_config_file_path())


def test_settings_and_setup_answers_are_saved_together() -> None:
    chunking = {"target_size": 32768, "min_size": 8192, "max_size": 131072}
    values = {
        "render": {"style": "ledger"},
        "page": {"size": "LETTER"},
        "extension": {"chunking": chunking},
        "defaults": {
            "backup": {"output_dir": "/tmp/backups"},
            "add_files": {"base_dir": "/tmp/add-files-base", "qr_payload_codec": "base64"},
        },
    }
    marker = {"mark_complete": True, "configured_fields": ["page_size", "backup_output_dir"]}
    snapshot = apply_config_patch(None, {"values": values, "onboarding": marker})
    for saved in (snapshot.values, tomllib.loads(Path(snapshot.path).read_text(encoding="utf-8"))):
        assert saved["page"] == {"size": "LETTER"}
        assert saved["render"]["style"] == "ledger"
        assert saved["defaults"]["backup"]["output_dir"] == "/tmp/backups"
        assert saved["defaults"]["add_files"]["base_dir"] == "/tmp/add-files-base"
        assert saved["defaults"]["add_files"]["qr_payload_codec"] == "base64"
        assert saved["extension"]["chunking"] == chunking
    assert not snapshot.onboarding["needed"]
    assert snapshot.onboarding["configured_fields"] == ["backup_output_dir", "page_size"]

    reset = apply_config_patch(None, {"onboarding": {"mark_complete": False}})
    assert reset.onboarding["needed"]
    assert reset.onboarding["configured_fields"] == []


@pytest.mark.parametrize("existing", [False, True])
def test_patch_reverts_config_when_marker_write_fails(monkeypatch, existing) -> None:
    path = user_config_file_path()
    if existing:
        install.resolve_writable_config_path()
        original = path.read_bytes()

    def fail_marker(target: Path, text: str) -> None:
        assert target == install.first_run_onboarding_marker_path()
        assert tomllib.loads(path.read_text(encoding="utf-8"))["page"]["size"] == "LETTER"
        raise OSError("marker write failed")

    monkeypatch.setattr(install, "_write_text_atomic", fail_marker)
    with pytest.raises(OSError, match="marker write failed"):
        apply_config_patch(
            None, {**LETTER, "onboarding": {"mark_complete": True, "configured_fields": []}}
        )
    if existing:
        assert path.read_bytes() == original
    else:
        assert not path.exists()
    assert not install.first_run_onboarding_marker_path().exists()


@pytest.mark.parametrize(
    "patch",
    [
        {"values": "not-an-object"},
        {"values": {"page": {"size": "A0"}}},
        {"onboarding": {}},
        {**LETTER, "onboarding": {"configured_fields": []}},
    ],
)
def test_malformed_patches_are_refused(patch) -> None:
    with pytest.raises(ConfigPatchError) as raised:
        apply_config_patch(None, patch)
    assert raised.value.code == "CONFIG_INVALID_VALUE"
    assert not install.first_run_onboarding_marker_path().exists()
    assert not user_config_file_path().exists()


def test_refused_edit_does_not_migrate_existing_settings() -> None:
    path = install.resolve_writable_config_path()
    original = b'[page]\nsize = "A5"\n'
    path.write_bytes(original)
    with pytest.raises(ConfigPatchError) as raised:
        apply_config_patch(None, {"values": {"page": {"size": "A0"}}})
    assert raised.value.code == "CONFIG_INVALID_VALUE"
    assert path.read_bytes() == original
    assert not path.with_name("config.toml.bak").exists()


def test_explicit_config_neither_shows_nor_changes_setup(config) -> None:
    snapshot = get_config_snapshot(config)
    assert snapshot.source == "explicit"
    assert not snapshot.onboarding["needed"]
    assert snapshot.onboarding["configured_fields"] == []
    with pytest.raises(ConfigPatchError) as raised:
        apply_config_patch(config, {"onboarding": {"mark_complete": True}})
    assert raised.value.code == "CONFIG_CONFLICT"
    assert config.read_bytes() == DEFAULT_CONFIG_PATH.read_bytes()


@pytest.mark.parametrize(
    "values,code",
    [
        ({"unknown": {"value": True}}, "CONFIG_UNKNOWN_FIELD"),
        ({"extension": {"chunking": {"target_size": True}}}, "CONFIG_INVALID_VALUE"),
        (
            {"extension": {"chunking": {"target_size": 131072, "max_size": 65536}}},
            "CONFIG_INVALID_VALUE",
        ),
    ],
)
def test_invalid_settings_leave_the_file_unchanged(config, values, code) -> None:
    with pytest.raises(ConfigPatchError) as raised:
        apply_config_patch(config, {"values": values})
    assert raised.value.code == code
    assert config.read_bytes() == DEFAULT_CONFIG_PATH.read_bytes()


@pytest.mark.parametrize(
    "field",
    [
        "shard_threshold",
        "shard_count",
        "unlock_policy",
        "signing_key_mode",
        "signing_key_shard_threshold",
        "signing_key_shard_count",
    ],
)
def test_removed_update_policy_fields_are_named(config, field) -> None:
    with pytest.raises(ConfigPatchError) as raised:
        apply_config_patch(config, {"values": {"defaults": {"add_files": {field: 2}}}})
    assert raised.value.code == "CONFIG_UNKNOWN_FIELD"
    assert raised.value.details["field"] == f"values.defaults.add_files.{field}"


def test_edit_normalizes_paper_and_preserves_existing_design(config) -> None:
    original = config.read_text(encoding="utf-8")
    config.write_text(
        original.replace('size = "A4"', 'size = "Letter"', 1).replace(
            'style = "sentinel"', 'style = "ledger"', 1
        ),
        encoding="utf-8",
    )
    snapshot = apply_config_patch(config, {"values": {"ui": {"quiet": True}}})
    parsed = tomllib.loads(config.read_text(encoding="utf-8"))
    assert snapshot.status == "valid"
    assert parsed["page"]["size"] == "LETTER"
    assert parsed["ui"]["quiet"] is True
    assert parsed["render"]["style"] == snapshot.values["render"]["style"] == "ledger"


@pytest.mark.parametrize("size", ["A4", "A0"])
def test_saving_a_readable_config_keeps_no_extra_file(config, size) -> None:
    original = config.read_text(encoding="utf-8")
    config.write_text(original.replace('size = "A4"', f'size = "{size}"', 1), encoding="utf-8")
    snapshot = apply_config_patch(config, LETTER)
    assert snapshot.status == "valid"
    assert snapshot.kept_invalid_path is None
    assert list(config.parent.iterdir()) == [config]


@pytest.mark.parametrize("earlier_copy", [False, True])
def test_repair_keeps_the_original_bytes_and_never_overwrites_earlier_copies(
    config, earlier_copy
) -> None:
    config.write_bytes(INVALID_TOML)
    earlier = config.with_name("config.toml.invalid")
    if earlier_copy:
        earlier.write_bytes(b"earlier repair")
    current = get_config_snapshot(config)
    assert current.status == "invalid_toml" and current.errors
    assert current.values["page"]["size"] == "A4"

    snapshot = apply_config_patch(config, LETTER)
    assert snapshot.status == "valid"
    assert tomllib.loads(config.read_text(encoding="utf-8"))["page"]["size"] == "LETTER"
    kept = config.with_name("config.toml.invalid-2") if earlier_copy else earlier
    assert snapshot.kept_invalid_path == str(kept)
    assert kept.read_bytes() == INVALID_TOML
    if earlier_copy:
        assert earlier.read_bytes() == b"earlier repair"


def test_failed_repair_restores_the_unreadable_file_and_drops_the_copy(config, monkeypatch) -> None:
    config.write_bytes(INVALID_TOML)
    real_write = service.write_text_atomic

    def fail_once(target: Path, text: str) -> None:
        monkeypatch.setattr(service, "write_text_atomic", real_write)
        raise OSError("disk is full")

    monkeypatch.setattr(service, "write_text_atomic", fail_once)
    with pytest.raises(OSError, match="disk is full"):
        apply_config_patch(config, LETTER)
    assert list(config.parent.iterdir()) == [config]
    assert config.read_text(encoding="utf-8").splitlines() == INVALID_TOML.decode().splitlines()
