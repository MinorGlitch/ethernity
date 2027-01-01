"""Scriptable commands take omitted options from the saved settings, as the app does."""

from __future__ import annotations

from pathlib import Path

import pytest

from ethernity.app.desk.defaults import load_saved_settings_or_problem
from ethernity.app.desk.preferences import SettingsTaskState, save_settings
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.defaults import request_from_saved_defaults
from tests.support.commands import capture_request, run_command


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


def test_backup_uses_saved_settings_for_omitted_options(saved_config, tmp_path):
    _, state = capture_request("backup", "--input", "secret.txt", config=saved_config)

    assert state.config_path == saved_config
    assert state.recovery_method == "custom_shards"
    assert (state.shard_threshold, state.shard_count) == (3, 5)
    assert state.signing_key_mode == "sharded"
    assert (state.design, state.paper_size) == ("forge", "LETTER")
    assert state.base_dir == tmp_path / "saved-base"
    assert state.output_dir == tmp_path / "saved-out"
    assert isinstance(state, BackupRequest)


def test_backup_flags_override_saved_settings(saved_config, tmp_path):
    args = ["backup", "--input", "secret.txt"]
    args += ["--passphrase-words", "18", "--qr-chunk-size", "384"]
    args += ["--recovery-threshold", "2", "--recovery-count", "4"]
    args += ["--signing-key-mode", "embedded", "--design", "sentinel", "--paper", "A4"]
    args += ["--base-dir", str(tmp_path / "base"), "--output-dir", str(tmp_path / "out")]

    _, state = capture_request(*args, config=saved_config)

    assert state.recovery_method == "custom_shards"
    assert (state.shard_threshold, state.shard_count) == (2, 4)
    assert state.input_paths == [Path("secret.txt")]
    assert (state.passphrase_words, state.qr_chunk_size) == (18, 384)
    assert state.signing_key_mode == "embedded"
    assert (state.design, state.paper_size) == ("sentinel", "A4")
    assert state.base_dir == tmp_path / "base"
    assert state.output_dir == tmp_path / "out"


def test_backup_checks_one_explicit_quorum_value_against_the_saved_one(saved_config):
    args = ["backup", "--input", "secret.txt", "--recovery-threshold", "4"]

    _, state = capture_request(*args, config=saved_config)

    # 4 exceeds the built-in count of 3, but fits the saved count of 5.
    assert (state.shard_threshold, state.shard_count) == (4, 5)


def test_backup_rejects_a_flag_that_conflicts_with_the_saved_quorum(saved_config):
    args = ["backup", "--input", "secret.txt", "--recovery-count", "2"]

    result, state = capture_request(*args, config=saved_config, expect=1)

    assert state is None
    assert "Error: shard count must be at least the threshold" in result.output
    assert "Traceback" not in result.output


def test_backup_passphrase_only_flag_overrides_saved_recovery_sheets(saved_config):
    args = ["backup", "--input", "secret.txt", "--recovery-count", "0"]
    args += ["--signing-key-mode", "embedded"]

    _, state = capture_request(*args, config=saved_config)

    assert state.recovery_method == "single_phrase"
    assert state.shard_count == 0
    assert state.facts().recovery is None


def test_backup_without_saved_settings_keeps_the_recommended_setup():
    _, state = capture_request("backup", "--input", "secret.txt")

    assert state.config_path is None
    assert state.recovery_method == "recommended_shards"
    assert (state.shard_threshold, state.shard_count) == (2, 3)
    assert state.signing_key_mode == "embedded"
    assert (state.design, state.paper_size) == ("sentinel", "A4")
    assert state.base_dir is None
    assert state.output_dir is None


@pytest.mark.parametrize("command", ["rebuild", "replace-recovery-docs", "print-kit"])
def test_document_commands_use_the_saved_paper_and_design(saved_config, command):
    _, state = capture_request(command, config=saved_config)
    assert state.config_path == saved_config
    assert (state.design, state.paper_size) == ("forge", "LETTER")

    _, state = capture_request(
        command, "--design", "sentinel", "--paper", "A5", config=saved_config
    )
    assert (state.design, state.paper_size) == ("sentinel", "A5")


def test_print_kit_previews_saved_or_explicit_paper_and_design(saved_config: Path) -> None:
    args = ["--config", saved_config, "print-kit", "--preview"]

    assert "Letter, Forge" in run_command(args).output
    assert "A5, Sentinel" in run_command([*args, "--design", "sentinel", "--paper", "A5"]).output


def test_restore_uses_the_saved_output_folder_unless_one_is_given(saved_config, tmp_path):
    _, state = capture_request("restore", config=saved_config)

    assert state.output_path == tmp_path / "saved-recovered"

    _, state = capture_request("restore", "--output", tmp_path / "here", config=saved_config)
    assert state.output_path == tmp_path / "here"


@pytest.fixture(
    params=["[page\nsize = ", '[page]\nsize = "A0"\n', None],
    ids=["malformed", "bad-paper", "missing"],
)
def broken_config(tmp_path, request):
    path = tmp_path / "broken.toml"
    if request.param is not None:
        path.write_text(request.param, encoding="utf-8")
    yield path
    if request.param is None:
        assert not path.exists()
    else:
        assert path.read_text(encoding="utf-8") == request.param


def test_unusable_config_stops_the_command_before_review(broken_config):
    result, state = capture_request(
        "backup", "--input", "secret.txt", config=broken_config, expect=1
    )

    assert state is None
    message = result.stderr.replace("\n", "")
    if broken_config.exists():
        assert f"Error: config file {broken_config} is not usable" in message
    else:
        assert "config file not found" in message
        assert repr(str(broken_config)) in message
    assert "Traceback" not in result.output


def test_usable_settings_are_loaded_without_a_problem(saved_config):
    settings, problem = load_saved_settings_or_problem(saved_config)

    assert problem is None
    assert settings == SettingsTaskState.from_current(saved_config)


def test_a_broken_settings_file_gives_the_built_in_settings_and_says_so(broken_config):
    settings, problem = load_saved_settings_or_problem(broken_config)

    built_in = SettingsTaskState.from_current(DEFAULT_CONFIG_PATH)
    assert (settings.values, settings.options) == (built_in.values, built_in.options)
    # Settings are still saved to the broken file, never to the one that comes with the program.
    assert settings.config_path == broken_config
    assert problem is not None
    assert (problem.code, problem.severity) == ("SETTINGS_FILE_UNUSABLE", "warning")
    assert "built-in settings" in problem.message
    assert (
        request_from_saved_defaults(BackupRequest, {}, settings.values, settings.config_path)
        .facts()
        .recovery
        is not None
    )
