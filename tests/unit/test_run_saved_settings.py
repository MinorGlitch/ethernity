"""Scriptable commands take omitted options from the saved settings, as the app does."""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.run.cli import cli
from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.saved_defaults import load_saved_settings_or_problem, state_from_saved_defaults
from ethernity.tasks.settings import SettingsTaskState


@pytest.fixture(autouse=True)
def _without_user_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))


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
    assert settings.execute().ok
    return config_path


@pytest.fixture
def run_command(monkeypatch: pytest.MonkeyPatch):
    """Invoke a command and return the result with the task state it would have run."""

    def invoke(module: str, args: list[str], config_path: Path | None = None):
        states = []
        monkeypatch.setattr(
            f"ethernity.run.commands.{module}.run_task",
            lambda state, **_options: states.append(state),
        )
        config_args = [] if config_path is None else ["--config", str(config_path)]
        result = CliRunner().invoke(cli, [*config_args, *args])
        return result, (states[0] if states else None)

    return invoke


def test_backup_uses_saved_settings_for_omitted_options(run_command, saved_config, tmp_path):
    result, state = run_command("backup", ["backup", "--input", "secret.txt"], saved_config)

    assert result.exit_code == 0, result.output
    assert state.config_path == saved_config
    assert state.recovery_method == "custom_shards"
    assert (state.shard_threshold, state.shard_count) == (3, 5)
    assert state.signing_key_mode == "sharded"
    assert (state.design, state.paper_size) == ("forge", "LETTER")
    assert state.base_dir == tmp_path / "saved-base"
    assert state.output_dir == tmp_path / "saved-out"
    request = state.to_backup_request()
    assert (request.shard_threshold, request.shard_count) == (3, 5)


def test_backup_flags_override_saved_settings(run_command, saved_config, tmp_path):
    args = ["backup", "--input", "secret.txt"]
    args += ["--recovery-threshold", "2", "--recovery-count", "4"]
    args += ["--signing-key-mode", "embedded", "--design", "sentinel", "--paper", "A4"]
    args += ["--base-dir", str(tmp_path / "base"), "--output-dir", str(tmp_path / "out")]

    result, state = run_command("backup", args, saved_config)

    assert result.exit_code == 0, result.output
    assert state.recovery_method == "custom_shards"
    assert (state.shard_threshold, state.shard_count) == (2, 4)
    assert state.signing_key_mode == "embedded"
    assert (state.design, state.paper_size) == ("sentinel", "A4")
    assert state.base_dir == tmp_path / "base"
    assert state.output_dir == tmp_path / "out"


def test_backup_checks_one_explicit_quorum_value_against_the_saved_one(run_command, saved_config):
    args = ["backup", "--input", "secret.txt", "--recovery-threshold", "4"]

    result, state = run_command("backup", args, saved_config)

    # 4 exceeds the built-in count of 3, but fits the saved count of 5.
    assert result.exit_code == 0, result.output
    assert (state.shard_threshold, state.shard_count) == (4, 5)


def test_backup_rejects_a_flag_that_conflicts_with_the_saved_quorum(run_command, saved_config):
    args = ["backup", "--input", "secret.txt", "--recovery-count", "2"]

    result, state = run_command("backup", args, saved_config)

    assert state is None
    assert result.exit_code == 1
    assert "Error: shard count must be at least the threshold" in result.output
    assert "Traceback" not in result.output


def test_backup_passphrase_only_flag_overrides_saved_recovery_sheets(run_command, saved_config):
    args = ["backup", "--input", "secret.txt", "--recovery-count", "0"]
    args += ["--signing-key-mode", "embedded"]

    result, state = run_command("backup", args, saved_config)

    assert result.exit_code == 0, result.output
    assert state.recovery_method == "single_phrase"
    assert state.to_backup_request().shard_count is None


def test_backup_without_saved_settings_keeps_the_recommended_setup(run_command):
    result, state = run_command("backup", ["backup", "--input", "secret.txt"])

    assert result.exit_code == 0, result.output
    assert state.config_path is None
    assert state.recovery_method == "recommended_shards"
    assert (state.shard_threshold, state.shard_count) == (2, 3)
    assert state.signing_key_mode == "embedded"
    assert (state.design, state.paper_size) == ("sentinel", "A4")
    assert state.base_dir is None
    assert state.output_dir is None
    assert state.to_backup_request().output_dir is None


@pytest.mark.parametrize(
    ("module", "command"),
    [
        ("rebuild", "rebuild"),
        ("replace_recovery_docs", "replace-recovery-docs"),
        ("kit", "print-kit"),
    ],
)
def test_document_commands_use_the_saved_paper_and_design(
    run_command, saved_config, module, command
):
    result, state = run_command(module, [command], saved_config)

    assert result.exit_code == 0, result.output
    assert state.config_path == saved_config
    assert (state.design, state.paper_size) == ("forge", "LETTER")

    result, state = run_command(
        module, [command, "--design", "sentinel", "--paper", "A5"], saved_config
    )

    assert result.exit_code == 0, result.output
    assert (state.design, state.paper_size) == ("sentinel", "A5")


def test_restore_uses_the_saved_output_folder_unless_one_is_given(
    run_command, saved_config, tmp_path
):
    result, state = run_command("restore", ["restore"], saved_config)

    assert result.exit_code == 0, result.output
    assert state.output_path == tmp_path / "saved-recovered"

    result, state = run_command(
        "restore", ["restore", "--output", str(tmp_path / "here")], saved_config
    )

    assert result.exit_code == 0, result.output
    assert state.output_path == tmp_path / "here"


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("[page\nsize = ", "is not usable"),
        ('[page]\nsize = "A0"\n', "is not usable"),
    ],
)
def test_unusable_config_is_a_command_error_not_a_silent_fallback(
    run_command, tmp_path, text, reason
):
    config_path = tmp_path / "broken.toml"
    config_path.write_text(text, encoding="utf-8")

    result, state = run_command("backup", ["backup", "--input", "secret.txt"], config_path)

    assert state is None
    assert result.exit_code == 1
    assert f"Error: config file {config_path} {reason}" in result.output.replace("\n", "")
    assert "Traceback" not in result.output


def test_missing_config_file_is_a_command_error(run_command, tmp_path):
    missing = tmp_path / "absent.toml"

    result, state = run_command("backup", ["backup", "--input", "secret.txt"], missing)

    assert state is None
    assert result.exit_code == 1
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
    assert state_from_saved_defaults(BackupTaskState, {}, settings).facts().recovery is not None
    assert not config_path.exists() or config_path.read_text(encoding="utf-8") == text
