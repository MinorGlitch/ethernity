"""Restore on the desk: what each update of the backup changed, and the list of only that."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

import pytest
from textual.color import Color

from ethernity.app.desk import palettes
from ethernity.app.desk.look import contrast, theme_of
from ethernity.app.desk.opening.backup_files import PagesToAdd
from ethernity.app.desk.opening.backup_snapshot import OpenBackupSnapshot, OpenTask
from ethernity.app.desk.panels.restore import InsideFiles
from ethernity.app.desk.panels.versions import VersionList
from tests.support.desk import on_the_desk
from tests.support.new_place_tasks import RestoreDesk, open_restore
from tests.support.opened_backup import HeldLook, with_versions
from tests.support.samples import (
    HIGH_WINDOW,
    LARGE_WINDOW,
    MANY_FILES,
    SMALLEST_WINDOW,
    USUAL_WINDOW,
    in_windows,
)

FEW = {"legal/deed.txt": 100, "legal/will.txt": 200, "notes.txt": 300}
FEW_LATER = FEW | {"legal/old/will.txt": 50, "legal/will.txt": 210, "notes.txt": 310}

SECOND = MANY_FILES | {"photos/a.jpg": 70, "photos/b.jpg": 80, "will-2026.pdf": 5_000}
# With a file that is changed but as large as before, as far as the lists can tell.
THIRD = {path: size for path, size in SECOND.items() if not path.startswith("photos/")} | {
    f"tax/receipt-{number}.pdf": 900 + number for number in range(1, 7)
}
# With changes at several depths, and in a folder that opens to more than a window of files.
DEEP = SECOND | {
    "accounts/statement-30.pdf": 1,
    **{f"tax/2026/q1/receipt-{number}.pdf": 900 + number for number in range(1, 7)},
}
# The keys while the changes are offered, and while they are listed.
OFFERED, LISTED = "c changes", "c all files"
# What stands under the files of the last update of ``many``, and how it begins in a window
# where it takes two lines.
LACKS_PHOTOS = "2 files of earlier versions are not in this one: photos/a.jpg, photos/b.jpg."
LACKS_BEGINS = "2 files of earlier versions are not in this one:"
FOLDER = "w change folder"


def many() -> OpenBackupSnapshot:
    """An update with 2 new files and 1 changed, and one with 6 new ones and without ``photos``."""

    return with_versions(MANY_FILES, SECOND, THIRD)


def with_a_gap(older: Mapping[str, int], newer: Mapping[str, int]) -> OpenBackupSnapshot:
    """Update 01 is not loaded, so update 02 is compared with the original."""

    snapshot = with_versions(older, older, newer)
    original, first, second = snapshot.versions
    missing = replace(first, state="not_loaded", words="not loaded", fingerprint=None, files=())
    return replace(snapshot, versions=(original, missing, replace(second, compared_with=0)))


def line_with(desk: RestoreDesk, words: str) -> str:
    """The only line on screen with these words."""

    (found,) = (line for line in desk.desk.text.splitlines() if words in line)
    return found


def said_under(desk: RestoreDesk, version: str) -> list[str]:
    """What the list of versions says under this one, up to the next one."""

    # The slab with the files begins after the second bar.
    lines = [line.split("▎")[1] for line in desk.desk.text.splitlines() if line.count("▎") > 1]
    (found,) = (number for number, line in enumerate(lines) if version in line)
    said = [line.strip(" │") for line in lines[found + 1 :]]
    end = next((number for number, words in enumerate(said) if not words or "◆" in words), None)
    return said[:end]


def rows_between(desk: RestoreDesk, version: str, following: str) -> int:
    """How many rows the list of versions has between these two, empty ones too."""

    lines = [line.split("▎")[1] for line in desk.desk.text.splitlines() if line.count("▎") > 1]
    first, second = (
        next(number for number, line in enumerate(lines) if name in line)
        for name in (version, following)
    )
    return second - first - 1


async def wait_to_light_in_view(desk: RestoreDesk, key: str) -> None:
    """Wait until this file or folder is lit, and its line is one of those in view."""

    files = desk.screen.query_one(InsideFiles)

    def is_seen() -> bool:
        row, line = files.lit_row, files.cursor_line - files.scroll_offset.y
        in_view = 0 <= line < files.scrollable_content_region.height
        return row is not None and row.key == key and in_view

    await desk.desk.until(is_seen, f"{key} to be lit and in view")


def key_row(desk: RestoreDesk) -> str:
    return desk.desk.text.splitlines()[-1]


def colours_beside(desk: RestoreDesk, file: str, word: str) -> tuple[Color, Color]:
    """The colour of the word after this file, and the one behind it."""

    lines, screen = desk.desk.text.splitlines(), desk.host.screen
    assert len(lines) == screen.size.height
    (row,) = (number for number, line in enumerate(lines) if file in line)
    style = screen.get_style_at(lines[row].index(word, lines[row].index(file) + len(file)), row)
    assert style.color is not None and style.bgcolor is not None
    ink, behind = (each.get_truecolor().hex for each in (style.color, style.bgcolor))
    return Color.parse(ink), Color.parse(behind)


async def choose(desk: RestoreDesk, version: str) -> None:
    """Choose a version in the list, which then has the keys."""

    # The action bar can finish updating before the version list is on screen.
    await desk.wait_to_see(version)
    await desk.click(version)
    await desk.desk.until(lambda: desk.chosen_version == version, f"{version} to be chosen")


# Few files


@on_the_desk
async def test_each_update_says_how_many_files_are_new_or_changed(tmp_path: Path) -> None:
    async with open_restore(tmp_path, with_versions(FEW, FEW, FEW_LATER)) as desk:
        await desk.wait_to_see("Restore files  r")
        assert said_under(desk, "update 02") == ["1 new, 2 changed", "newest you loaded"]
        # Neither the original nor an update that changed nothing has anything to say.
        assert said_under(desk, "update 01") == said_under(desk, "original") == []


@on_the_desk
async def test_files_are_said_to_be_new_or_changed_and_folders_count_theirs(
    tmp_path: Path,
) -> None:
    async with open_restore(tmp_path, with_versions(FEW, FEW_LATER)) as desk:
        await desk.wait_to_see("Restore files  r")
        assert "1 new, 1 changed" in line_with(desk, "legal/")
        assert "1 new" in line_with(desk, "old/")
        assert "changed" in line_with(desk, "notes.txt")
        assert "new" not in line_with(desk, "deed.txt")
        assert "changed" not in line_with(desk, "deed.txt")
        await desk.press("up")
        await desk.wait_until_gone("old/")
        # The original has only its files. What update 01 did is still said beside it.
        assert "changed" not in line_with(desk, "notes.txt")
        assert "changed" not in line_with(desk, "legal/")


@on_the_desk
async def test_few_files_need_no_list_of_the_changes(tmp_path: Path) -> None:
    async with open_restore(tmp_path, with_versions(FEW, FEW_LATER)) as desk:
        await desk.wait_to_see("Restore files  r")
        assert not desk.sees(OFFERED)
        await desk.press("c")
        await desk.desk.settle()
        assert desk.sees("4 files", "deed.txt")


@on_the_desk
async def test_an_update_after_a_missing_one_says_what_it_is_compared_with(
    tmp_path: Path,
) -> None:
    async with open_restore(tmp_path, with_a_gap(FEW, FEW_LATER), size=SMALLEST_WINDOW) as desk:
        await desk.wait_to_see("Restore files  r")
        assert said_under(desk, "update 01") == ["not loaded"]
        assert said_under(desk, "update 02") == [
            "1 new, 2 changed",
            "since the original",
            "newest you loaded",
        ]


@on_the_desk
async def test_what_an_update_lacks_is_not_said_to_be_since_an_earlier_one(
    tmp_path: Path,
) -> None:
    snapshot = with_a_gap(FEW | {"photos/a.jpg": 7}, FEW_LATER)
    async with open_restore(tmp_path, snapshot, size=SMALLEST_WINDOW) as desk:
        await desk.wait_to_see("Restore files  r", "photos/a.jpg.")
        # Only the changes are counted since the original; the lacking file is of any earlier one.
        assert said_under(desk, "update 02") == [
            "1 new, 2 changed",
            "since the original",
            "1 not in this one",
            "newest you loaded",
        ]


@on_the_desk
async def test_the_other_tasks_show_the_versions_without_their_changes(tmp_path: Path) -> None:
    async with open_restore(tmp_path, with_versions(FEW, FEW_LATER)) as desk:
        await desk.wait_to_see("1 new, 2 changed", "Restore files  r")
        await desk.go_to("2", "add_files")
        await desk.wait_until_gone("2 changed")
        assert desk.sees("update 01")
    async with open_restore(tmp_path, many(), size=LARGE_WINDOW) as desk:
        await desk.wait_to_see("2 not in this one", LACKS_PHOTOS)
        await desk.go_to("2", "add_files")
        await desk.wait_until_gone("not in this one")
        assert desk.sees("update 02")


# What a version lacks


@on_the_desk
async def test_an_update_says_how_many_files_of_the_one_before_it_has_not(tmp_path: Path) -> None:
    async with open_restore(tmp_path, many(), size=SMALLEST_WINDOW) as desk:
        await desk.wait_to_see("Restore files  r", LACKS_BEGINS)
        assert said_under(desk, "update 02") == ["6 new", "2 not in this one", "newest you loaded"]
        assert said_under(desk, "update 01") == ["2 new, 1 changed"]
        # The words under the files are those of the chosen version.
        await choose(desk, "update 01")
        await desk.wait_until_gone("are not in this one")
        await choose(desk, "update 02")
        await desk.wait_to_see(LACKS_BEGINS, "photos/b.jpg.")


@on_the_desk
async def test_an_update_that_only_lacks_files_says_only_that(tmp_path: Path) -> None:
    fewer = {path: size for path, size in FEW.items() if path != "notes.txt"}
    async with open_restore(tmp_path, with_a_gap(FEW, fewer), size=SMALLEST_WINDOW) as desk:
        await desk.wait_to_see("Restore files  r")
        assert said_under(desk, "update 02") == ["1 not in this one", "newest you loaded"]
        assert desk.sees("1 file of an earlier version is not in this one: notes.txt.")
        assert OFFERED not in key_row(desk)
    # Nor is there an empty line under one that is not the newest.
    later = with_versions(FEW, FEW, fewer, fewer | {"more.txt": 9})
    async with open_restore(tmp_path, later, size=SMALLEST_WINDOW) as desk:
        await desk.wait_to_see("Restore files  r")
        assert said_under(desk, "update 02") == ["1 not in this one"]
        assert rows_between(desk, "update 02", "update 03") == 1


@on_the_desk
async def test_an_update_made_on_one_that_lacks_a_file_says_it_too(tmp_path: Path) -> None:
    first, second = FEW | {"photos/a.jpg": 7}, FEW | {"keys.txt": 8}
    snapshot = with_versions(FEW, first, second, second | {"more.txt": 9})
    async with open_restore(tmp_path, snapshot, size=SMALLEST_WINDOW) as desk:
        # The newest version is the chosen one, and it has all files of the one before it.
        await desk.wait_to_see("Restore files  r", "more.txt")
        assert said_under(desk, "update 03") == ["1 new", "1 not in this one", "newest you loaded"]
        assert said_under(desk, "update 02") == ["1 new", "1 not in this one"]
        assert desk.sees("1 file of an earlier version is not in this one: photos/a.jpg.")


@on_the_desk
async def test_many_lacking_files_are_counted_and_the_words_fit_the_smallest_window(
    tmp_path: Path,
) -> None:
    kept = {path: size for path, size in MANY_FILES.items() if path.startswith("accounts/")}
    lost = len(MANY_FILES) - len(kept)
    assert lost > 100 and len(str(lost)) == len(str(lost - 2))
    async with open_restore(
        tmp_path, with_versions(MANY_FILES, kept), size=SMALLEST_WINDOW
    ) as desk:
        await desk.wait_to_see("Restore files  r", f"{lost} not in this one")
        assert said_under(desk, "update 01") == [f"{lost} not in this one", "newest you loaded"]
        assert desk.sees(f"{lost} files of earlier versions are not in this one:")
        # The names take the next line, and nothing is cut off.
        assert line_with(desk, "more.").split("▎")[-1].strip().endswith(f"{lost - 2} more.")


@on_the_desk
async def test_the_lacking_files_stand_with_what_is_said_about_unsigned_pages(
    tmp_path: Path,
) -> None:
    # Made up, for the most words the place can meet: without signatures only the original is read.
    snapshot = replace(many(), signatures="missing", unsigned=True)
    async with open_restore(tmp_path, snapshot, size=SMALLEST_WINDOW) as desk:
        await desk.wait_to_see("Restore files  r", LACKS_BEGINS, "Nobody can tell")
        lines = desk.desk.text.splitlines()
        (lacks,) = (number for number, line in enumerate(lines) if LACKS_BEGINS in line)
        (pages,) = (number for number, line in enumerate(lines) if "Nobody can tell" in line)
        assert pages < lacks


@on_the_desk
async def test_long_paths_leave_the_list_of_files_its_room(tmp_path: Path) -> None:
    long = {f"{folder * 50}scan.pdf": 5 for folder in ("deep/", "down/")}
    # Made up as well: both sentences at once leave the files the least room.
    snapshot = replace(with_versions(FEW | long, FEW), signatures="missing", unsigned=True)
    async with open_restore(tmp_path, snapshot, size=SMALLEST_WINDOW) as desk:
        await desk.wait_to_see("Restore files  r", LACKS_BEGINS, "Nobody can tell")
        assert desk.sees("deep/deep/.../deep/scan.pdf,", "down/down/.../down/scan.pdf.")
        said = [line for line in desk.desk.text.splitlines() if "deep/" in line or "down/" in line]
        assert len(said) <= 3
        # All files of the version are still in view.
        assert desk.sees("legal/") and desk.sees("notes.txt")


@on_the_desk
async def test_the_line_from_version_to_version_has_no_gap(tmp_path: Path) -> None:
    three = with_a_gap(FEW, FEW_LATER).versions
    newest = with_versions(FEW, FEW, FEW_LATER, FEW_LATER).versions[-1]
    second = replace(three[-1], words="", is_newest=False)
    snapshot = with_versions(FEW, FEW, FEW_LATER, FEW_LATER)
    snapshot = replace(snapshot, versions=(*three[:-1], second, newest))
    async with open_restore(tmp_path, snapshot) as desk:
        await desk.wait_to_see("Restore files  r")
        lines = [line.split("▎")[1] for line in desk.desk.text.splitlines() if "▎" in line]
        first, last = (
            next(number for number, line in enumerate(lines) if name in line)
            for name in ("update 02", "update 03")
        )
        assert last - first == 3
        assert all(line.strip().startswith("│") for line in lines[first + 1 : last])


# Many files


@on_the_desk
async def test_c_lists_only_the_changes_and_then_all_files_again(tmp_path: Path) -> None:
    async with open_restore(tmp_path, with_versions(MANY_FILES, SECOND)) as desk:
        await desk.wait_to_see("Restore files  r", OFFERED)
        assert "2 new" in line_with(desk, "photos/")
        await desk.press("c")
        await desk.wait_to_see("3 of 301 files", LISTED)
        assert not desk.sees("accounts/")
        assert "photos/" in line_with(desk, "a.jpg")
        assert "new" in line_with(desk, "a.jpg")
        assert "changed" in line_with(desk, "will-2026.pdf")
        await desk.press("c")
        await desk.wait_to_see("301 files", "accounts/", OFFERED)
        assert not desk.sees("3 of 301")
        assert not desk.sees("a.jpg")


@on_the_desk
async def test_the_list_of_changes_stays_from_version_to_version(tmp_path: Path) -> None:
    async with open_restore(tmp_path, many()) as desk:
        await desk.wait_to_see("Restore files  r")
        await choose(desk, "update 02")
        # The key works from the versions too.
        await desk.press("c")
        await desk.wait_to_see("6 of 305 files", "receipt-6.pdf", LISTED)
        await desk.press("up")
        await desk.wait_to_see("3 of 301 files", "b.jpg", LISTED)
        await desk.press("up")
        # The original has no changes, so it shows its folders, and has no key for them.
        await desk.wait_to_see("299 files", "accounts/")
        assert not desk.sees(LISTED)
        assert not desk.sees(OFFERED)
        await desk.press("down")
        await desk.wait_to_see("3 of 301 files", "a.jpg", LISTED)


@on_the_desk
async def test_a_key_for_the_changes_does_nothing_in_the_original(tmp_path: Path) -> None:
    async with open_restore(tmp_path, many()) as desk:
        await desk.wait_to_see("Restore files  r")
        await choose(desk, "original")
        await desk.wait_to_see("299 files")
        await desk.press("c")
        await desk.desk.settle()
        assert desk.sees("299 files", "accounts/")
        await desk.press("down")
        await desk.wait_to_see("301 files", OFFERED)
        assert not desk.sees("3 of 301")


@on_the_desk
async def test_changes_that_leave_the_sizes_as_they_were_can_be_listed(tmp_path: Path) -> None:
    """Such an update looks like the original in all but its changes."""

    snapshot = with_versions(MANY_FILES, MANY_FILES)
    original, first = snapshot.versions
    edited = replace(first, changes=(("will-2026.pdf", "changed"),))
    async with open_restore(tmp_path, replace(snapshot, versions=(original, edited))) as desk:
        await desk.wait_to_see("Restore files  r", OFFERED)
        await choose(desk, "original")
        await desk.wait_until_gone(OFFERED)
        await desk.press("down")
        await desk.wait_to_see(OFFERED)
        await desk.press("c")
        await desk.wait_to_see("1 of 299 files", LISTED)


@on_the_desk
async def test_the_words_follow_where_the_files_are_as_large_as_before(tmp_path: Path) -> None:
    snapshot = with_versions(FEW, FEW)
    original, first = snapshot.versions
    edited = replace(first, changes=(("notes.txt", "changed"),))
    async with open_restore(tmp_path, replace(snapshot, versions=(original, edited))) as desk:
        await desk.wait_to_see("Restore files  r")
        assert "changed" in line_with(desk, "notes.txt")
        for key, is_said in (("up", False), ("down", True)):
            await desk.press(key)
            await desk.desk.until(
                lambda is_said=is_said: ("changed" in line_with(desk, "notes.txt")) == is_said,
                "the word beside the file to follow the version",
            )


@on_the_desk
async def test_c_keeps_the_lit_file_in_view(tmp_path: Path) -> None:
    edited = {path: size + 1 for path, size in MANY_FILES.items()}
    async with open_restore(tmp_path, with_versions(MANY_FILES, edited)) as desk:
        await desk.wait_to_see("Restore files  r", OFFERED)
        await desk.press("right")
        await desk.wait_to_see("statement-01.pdf")
        await desk.press(*["down"] * 30)
        await desk.wait_to_light("statement-30.pdf")
        for words in ("299 of 299 files", OFFERED):
            await desk.press("c")
            await desk.wait_to_see(words)
            await wait_to_light_in_view(desk, "accounts/statement-30.pdf")


@on_the_desk
async def test_c_again_lights_the_file_or_the_nearest_folder_that_shows(tmp_path: Path) -> None:
    receipt = "tax/2026/q1/receipt-2.pdf"
    async with open_restore(tmp_path, with_versions(MANY_FILES, DEEP), size=(120, 70)) as desk:
        await desk.wait_to_see("Restore files  r")
        await desk.press("c")
        await desk.wait_to_see("10 of 307 files", LISTED)
        await desk.click("receipt-2.pdf")
        await wait_to_light_in_view(desk, receipt)
        # None of its folders was opened yet.
        await desk.press("c")
        await wait_to_light_in_view(desk, "tax")
        await desk.press("c")
        await desk.wait_to_see(LISTED)
        await desk.click("receipt-2.pdf")
        # Show it in its folder, and then close only that one.
        await desk.press("enter")
        await wait_to_light_in_view(desk, receipt)
        await desk.press("c")
        await desk.wait_to_see(LISTED)
        await desk.press("c")
        await desk.wait_to_see(OFFERED)
        await wait_to_light_in_view(desk, receipt)
        await desk.press("left", "left")
        await desk.wait_until_gone("receipt-2.pdf")
        await desk.press("c")
        await desk.wait_to_see(LISTED)
        await desk.click("receipt-2.pdf")
        await desk.press("c")
        await wait_to_light_in_view(desk, "tax/2026/q1")


@pytest.mark.parametrize("from_task", ["restore", "add_files"])
@pytest.mark.parametrize("lists_changes", [False, True])
@on_the_desk
async def test_another_backup_starts_with_its_closed_folders(
    tmp_path: Path, from_task: OpenTask, lists_changes: bool
) -> None:
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / "page.pdf").write_bytes(b"made up")
    other = with_versions(MANY_FILES, MANY_FILES | {"accounts/late.pdf": 3}, backup_id="ab" * 32)
    async with open_restore(tmp_path, many(), other) as desk:
        await desk.wait_to_see("Restore files  r", OFFERED)
        await desk.press("right")
        await desk.wait_to_see("statement-01.pdf")
        if lists_changes:
            await desk.press("c")
            await desk.wait_to_see(LISTED)
        if from_task != "restore":
            await desk.go_to("2", from_task)
        await desk.open("other")
        await desk.wait_to_see("backup abababab")
        await desk.nothing_at_work()
        if from_task != "restore":
            await desk.go_to("1", "restore")
        await desk.wait_to_see("300 files", "▸ accounts/", OFFERED)
        assert not desk.sees("statement-01.pdf")
        await desk.press("home", "right")
        await desk.wait_to_see("▾ accounts/", "statement-01.pdf")


@on_the_desk
async def test_the_same_backup_is_as_it_was_after_another_task(tmp_path: Path) -> None:
    async with open_restore(tmp_path, many()) as desk:
        await desk.wait_to_see("Restore files  r", OFFERED)
        await desk.press("right")
        await desk.wait_to_see("statement-01.pdf")
        await desk.press("c")
        await desk.wait_to_see("6 of 305 files", LISTED)
        await desk.go_to("2", "add_files")
        await desk.wait_until_gone("6 of 305 files")
        await desk.go_to("1", "restore")
        await desk.wait_to_see("6 of 305 files", LISTED)
        await desk.press("c")
        await desk.wait_to_see(OFFERED)
        await desk.press("home")
        await desk.wait_to_see("▾ accounts/", "statement-01.pdf")


@on_the_desk
async def test_the_search_ends_when_another_version_is_chosen(tmp_path: Path) -> None:
    async with open_restore(tmp_path, many()) as desk:
        await desk.wait_to_see("Restore files  r")
        await desk.press("slash")
        await desk.type("receipt")
        await desk.wait_to_see("6 found")
        await choose(desk, "update 01")
        await desk.wait_to_see("301 files", "accounts/", OFFERED)
        assert not desk.sees("found")


@on_the_desk
async def test_c_is_not_offered_while_the_files_are_not_on_screen(tmp_path: Path) -> None:
    (tmp_path / "more").mkdir()
    (tmp_path / "more" / "page.pdf").write_bytes(b"made up")
    look = HeldLook(lambda paths: PagesToAdd((), "Nothing here can be read"))
    async with open_restore(tmp_path, many(), check=look) as desk:
        try:
            await desk.wait_to_see("Restore files  r", OFFERED)
            await desk.go_to("2", "add_files")
            await desk.wait_to_see("Yes, load it")
            await desk.press("y")
            await desk.pick("Load the newer update", "more")
            await look.begin()
            await desk.go_to("1", "restore")
            await desk.wait_to_see("Still reading it")
            assert not desk.sees(OFFERED)
        finally:
            look.end.set()
        await desk.wait_to_see("Restore files  r", OFFERED)


# Long names


@in_windows(SMALLEST_WINDOW, USUAL_WINDOW)
@pytest.mark.parametrize("key", ["c", "slash"])
@pytest.mark.parametrize(
    ("folder", "name"),
    [
        ("Documents/Clients/2024/Contracts", "lease-2024.pdf"),
        ("Documents/Clients/Miller and Sons/2024/Contracts/Signed copies", "lease-2024.pdf"),
        ("a-rather-long-name-for-a-year/with-another-one-in-it/and-a-third", "lease-2024.pdf"),
        ("Documents/Clients/2024", "lease-of-the-house-by-the-lake-2024.pdf"),
    ],
)
@on_the_desk
async def test_a_long_folder_leaves_the_name_the_word_and_the_size(
    tmp_path: Path, size: tuple[int, int], key: str, folder: str, name: str
) -> None:
    files = MANY_FILES | {f"{folder}/{name}": 3}
    async with open_restore(tmp_path, with_versions(MANY_FILES, files), size=size) as desk:
        await desk.wait_to_see("Restore files  r", OFFERED)
        await desk.press(key)
        if key == "slash":
            await desk.type("lease")
            await desk.wait_to_see("1 found")
        await desk.wait_to_see(name)
        said = line_with(desk, name).partition(name)[2]
        assert " new " in said
        assert "3 B" in said
        # Nothing is cut in the middle of the word or the size, and no name lost its end.
        assert said.split()[-4:-1] == ["new", "3", "B"]


@on_the_desk
async def test_c_is_only_a_letter_in_the_search(tmp_path: Path) -> None:
    async with open_restore(tmp_path, many()) as desk:
        await desk.wait_to_see("Restore files  r")
        await desk.press("slash")
        await desk.wait_to_see("305 found")
        assert not desk.sees(OFFERED)
        await desk.type("receipt")
        await desk.wait_to_see("6 found")
        assert "new" in line_with(desk, "receipt-6.pdf")


# The folders


@on_the_desk
async def test_open_folders_stay_open_in_the_next_version(tmp_path: Path) -> None:
    # A window that is high enough for two open folders.
    async with open_restore(tmp_path, many(), size=(120, 70)) as desk:
        await desk.wait_to_see("Restore files  r")
        await desk.press("right")
        await desk.wait_to_see("statement-01.pdf")
        await choose(desk, "update 01")
        await desk.wait_to_see("301 files", "statement-01.pdf")
        # Another one can still be opened, and it is not lost either.
        await desk.press("tab", "end", "up")
        await desk.desk.until(lambda: desk.lit == "photos", "the last folder")
        await desk.press("right")
        await desk.wait_to_see("a.jpg", "b.jpg")
        await choose(desk, "original")
        await desk.wait_to_see("299 files", "statement-01.pdf")
        assert not desk.sees("photos/")
        await choose(desk, "update 02")
        await desk.wait_to_see("305 files", "statement-01.pdf")
        await choose(desk, "update 01")
        # The versions between did not have it, so it is closed.
        await desk.wait_to_see("301 files", "photos/", "statement-01.pdf")
        assert not desk.sees("a.jpg")


@on_the_desk
async def test_a_folder_opens_after_another_one_was_lost(tmp_path: Path) -> None:
    async with open_restore(tmp_path, many(), size=(160, 70)) as desk:
        await desk.wait_to_see("Restore files  r")
        await choose(desk, "update 01")
        await desk.wait_to_see("photos/")
        await desk.click("photos/")
        await desk.press("right")
        await desk.wait_to_see("a.jpg")
        # The next version has no ``photos``. Only the words under its files name them.
        await choose(desk, "update 02")
        await desk.wait_until_gone("a.jpg  ")
        assert LACKS_PHOTOS in line_with(desk, "photos/")
        await desk.press("tab", "home", "right")
        await desk.wait_to_see("statement-01.pdf")


@on_the_desk
async def test_the_lit_file_stays_in_view_from_version_to_version(tmp_path: Path) -> None:
    third = DEEP | {f"aaa/note-{number}.txt": 3 for number in range(9)}
    snapshot = with_versions(MANY_FILES, DEEP, third)
    async with open_restore(tmp_path, snapshot, size=SMALLEST_WINDOW) as desk:
        await desk.wait_to_see("Restore files  r")
        await desk.press("down", "right")
        await desk.wait_to_see("certificate-01.pdf")
        await desk.press("end")
        await wait_to_light_in_view(desk, "will-2026.pdf")
        desk.screen.query_one(VersionList).focus()
        for key, files in (("up", 307), ("up", 299), ("down", 307), ("down", 316)):
            await desk.press(key)
            await desk.wait_to_see(f"{files} files")
            await wait_to_light_in_view(desk, "will-2026.pdf")


# The keys


@in_windows(SMALLEST_WINDOW, USUAL_WINDOW, HIGH_WINDOW)
@on_the_desk
async def test_all_keys_have_room_beside_the_one_for_the_changes(
    tmp_path: Path, size: tuple[int, int]
) -> None:
    async with open_restore(tmp_path, many(), size=size) as desk:
        await desk.wait_to_see("Restore files  r", OFFERED)
        assert key_row(desk).rstrip().endswith("esc home   ? help")
        await desk.press("c")
        await desk.wait_to_see(LISTED)
        assert key_row(desk).rstrip().endswith("esc home   ? help")
        await choose(desk, "update 01")
        await desk.wait_to_see(LISTED)
        assert key_row(desk).rstrip().endswith("esc home   ? help")


@on_the_desk
async def test_the_folder_can_be_changed_while_its_key_is_not_told(tmp_path: Path) -> None:
    async with open_restore(tmp_path, many()) as desk:
        await desk.wait_to_see("Restore files  r", OFFERED)
        assert FOLDER not in key_row(desk)
        await desk.press("w")
        await desk.wait_to_see("Restore the files in")


@on_the_desk
async def test_the_key_for_the_folder_is_told_where_it_fits(tmp_path: Path) -> None:
    async with open_restore(tmp_path, many(), size=(160, 36)) as desk:
        await desk.wait_to_see("Restore files  r", OFFERED, FOLDER)
        await desk.press("c")
        await desk.wait_to_see(LISTED, FOLDER)
        assert key_row(desk).rstrip().endswith("esc home   ? help")
        # One column fewer than all keys need, and the one for the folder gives way.
        needed = len(key_row(desk).rstrip()) + 1
        await desk.desk.resize(needed - 1, 36)
        await desk.wait_until_gone(FOLDER)
        assert key_row(desk).rstrip().endswith("m more options   esc home   ? help")
        await desk.desk.resize(needed, 36)
        await desk.wait_to_see(FOLDER, LISTED)
        await desk.desk.resize(*SMALLEST_WINDOW)
        await desk.wait_until_gone(FOLDER)
        # The key for the changes is not there in the search, so there is room.
        await desk.press("slash")
        await desk.wait_to_see("305 found")
        await desk.press("enter")
        await desk.wait_to_see("enter show its folder", FOLDER)
        assert key_row(desk).rstrip().endswith("? help")


@on_the_desk
async def test_a_window_that_changed_behind_a_dialog_has_the_right_keys(tmp_path: Path) -> None:
    async with open_restore(tmp_path, many(), size=LARGE_WINDOW) as desk:
        await desk.wait_to_see("Restore files  r", OFFERED, FOLDER)
        await desk.press("m")
        await desk.wait_to_see("More options")
        await desk.desk.resize(*SMALLEST_WINDOW)
        await desk.press("escape")
        await desk.back()
        await desk.wait_to_see(OFFERED)
        await desk.wait_until_gone(FOLDER)
        assert key_row(desk).rstrip().endswith("esc home   ? help")


@on_the_desk
async def test_large_counts_have_room_in_the_smallest_window(tmp_path: Path) -> None:
    edited = {path: size + 1 for path, size in MANY_FILES.items()}
    added = {f"more/page-{number:03}.txt": 10 for number in range(250)}
    async with open_restore(tmp_path, with_versions({}, edited), size=SMALLEST_WINDOW) as desk:
        await desk.wait_to_see("299 new", "Restore files  r")
    everything = with_versions(MANY_FILES, edited | added)
    async with open_restore(tmp_path, everything, size=SMALLEST_WINDOW) as desk:
        await desk.wait_to_see("250 new, 299 changed", "Restore files  r")


# The colours


@pytest.mark.parametrize("name", [palettes.USUAL, "catppuccin-latte"])
@on_the_desk
async def test_the_words_can_be_read_on_the_lit_row(tmp_path: Path, name: str) -> None:
    files = MANY_FILES | {"accounts/late.pdf": 40, "accounts/statement-01.pdf": 41}
    async with open_restore(tmp_path, with_versions(MANY_FILES, files)) as desk:
        await desk.wait_to_see("Restore files  r")
        if name != palettes.USUAL:
            theme = replace(theme_of(palettes.find(name, Path("unused"))), name=name)
            desk.host.register_theme(theme)
            desk.host.theme = name
        await desk.press("c")
        await desk.wait_to_see("2 of 300 files", "late.pdf")
        await desk.desk.settle()
        assert desk.lit == "statement-01.pdf"
        lit = {"changed": colours_beside(desk, "statement-01.pdf", "changed")}
        other = {"new": colours_beside(desk, "late.pdf", "new")}
        await desk.press("down")
        await desk.wait_to_light("late.pdf")
        await desk.desk.settle()
        lit["new"] = colours_beside(desk, "late.pdf", "new")
        other["changed"] = colours_beside(desk, "statement-01.pdf", "changed")
        for word in ("new", "changed"):
            assert lit[word][1] != other[word][1]
            assert contrast(*lit[word]) >= 4.5
            assert contrast(*other[word]) >= 4.5
