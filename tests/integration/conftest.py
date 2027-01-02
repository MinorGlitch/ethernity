"""Source files for restoring, replacing sheets and rebuilding a printed backup."""

from pathlib import Path

import pytest


@pytest.fixture
def desk_records(tmp_path: Path) -> Path:
    records = tmp_path / "records"
    (records / "legal").mkdir(parents=True)
    (records / "legal" / "will.pdf").write_bytes(bytes(range(256)) * 4)
    (records / "notes.txt").write_bytes(b"The key is under the third pot.\n")
    return records
