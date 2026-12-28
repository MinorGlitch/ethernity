"""A folder that nobody can look into, for what the app says about one."""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

# For a test that closes a folder with its rights. Windows keeps such a folder open, and so does
# a user who may do everything.
needs_folder_rights = pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="needs folder rights"
)


@contextmanager
def locked_folder(parent: Path) -> Iterator[Path]:
    """Make a folder that can't be opened, with a folder inside it. It opens again at the end."""

    folder = parent / "private"
    (folder / "inside").mkdir(parents=True)
    folder.chmod(0)
    try:
        if os.access(folder, os.R_OK):
            pytest.skip("this user can read everything")
        yield folder
    finally:
        folder.chmod(0o700)
