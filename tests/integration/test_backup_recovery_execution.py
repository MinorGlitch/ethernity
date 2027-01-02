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


import os

import pytest

from ethernity.core.bounds import MAX_CIPHERTEXT_BYTES
from ethernity.crypto import decrypt_bytes
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.backup.service import create_backup
from ethernity.jobs.restore.service import RestoreRequest, restore
from ethernity.jobs.shared.recovery.inputs import RecoveryInputs

PHRASE = "test passphrase"


def test_large_compressible_file_restores_from_the_printed_backup(tmp_path):
    original = tmp_path / "large.txt"
    original.write_bytes(b"A" * (MAX_CIPHERTEXT_BYTES + 200_000))
    backup = create_backup(
        BackupRequest(
            input_paths=[original],
            design="archive",
            output_dir=tmp_path / "backup",
            recovery_method="single_phrase",
            passphrase=PHRASE,
        )
    )
    # Archive has no inventory. The printed backup alone must be sufficient.
    assert backup.kit_index_path is None
    assert set(backup.qr_path.parent.iterdir()) == {backup.qr_path, backup.recovery_path}
    restored = tmp_path / "restored"
    restore(
        RestoreRequest(
            inputs=RecoveryInputs(source_paths=[backup.qr_path], passphrase=PHRASE),
            output_path=restored,
        )
    )
    assert (restored / original.name).read_bytes() == original.read_bytes()


def test_oversize_ciphertext_is_neither_published_nor_read(tmp_path):
    original = tmp_path / "large.bin"
    original.write_bytes(os.urandom(MAX_CIPHERTEXT_BYTES + 50_000))
    with pytest.raises(ValueError, match="^ciphertext exceeds MAX_CIPHERTEXT_BYTES "):
        create_backup(
            BackupRequest(input_paths=[original], output_dir=tmp_path / "backup", passphrase=PHRASE)
        )
    assert list(tmp_path.iterdir()) == [original]
    with pytest.raises(ValueError, match="^ciphertext exceeds the hard limit "):
        decrypt_bytes(bytes(MAX_CIPHERTEXT_BYTES + 1), passphrase=PHRASE)
