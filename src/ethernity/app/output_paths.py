from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from time import monotonic

# Launchers normally exit at once. One still running by then is showing the file itself.
_VIEWER_START_SECONDS = 2.0


class ViewerLaunchError(OSError):
    """The system could not open a file, a folder or a web page."""


def open_folder(folder: Path) -> None:
    open_documents((folder,))


def open_documents(paths: tuple[Path, ...]) -> None:
    """Open generated documents in the system's associated viewer.

    Raises ViewerLaunchError when the viewer does not start. This waits briefly for the
    launcher to answer, so the app must call it from a thread.
    """

    if paths:
        _open(tuple(str(path) for path in paths))


def open_page(address: str) -> None:
    """Open a web page in the browser of the system. It fails and waits like open_documents."""

    _open((address,))


def _open(targets: tuple[str, ...]) -> None:
    on_windows = sys.platform.startswith("win")
    if sys.platform == "darwin":
        commands = [["open", *targets]]
    else:
        executable = "explorer" if on_windows else "xdg-open"
        commands = [[executable, target] for target in targets]
    launchers = [_start_viewer(command) for command in commands]
    if on_windows:
        # Explorer exits with 1 even after it opens the document.
        return
    deadline = monotonic() + _VIEWER_START_SECONDS
    for launcher in launchers:
        try:
            status = launcher.wait(timeout=max(0.0, deadline - monotonic()))
        except subprocess.TimeoutExpired:
            continue
        if status:
            raise ViewerLaunchError(
                "the system viewer did not start. Check that the file or folder still exists."
            )


def _start_viewer(command: list[str]) -> subprocess.Popen[bytes]:
    try:
        # A viewer that prints to the terminal would draw over the app.
        return subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except FileNotFoundError as exc:
        raise ViewerLaunchError(f"{command[0]} is not available on this computer.") from exc
