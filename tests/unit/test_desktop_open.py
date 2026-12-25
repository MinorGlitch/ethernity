"""System viewer commands use the same dispatch for folders and documents."""

from unittest.mock import Mock

import pytest

from ethernity.app import output_paths

pytestmark = pytest.mark.portability


@pytest.mark.parametrize(
    "platform,executable", [("darwin", "open"), ("win32", "explorer"), ("linux", "xdg-open")]
)
def test_system_viewer_uses_argument_lists(monkeypatch, tmp_path, platform, executable) -> None:
    commands = []
    paths = (tmp_path / "backup with spaces.pdf", tmp_path / "recovery.pdf")
    monkeypatch.setattr(output_paths.sys, "platform", platform)

    def launch(command, **_streams):
        commands.append(command)
        return Mock(wait=Mock(return_value=0))

    monkeypatch.setattr(output_paths.subprocess, "Popen", launch)

    output_paths.open_documents(paths)
    output_paths.open_folder(tmp_path)
    output_paths.open_documents(())

    expected = (
        [[executable, *(str(path) for path in paths)]]
        if platform == "darwin"
        else [[executable, str(path)] for path in paths]
    )
    assert commands == [*expected, [executable, str(tmp_path)]]
