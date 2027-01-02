"""Scriptable commands take omitted options from the saved settings, as the app does."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from ethernity.app.desk.defaults import load_saved_settings_or_problem
from ethernity.app.desk.preferences import SettingsTaskState, save_settings
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.core.app_paths import XDG_CONFIG_ENV
from ethernity.jobs.backup import service as backup_service
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.defaults import request_from_saved_defaults
from tests.support.commands import run_command


@pytest.fixture
def saved_config(tmp_path: Path) -> Path:
    """A config file whose saved settings all differ from the built-in defaults."""

    config_path = tmp_path / "config.toml"
    config_path.write_text(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    settings = SettingsTaskState.from_current(config_path)
    for key, value in {
        "render_style": "forge",
        "page_size": "LETTER",
        "backup_base_dir": "saved-base",
        "backup_output_dir": "saved-out",
        "backup_shard_threshold": 3,
        "backup_shard_count": 5,
        "backup_signing_key_mode": "sharded",
        "recover_output": "saved-recovered",
    }.items():
        settings.set_setting_value(key, value)
    assert save_settings(settings).problem is None
    return config_path


def test_backup_previews_the_saved_quorums_folders_and_print_settings(saved_config):
    args = ["--config", saved_config, "backup", "--input", "secret.txt", "--preview"]
    preview = run_command(args).output
    assert "5 shards; any 3 can restore" in preview
    assert "5 signing-key shards" in preview and "Any 3 can recover the signing key" in preview
    assert "Letter, Forge" in preview
    assert "saved-base" in preview and "saved-out" in preview

    assert "5 shards; any 4 can restore" in run_command([*args, "--recovery-threshold", "4"]).output
    refused = run_command([*args, "--recovery-count", "2"], expect=1)
    assert "Error: shard count must be at least the threshold" in refused.output


def test_phrase_only_overrides_both_saved_sets_of_shards(saved_config):
    preview = run_command(
        [
            "--config",
            saved_config,
            "backup",
            "--input",
            "secret.txt",
            "--preview",
            "--recovery-count",
            "0",
            "--signing-key-mode",
            "embedded",
        ]
    ).output
    assert "One recovery phrase" in preview
    assert "signing-key shards" not in preview and "5 shards" not in preview


def test_backup_flags_override_saved_settings(saved_config, tmp_path):
    args = ["backup", "--input", "secret.txt"]
    args += ["--passphrase-words", "18", "--qr-chunk-size", "384"]
    args += ["--recovery-threshold", "2", "--recovery-count", "4"]
    args += ["--signing-key-mode", "embedded", "--design", "sentinel", "--paper", "A4"]
    args += ["--base-dir", str(tmp_path / "base"), "--output-dir", str(tmp_path / "out")]
    with patch.object(
        backup_service, "create_backup", side_effect=OSError("cannot write")
    ) as create:
        result = run_command(["--config", saved_config, *args, "--yes"], expect=1)
    assert "cannot write" in result.output
    state = create.call_args.args[0]

    assert state.recovery_method == "custom_shards"
    assert (state.shard_threshold, state.shard_count) == (2, 4)
    assert state.input_paths == [Path("secret.txt")]
    assert (state.passphrase_words, state.qr_chunk_size) == (18, 384)
    assert state.signing_key_mode == "embedded"
    assert (state.design, state.paper_size) == ("sentinel", "A4")
    assert state.base_dir == tmp_path / "base"
    assert state.output_dir == tmp_path / "out"


@pytest.mark.parametrize("operation", ["rebuild", "replace-recovery-docs"])
def test_document_jobs_receive_saved_settings_unless_overridden(saved_config, operation):
    if operation == "rebuild":
        execute = "ethernity.jobs.rebuild.service.rebuild"
    else:
        execute = "ethernity.jobs.replace.service.replace_recovery_docs"
    args = [
        "--config",
        saved_config,
        operation,
        "--scan",
        "pages",
        "--passphrase",
        "secret",
        "--output-dir",
        "out",
        "--expected-head",
        "ab" * 32,
        "--yes",
    ]
    with patch(execute, side_effect=OSError("cannot write")) as write:
        for options, expected in [
            ([], ("forge", "LETTER")),
            (["--design", "sentinel", "--paper", "A5"], ("sentinel", "A5")),
        ]:
            result = run_command([*args, *options], expect=1)
            assert "cannot write" in result.output
            request = write.call_args.args[0]
            assert (request.design, request.paper_size) == expected


def test_print_kit_previews_saved_or_explicit_paper_and_design(saved_config: Path) -> None:
    args = ["--config", saved_config, "print-kit", "--preview"]

    assert "Letter, Forge" in run_command(args).output
    assert "A5, Sentinel" in run_command([*args, "--design", "sentinel", "--paper", "A5"]).output


def test_restore_previews_the_saved_or_explicit_destination(saved_config):
    args = [
        "--config",
        saved_config,
        "restore",
        "--scan",
        "pages",
        "--passphrase",
        "secret",
        "--preview",
    ]
    assert "saved-recovered" in run_command(args).output
    explicit = run_command([*args, "--output", "here"]).output
    assert "here" in explicit and "saved-recovered" not in explicit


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


def test_backup_finds_the_user_config_without_an_explicit_path(tmp_path, monkeypatch):
    monkeypatch.setenv(XDG_CONFIG_ENV, str(tmp_path))
    config = tmp_path / "ethernity" / "config.toml"
    config.parent.mkdir()
    config.write_text("[page\nsize = ", encoding="utf-8")
    args = ["backup", "--input", "secret.txt", "--preview"]

    refused = run_command(args, expect=1)
    assert str(config) in refused.stderr.replace("\n", "")

    config.unlink()
    assert "A4" in run_command(args).output


def test_unusable_config_stops_the_command_before_review(broken_config):
    result = run_command(
        ["--config", broken_config, "backup", "--input", "secret.txt", "--preview"], expect=1
    )
    assert "Documents to create" not in result.output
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
