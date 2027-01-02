"""No test reads or writes the settings, cache, state or logs of whoever runs the tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from ethernity.core import app_paths


@pytest.fixture(scope="session")
def settings_before_a_test() -> Path:
    """The settings folder that shared fixtures see, before a test has one of its own."""

    return app_paths.user_config_dir_path()


def test_the_app_has_no_folder_of_the_developer(
    run_folder: Path, settings_before_a_test: Path
) -> None:
    settings = app_paths.user_config_dir_path()
    folders = {
        "settings before a test": settings_before_a_test,
        "settings": settings,
        "settings file": app_paths.user_config_file_path(),
        "cache": app_paths.user_cache_dir_path(),
        "scratch": app_paths.runtime_scratch_dir_path(),
        "state": app_paths.user_state_dir_path(),
        "logs": app_paths.user_log_dir_path(),
    }

    outside = {name: path for name, path in folders.items() if not path.is_relative_to(run_folder)}
    assert not outside
    assert settings != settings_before_a_test, "tests share one settings folder"
    # An empty folder would hide a test that needs the app to make it.
    assert not settings.parent.exists()
