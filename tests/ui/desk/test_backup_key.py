"""New backup: what opens it."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from tests.support.desk_backup import HeldBackupCount, on_the_desk, open_new_backup
from tests.support.desk_dialogs import some_records

OWN = "  correct [b]horse[/b] battery  "


@on_the_desk
async def test_sheets_and_needed_change_in_place(tmp_path: Path) -> None:
    async with open_new_backup(some_records(tmp_path)) as backup:
        await backup.wait_to_see("any 2 of 3 shards")
        await backup.press("tab", "right", "right", "down", "right")
        await backup.wait_to_see("any 3 of 5 shards")
        assert backup.state.facts().recovery is not None
        assert (backup.state.shard_threshold, backup.state.shard_count) == (3, 5)
        # The lit row and the focus are where they were.
        await backup.press("left")
        await backup.wait_to_see("any 2 of 5 shards")


@on_the_desk
async def test_more_sheets_than_there_are_can_not_be_needed(tmp_path: Path) -> None:
    async with open_new_backup(some_records(tmp_path)) as backup:
        await backup.press("tab", "down", "right", "right", "right")
        await backup.wait_to_see("all 3 shards")
        assert (backup.state.shard_threshold, backup.state.shard_count) == (3, 3)
        await backup.press("up", "left")
        await backup.wait_to_see("all 2 shards")
        assert (backup.state.shard_threshold, backup.state.shard_count) == (2, 2)


@on_the_desk
async def test_many_sheets_are_not_all_drawn(tmp_path: Path) -> None:
    async with open_new_backup(some_records(tmp_path)) as backup:
        await backup.press("tab", *["right"] * 6)
        await backup.wait_to_see("any 2 of 9 shards", "+5")


@on_the_desk
async def test_without_sheets_it_warns(tmp_path: Path) -> None:
    async with open_new_backup(some_records(tmp_path)) as backup:
        await backup.press("tab", "left", "left", "left")
        await backup.wait_to_see("The pages and the guide open it.", "Keep this phrase safe.")
        assert not backup.sees("■ Shards")


@pytest.mark.parametrize("width", [116, 117, 118, 119, 120, 121])
@on_the_desk
async def test_the_words_never_touch_the_values_beside_them(tmp_path: Path, width: int) -> None:
    async with open_new_backup(some_records(tmp_path), size=(width, 36)) as backup:
        await backup.wait_to_see("any 2 of 3 shards")
        words = backup.desk.app.screen.query_one(".key .opens-words Words")
        values = backup.desk.app.screen.query_one(".key .values")
        assert values.region.x - words.region.right >= 2


@on_the_desk
async def test_the_lit_row_is_explained(tmp_path: Path) -> None:
    async with open_new_backup(some_records(tmp_path)) as backup:
        await backup.press("tab", "down", "down")
        await backup.wait_to_see("Lives in the shards, never shown")


@on_the_desk
async def test_your_own_passphrase_is_kept_exactly_and_shown_nowhere(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    records, counting = some_records(tmp_path), HeldBackupCount()
    async with open_new_backup(records, marked=[records / "notes.txt"], count=counting) as backup:
        await backup.press("tab", "p")
        await backup.wait_to_see("Your own passphrase", "Write it down.")
        for _ in range(2):
            for character in OWN:
                await backup.press("space" if character == " " else character)
            assert "horse" not in backup.desk.text
            await backup.press("enter")
        await backup.wait_to_see("your own", "make one for me")
        assert backup.state.passphrase == OWN

        await backup.desk.until(lambda: len(counting.states) > 1, "the count with it")
        workers = " ".join(repr((w, w.name, w.description)) for w in backup.host.workers)
        assert "Count the pages" in workers
        for text in (workers, backup.desk.text, caplog.text, repr(backup.host.screen)):
            assert "horse" not in text
        assert backup.host.overheard == []
        counting.finish_all()

        await backup.press("p")
        await backup.wait_to_see("24 words", "use my own passphrase")
        assert backup.state.passphrase is None


@on_the_desk
async def test_leaving_the_passphrase_dialog_changes_nothing(tmp_path: Path) -> None:
    async with open_new_backup(some_records(tmp_path)) as backup:
        await backup.press("tab", "p")
        await backup.wait_to_see("Your own passphrase")
        await backup.press("h", "escape")
        await backup.wait_until_gone("Your own passphrase")
        assert backup.state.passphrase is None
