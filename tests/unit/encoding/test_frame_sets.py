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

from __future__ import annotations

from dataclasses import replace

import pytest

from ethernity.encoding.frame_sets import (
    deduplicate_auth_frames,
    deduplicate_frame_slots,
    deduplicate_identical_frames,
    split_main_and_auth_frames,
)
from ethernity.encoding.framing import FrameType
from tests.support.backups import frame


def test_duplicates_preserve_order_and_distinct_document_ids() -> None:
    first = frame()
    second = replace(first, doc_id=b"\x22" * 8)
    assert deduplicate_frame_slots([first, second, first]) == [first, second]


def test_only_slot_deduplication_rejects_conflicting_contents_or_totals() -> None:
    first = frame(b"A")
    data = replace(first, data=b"B")
    total = replace(first, total=2)
    assert deduplicate_identical_frames([first, first, data, data, total]) == [first, data, total]
    for conflict in (data, total):
        with pytest.raises(ValueError, match="conflicting duplicate"):
            deduplicate_frame_slots([first, conflict])


def test_main_and_auth_keep_their_order_and_reject_other_kinds() -> None:
    first = frame(b"first", total=2)
    second = replace(first, index=1, data=b"second")
    auth = frame(b"auth", frame_type=FrameType.AUTH, doc_id=first.doc_id)

    assert split_main_and_auth_frames([first, auth, second]) == ([first, second], [auth])
    assert deduplicate_auth_frames([]) == []
    assert deduplicate_auth_frames([auth, auth]) == [auth]
    with pytest.raises(ValueError, match="AUTH type"):
        deduplicate_auth_frames([first])
    with pytest.raises(ValueError, match="no main document payloads"):
        split_main_and_auth_frames([auth])
    with pytest.raises(ValueError, match="unexpected frame type"):
        split_main_and_auth_frames([first, frame(frame_type=FrameType.KEY_DOCUMENT)])
