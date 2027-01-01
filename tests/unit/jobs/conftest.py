"""Filesystem changes that invalidate both backup and update sizes."""

import sys
from collections.abc import Callable
from pathlib import Path
from random import Random

import pytest

from tests.support.counting import edit_in_place


@pytest.fixture(
    params=[
        pytest.param(
            "edited",
            marks=pytest.mark.skipif(sys.platform == "win32", reason="ctime is when it was made"),
        ),
        "added",
        "removed",
    ]
)
def folder_change(
    request: pytest.FixtureRequest, tmp_path: Path
) -> tuple[Path, Callable[[], object]]:
    folder = tmp_path / "new"
    folder.mkdir()
    size = 12_000
    (folder / "a.bin").write_bytes(Random(1).randbytes(size))
    (folder / "b.bin").write_bytes(Random(2).randbytes(size))
    changes = {
        "edited": lambda: edit_in_place(folder / "a.bin", bytes(size)),
        "added": lambda: (folder / "c.bin").write_bytes(Random(3).randbytes(size)),
        "removed": lambda: (folder / "b.bin").unlink(),
    }
    return folder, changes[request.param]
