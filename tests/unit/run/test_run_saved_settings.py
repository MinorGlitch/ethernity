"""Scriptable commands take omitted options from the saved settings, as the app does."""

from __future__ import annotations

from pathlib import Path

import pytest

from ethernity.app.desk.defaults import load_saved_settings_or_problem
from ethernity.app.desk.preferences import SettingsTaskState, save_settings
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.shared.defaults import state_from_saved_defaults
from tests.support.commands import asked_of_the_task, run_command


@pytest.fixture
def saved_config(tmp_path: Path) -> Path:
    """A config file whose saved settings all differ from the built-in defaults."""

    config_path = tmp_path / "config.toml"
    config_path.write_text(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    settings = SettingsTaskState.from_current(config_path)
    for key, value in {
        "render_style": "forge",
        "page_size": "LETTER",
        "backup_base_dir": str(tmp_path / "saved-base"),
        "backup_output_dir": str(tmp_path / "saved-out"),
        "backup_shard_threshold": 3,
        "backup_shard_count": 5,
        "backup_signing_key_mode": "sharded",
        "recover_output": str(tmp_path / "saved-recovered"),
    }.items():
        settings.set_setting_value(key, value)
    assert save_settings(settings).problem is None
    return config_path


def test_backup_uses_saved_settings_for_omitted_options(monkeypatch, saved_config, tmp_path):
    _, state = asked_of_the_task(
        monkeypatch, "backup", ["--config", saved_config, "backup", "--input", "secret.txt"]
    )

    assert state.config_path == saved_config
    assert state.recovery_method == "custom_shards"
    assert (state.shard_threshold, state.shard_count) == (3, 5)
    assert state.signing_key_mode == "sharded"
    assert (state.design, state.paper_size) == ("forge", "LETTER")
    assert state.base_dir == tmp_path / "saved-base"
    assert state.output_dir == tmp_path / "saved-out"
    assert isinstance(state, BackupRequest)


def test_backup_flags_override_saved_settings(monkeypatch, saved_config, tmp_path):
    args = ["backup", "--input", "secret.txt"]
    args += ["--recovery-threshold", "2", "--recovery-count", "4"]
    args += ["--signing-key-mode", "embedded", "--design", "sentinel", "--paper", "A4"]
    args += ["--base-dir", str(tmp_path / "base"), "--output-dir", str(tmp_path / "out")]

    _, state = asked_of_the_task(monkeypatch, "backup", ["--config", saved_config, *args])

    assert state.recovery_method == "custom_shards"
    assert (state.shard_threshold, state.shard_count) == (2, 4)
    assert state.signing_key_mode == "embedded"
    assert (state.design, state.paper_size) == ("sentinel", "A4")
    assert state.base_dir == tmp_path / "base"
    assert state.output_dir == tmp_path / "out"


def test_backup_checks_one_explicit_quorum_value_against_the_saved_one(monkeypatch, saved_config):
    args = ["backup", "--input", "secret.txt", "--recovery-threshold", "4"]

    _, state = asked_of_the_task(monkeypatch, "backup", ["--config", saved_config, *args])

    # 4 exceeds the built-in count of 3, but fits the saved count of 5.
    assert (state.shard_threshold, state.shard_count) == (4, 5)


def test_backup_rejects_a_flag_that_conflicts_with_the_saved_quorum(monkeypatch, saved_config):
    args = ["backup", "--input", "secret.txt", "--recovery-count", "2"]

    result, state = asked_of_the_task(
        monkeypatch, "backup", ["--config", saved_config, *args], expect=1
    )

    assert state is None
    assert "Error: shard count must be at least the threshold" in result.output
    assert "Traceback" not in result.output


def test_backup_passphrase_only_flag_overrides_saved_recovery_sheets(monkeypatch, saved_config):
    args = ["backup", "--input", "secret.txt", "--recovery-count", "0"]
    args += ["--signing-key-mode", "embedded"]

    _, state = asked_of_the_task(monkeypatch, "backup", ["--config", saved_config, *args])

    assert state.recovery_method == "single_phrase"
    assert state.facts().recovery is None


def test_backup_without_saved_settings_keeps_the_recommended_setup(monkeypatch):
    _, state = asked_of_the_task(monkeypatch, "backup", ["backup", "--input", "secret.txt"])

    assert state.config_path is None
    assert state.recovery_method == "recommended_shards"
    assert (state.shard_threshold, state.shard_count) == (2, 3)
    assert state.signing_key_mode == "embedded"
    assert (state.design, state.paper_size) == ("sentinel", "A4")
    assert state.base_dir is None
    assert state.output_dir is None


@pytest.mark.parametrize(
    ("module", "command"),
    [
        ("rebuild", "rebuild"),
        ("replace_recovery_docs", "replace-recovery-docs"),
    ],
)
def test_document_commands_use_the_saved_paper_and_design(
    monkeypatch, saved_config, module, command
):
    _, state = asked_of_the_task(monkeypatch, module, ["--config", saved_config, command])

    assert state.config_path == saved_config
    assert (state.design, state.paper_size) == ("forge", "LETTER")

    _, state = asked_of_the_task(
        monkeypatch,
        module,
        ["--config", saved_config, command, "--design", "sentinel", "--paper", "A5"],
    )

    assert (state.design, state.paper_size) == ("sentinel", "A5")


def test_print_kit_previews_saved_or_explicit_paper_and_design(saved_config: Path) -> None:
    args = ["--config", saved_config, "print-kit", "--preview"]

    assert "Letter, Forge" in run_command(args).output
    assert "A5, Sentinel" in run_command([*args, "--design", "sentinel", "--paper", "A5"]).output


def test_restore_uses_the_saved_output_folder_unless_one_is_given(
    monkeypatch, saved_config, tmp_path
):
    _, state = asked_of_the_task(monkeypatch, "restore", ["--config", saved_config, "restore"])

    assert state.output_path == tmp_path / "saved-recovered"

    _, state = asked_of_the_task(
        monkeypatch,
        "restore",
        ["--config", saved_config, "restore", "--output", str(tmp_path / "here")],
    )

    assert state.output_path == tmp_path / "here"


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("[page\nsize = ", "is not usable"),
        ('[page]\nsize = "A0"\n', "is not usable"),
    ],
)
def test_unusable_config_is_a_command_error_not_a_silent_fallback(
    monkeypatch, tmp_path, text, reason
):
    config_path = tmp_path / "broken.toml"
    config_path.write_text(text, encoding="utf-8")

    result, state = asked_of_the_task(
        monkeypatch,
        "backup",
        ["--config", config_path, "backup", "--input", "secret.txt"],
        expect=1,
    )

    assert state is None
    assert f"Error: config file {config_path} {reason}" in result.output.replace("\n", "")
    assert "Traceback" not in result.output


