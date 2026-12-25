from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from time import monotonic

# Launchers normally exit at once. One still running by then is showing the file itself.
_VIEWER_START_SECONDS = 2.0


class ViewerLaunchError(OSError):
    """The system could not open a file or folder."""


def single_output_folder(paths: tuple[Path, ...]) -> Path | None:
    parents = {path.parent for path in paths}
    if len(parents) == 1:
        return next(iter(parents))
    try:
        common = Path(os.path.commonpath(tuple(str(parent) for parent in parents)))
    except ValueError:
        return None
    if str(common) in {"", "."} or common == Path(common.anchor):
        return None
    return common


def common_output_folder(paths: tuple[Path, ...]) -> str:
    folder = single_output_folder(paths)
    if folder is not None:
        return str(folder)
    return "Multiple output folders"


def open_folder(folder: Path) -> None:
    open_documents((folder,))


def open_documents(paths: tuple[Path, ...]) -> None:
    """Open generated documents in the system's associated viewer.

    Raises ViewerLaunchError when the viewer does not start. This waits briefly for the
    launcher to answer, so the app must call it from a thread.
    """

    if not paths:
        return
    on_windows = sys.platform.startswith("win")
    if sys.platform == "darwin":
        commands = [["open", *(str(path) for path in paths)]]
    else:
        executable = "explorer" if on_windows else "xdg-open"
        commands = [[executable, str(path)] for path in paths]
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
