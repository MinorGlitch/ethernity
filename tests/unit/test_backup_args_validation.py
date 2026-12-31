# Copyright (C) 2026 Alex Stoyanov
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License along with this program.
# If not, see <https://www.gnu.org/licenses/>.

from pathlib import Path

import pytest
from pydantic import ValidationError

from ethernity.jobs.backup.request import BackupRequest


@pytest.mark.parametrize("size", [0, -1])
def test_nonpositive_qr_chunk_size_is_rejected(size: int) -> None:
    with pytest.raises(ValidationError, match="QR chunk size must be positive"):
        BackupRequest(qr_chunk_size=size)


def test_base_dir_existence_is_not_validated_in_preflight(tmp_path: Path) -> None:
    request = BackupRequest(base_dir=tmp_path / "missing", input_dirs=[tmp_path])
    assert not request.issues()


def test_directly_printed_passphrase_rejects_control_characters() -> None:
    with pytest.raises(ValueError, match="manually enterable printable text"):
        BackupRequest(passphrase="alpha\tbeta", recovery_method="single_phrase")


def test_sharded_passphrase_preserves_exact_control_characters() -> None:
    assert BackupRequest(passphrase="alpha\tbeta").passphrase == "alpha\tbeta"