def test_missing_config_file_is_a_command_error(monkeypatch, tmp_path):
    missing = tmp_path / "absent.toml"

    result, state = asked_of_the_task(
        monkeypatch, "backup", ["--config", missing, "backup", "--input", "secret.txt"], expect=1
    )

    assert state is None
    assert "Error:" in result.output
    assert "Traceback" not in result.output


def test_usable_settings_are_loaded_without_a_problem(saved_config):
    settings, problem = load_saved_settings_or_problem(saved_config)

    assert problem is None
    assert settings == SettingsTaskState.from_current(saved_config)


@pytest.mark.parametrize("text", ["[page\nsize = ", '[page]\nsize = "A0"\n', None])
def test_a_broken_settings_file_gives_the_built_in_settings_and_says_so(tmp_path, text):
    config_path = tmp_path / "broken.toml"
    if text is not None:
        config_path.write_text(text, encoding="utf-8")

    settings, problem = load_saved_settings_or_problem(config_path)

    built_in = SettingsTaskState.from_current(DEFAULT_CONFIG_PATH)
    assert (settings.values, settings.options) == (built_in.values, built_in.options)
    # Settings are still saved to the broken file, never to the one that comes with the program.
    assert settings.config_path == config_path
    assert problem is not None
    assert (problem.code, problem.severity) == ("SETTINGS_FILE_UNUSABLE", "warning")
    assert "built-in settings" in problem.message
    assert (
        state_from_saved_defaults(BackupRequest, {}, settings.values, settings.config_path)
        .facts()
        .recovery
        is not None
    )
    assert not config_path.exists() or config_path.read_text(encoding="utf-8") == text
