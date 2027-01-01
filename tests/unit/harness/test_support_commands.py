"""A command must exit as expected and leave later commands isolated."""

from __future__ import annotations

import pytest

from ethernity.core.app_paths import XDG_CONFIG_ENV
from tests.support.commands import run_command

BACKUP = ["backup", "--input", "secret.txt"]


def test_a_command_that_was_expected_to_fail_and_did_not_is_a_failure() -> None:
    with pytest.raises(AssertionError, match="ended with exit code 0, not 1"):
        run_command([*BACKUP, "--preview"], expect=1)


def test_the_environment_is_changed_for_the_command_alone(tmp_path) -> None:
    folder = tmp_path / "ethernity"
    folder.mkdir()
    (folder / "config.toml").write_text("[page\nsize = ", encoding="utf-8")

    broken = run_command(BACKUP, env={XDG_CONFIG_ENV: str(tmp_path)}, expect=1)
    clean = run_command([*BACKUP, "--preview"])

    assert str(folder) in broken.output.replace("\n", "")
    assert "A4" in clean.output
