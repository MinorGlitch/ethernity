"""Keys that come while the desk is still at work with the one before."""

from __future__ import annotations

from pathlib import Path

import pytest

from ethernity.app.desk.opening.backup_snapshot import BackupSource
from tests.support.desk import on_the_desk
from tests.support.opened_backup import MadeUp, OpenedBackup, open_backup, open_snapshot

PAGES = BackupSource("folder", (Path("backup-8d44f129"),))


async def _expect(opened: OpenedBackup, version: str, moment: object) -> None:
    """The version is lit and is the one that Restore restores. Then go back to the newest."""

    def right() -> bool:
        return opened.lit_version == opened.chosen_version == version

    def found() -> str:
        """What there is in its place, for the one who reads the failure."""
        return (
            f"lit {opened.lit_version!r}, chosen {opened.chosen_version!r}, "
            f"task {opened.task!r}, focus on {opened.host.screen.focused!r}, "
            f"last keys {opened.late.sent[-3:]}"
        )

    try:
        await opened.desk.until(right, f"{version} to be lit and chosen, at {moment}")
        await opened.desk.settle()
        # Nothing that came later has changed it.
        await opened.desk.until(right, f"{version} to stay lit and chosen, at {moment}")
    except AssertionError as error:
        raise AssertionError(f"{found()}. {error}") from None
    await _walk(opened, "down", "update 04")


async def _walk(opened: OpenedBackup, key: str, version: str) -> None:
    """Go up or down to a version, one step after the other."""
    while opened.lit_version != version:
        before = opened.lit_version
        await opened.press(key)
        await opened.desk.until(
            lambda before=before: opened.lit_version == opened.chosen_version != before,
            f"the version one {key} from {before}",
        )


# The numbers in these tests say how many messages the app handles before the next key comes. Going
# to another task takes some hundreds of them, so the keys come at different moments of that.


@on_the_desk
async def test_a_key_counts_whenever_it_comes_after_a_change_of_the_task(tmp_path: Path) -> None:
    read = MadeUp(open_snapshot(updates=4))
    async with open_backup(tmp_path, read=read, source=PAGES) as opened:
        await opened.wait_to_see("newest you loaded")
        for before_1 in (0, 180, 300):
            for before_up in (0, 150, 400):
                await opened.press_in_between("2", (before_1, "1"), (before_up, "up"))
                await _expect(opened, "update 03", (before_1, before_up))


@pytest.mark.parametrize("key, version", [("down", "update 03"), ("up", "update 01")])
@on_the_desk
async def test_a_key_steps_from_the_chosen_version_while_the_list_is_filled_again(
    tmp_path: Path, key: str, version: str
) -> None:
    # Coming back to Restore fills the list of versions again. A step that is taken meanwhile
    # must not start at an end of the list: Restore would restore a version nobody went to.
    read = MadeUp(open_snapshot(updates=4))
    async with open_backup(tmp_path, read=read, source=PAGES) as opened:
        await opened.wait_to_see("newest you loaded")
        for before_key in (0, 2, 8, 30):
            await _walk(opened, "up", "update 02")
            await opened.press_in_between("2", (0, "1"), (before_key, key))
            await _expect(opened, version, before_key)


@pytest.mark.parametrize(
    "keys, version", [(("up", "up"), "update 02"), (("up", "down", "up"), "update 03")]
)
@on_the_desk
async def test_a_key_counts_whenever_it_comes_after_another(
    tmp_path: Path, keys: tuple[str, ...], version: str
) -> None:
    read = MadeUp(open_snapshot(updates=4))
    first, *others = keys
    async with open_backup(tmp_path, read=read, source=PAGES) as opened:
        await opened.wait_to_see("newest you loaded")
        for between in (0, 4, 6, 14, 20):
            await opened.press_in_between(first, *((between, key) for key in others))
            await _expect(opened, version, between)


@pytest.mark.parametrize("keys, version", [(("up",), "update 03"), (("up", "up"), "update 02")])
@on_the_desk
async def test_a_key_counts_when_the_user_leaves_restore_right_after_it(
    tmp_path: Path, keys: tuple[str, ...], version: str
) -> None:
    read = MadeUp(open_snapshot(updates=4))
    first, *others = keys
    async with open_backup(tmp_path, read=read, source=PAGES) as opened:
        await opened.wait_to_see("newest you loaded")
        for before_2 in (0, 2, 8):
            for before_1 in (0, 200):
                away = (before_2, "2"), (before_1, "1")
                await opened.press_in_between(first, *((6, key) for key in others), *away)
                await opened.desk.until(lambda: opened.task == "restore", "Restore")
                await _expect(opened, version, (before_2, before_1))
