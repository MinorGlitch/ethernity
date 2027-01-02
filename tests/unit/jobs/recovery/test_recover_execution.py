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

from ethernity.jobs.shared import issue_codes
from ethernity.jobs.shared.events import CommandError
from ethernity.jobs.shared.recovery.service import execute_recover_plan
from tests.support.backups import FILES, recovery_plan, small_backup


def test_a_pinned_root_restores_every_file_and_reports_the_signed_result(tmp_path: Path) -> None:
    folder = tmp_path / "restored"
    plan = recovery_plan(
        output_path=str(folder), expected_head_doc_hash=small_backup().original.fingerprint
    )
    result = execute_recover_plan(plan)
    assert result.signing_key_verified
    assert dict(result.files) == {name: len(data) for name, data in FILES.items()}
    assert set(result.output_paths) == {folder / name for name in FILES}
    assert {
        path.relative_to(folder).as_posix(): path.read_bytes()
        for path in folder.rglob("*")
        if path.is_file()
    } == FILES


def test_a_different_signer_than_the_embedded_key_blocks_restore(tmp_path: Path) -> None:
    folder = tmp_path / "restored"
    plan = recovery_plan(
        small_backup().original.ciphertext, signing_seed=b"x" * 32, output_path=str(folder)
    )
    with pytest.raises(
        ValueError, match="embedded signing seed does not match the verified root AUTH signing key"
    ):
        execute_recover_plan(plan)
    assert not folder.exists()


def test_a_wrong_head_pin_reports_the_actual_root_without_writing(tmp_path: Path) -> None:
    folder = tmp_path / "restored"
    plan = recovery_plan(output_path=str(folder), expected_head_doc_hash="aa" * 32)
    with pytest.raises(CommandError) as caught:
        execute_recover_plan(plan)
    assert caught.value.code == issue_codes.RECOVERY_HEAD_UNTRUSTED
    assert caught.value.details["validated_head_index"] == 0
    assert caught.value.details["validated_head_doc_hash"] == small_backup().original.fingerprint
    assert not folder.exists()
