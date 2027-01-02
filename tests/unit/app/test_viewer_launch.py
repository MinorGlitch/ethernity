"""Starting the system viewer reports whether the system accepted the request."""

from __future__ import annotations

import sys
from pathlib import Path
from time import monotonic

import pytest

from ethernity.app import output_paths


class _Launcher:
    """A launcher that has already exited, or never does when status is None."""

    def __init__(self, status: int | None) -> None:
        self._status = status

    def wait(self, timeout: float | None = None) -> int:
        if self._status is None:
            raise output_paths.subprocess.TimeoutExpired("viewer", timeout or 0)
        return self._status


@pytest.mark.parametrize(
    "platform,statuses,fails",
    [
        # Viewers that all exit with 0 are in test_desktop_open.py.
        ("darwin", [1], True),
        ("linux", [0, 3], True),
        ("linux", [None, None], False),
        # A viewer that stays open does not hide the document that failed.
        ("linux", [None, 3], True),
        # Explorer exits with 1 even after it opens the document.
        ("win32", [1, 1], False),
    ],
)
def test_launcher_status_decides_whether_opening_failed(
    monkeypatch, platform, statuses, fails
) -> None:
    launchers = iter(statuses)
    monkeypatch.setattr(output_paths.sys, "platform", platform)
    monkeypatch.setattr(
        output_paths.subprocess, "Popen", lambda *_args, **_kwargs: _Launcher(next(launchers))
    )
    paths = (Path("backup.pdf"), Path("recovery.pdf"))

    if fails:
        with pytest.raises(OSError, match="did not start"):
            output_paths.open_documents(paths)
    else:
        output_paths.open_documents(paths)
    assert next(launchers, "all started") == "all started"


@pytest.mark.portability
@pytest.mark.skipif(sys.platform == "win32", reason="uses a POSIX launcher script")
def test_open_viewer_is_not_waited_for_or_allowed_to_write_to_the_terminal(
    monkeypatch, tmp_path, capfd
) -> None:
    launcher = tmp_path / ("open" if sys.platform == "darwin" else "xdg-open")
    launcher.write_text("#!/bin/sh\necho noise\necho noise >&2\nexec /bin/sleep 5\n")
    launcher.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr(output_paths, "_VIEWER_START_SECONDS", 0.5)

    started = monotonic()
    output_paths.open_folder(tmp_path)

    assert monotonic() - started < 4
    assert capfd.readouterr() == ("", "")


def test_a_web_page_goes_to_the_same_launcher(monkeypatch) -> None:
    commands = []

    def start(command, **_kwargs):
        commands.append(command)
        return _Launcher(0)

    monkeypatch.setattr(output_paths.sys, "platform", "linux")
    monkeypatch.setattr(output_paths.subprocess, "Popen", start)
    output_paths.open_page("https://example.org/page")
    assert commands == [["xdg-open", "https://example.org/page"]]


def test_missing_viewer_is_named(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(output_paths.sys, "platform", "linux")

    def missing(*_args, **_kwargs):
        raise FileNotFoundError(2, "No such file or directory", "xdg-open")

    monkeypatch.setattr(output_paths.subprocess, "Popen", missing)
    with pytest.raises(output_paths.ViewerLaunchError, match="xdg-open is not available"):
        output_paths.open_folder(tmp_path)
