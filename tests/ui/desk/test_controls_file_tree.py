"""The list of files: what it shows, what keys and clicks do, and what stays when it changes."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace

import pytest
from textual.widgets import Input, Tree

from ethernity.app.desk.file_rows import FileRow
from ethernity.app.desk.opening.backup_snapshot import ChangeWords
from ethernity.app.desk.widgets.controls import FileTree
from tests.support.cells import OpenStand, stand
from tests.support.samples import LARGE_WINDOW, USUAL_WINDOW

ROWS = (
    FileRow(key="/r/letters", name="letters", folder=True, size=31_400, count=9),
    FileRow(key="/r/legal", name="legal", folder=True, size=24_000, count=2, marked="yes"),
    FileRow(key="/r/photos", name="photos", folder=True, problem="too_many_files"),
    FileRow(key="/r/notes.txt", name="notes.txt", folder=False, size=7_700),
    FileRow(key="/r/keys.kdbx", name="keys.kdbx", folder=False, size=11_300, marked="yes"),
)
LEGAL = (
    FileRow(
        key="/r/legal/deed.pdf",
        name="deed.pdf",
        folder=False,
        size=14_200,
        marked="yes",
        share=1.0,
    ),
    FileRow(
        key="/r/legal/will.pdf", name="will.pdf", folder=False, size=9_800, marked="yes", share=0.5
    ),
)


def filled(**options: object) -> FileTree:
    tree = FileTree(**options)  # type: ignore[arg-type]
    tree.listed = {"": ROWS, "/r/legal": LEGAL}
    return tree


def lines(tree: FileTree) -> list[str]:
    """What stands in the tree now, as far as it fits."""
    shown = [tree.render_line(y).text.rstrip() for y in range(tree.size.height)]
    return [line for line in shown if line]


def place(tree: FileTree, words: str) -> tuple[int, int]:
    """Where these words start."""
    for y in range(tree.size.height):
        line = tree.render_line(y).text
        if words in line:
            return line.index(words), y
    raise AssertionError(f"{words!r} is not in the list:\n" + "\n".join(lines(tree)))


def under_cursor(tree: FileTree) -> str | None:
    node = tree.cursor_node
    return node.data.key if node is not None and node.data is not None else None


def marked(opened: OpenStand) -> list[str]:
    return [message.row.key for message in opened.screen.heard(FileTree.Marked)]


def with_tree(
    check: Callable[[OpenStand, FileTree], Awaitable[None]],
    tree: FileTree | None = None,
    size: tuple[int, int] = USUAL_WINDOW,
) -> None:
    async def run() -> None:
        control = filled() if tree is None else tree
        async with stand(control, Input(), size=size) as opened:
            await check(opened, control)

    asyncio.run(run())


# What it shows


def test_a_row_tells_mark_name_count_size_and_share() -> None:
    async def check(opened: OpenStand, tree: FileTree) -> None:
        letters, legal, deed, will, photos, notes, _keys = lines(tree)
        assert letters.split() == ["·", "▸", "letters/", "9", "files", "31.4", "KB"]
        assert legal.split() == ["✓", "▾", "legal/", "2", "files", "24.0", "KB"]
        assert deed.split() == ["✓", "deed.pdf", "14.2", "KB", "━" * 12]
        assert will.index("✓") > legal.index("✓")
        assert photos.split() == ["·", "▸", "photos/", "too", "many", "files"]
        assert notes.split() == ["·", "notes.txt", "7.7", "KB"]
        # Sizes stand below each other, also those of files in a folder.
        assert letters.index("KB") == deed.index("KB") == notes.index("KB")

    with_tree(check)


def test_a_partly_marked_folder_has_a_half_mark() -> None:
    tree = filled()
    tree.listed = {"": (replace(ROWS[1], marked="part"),)}

    async def check(opened: OpenStand, tree: FileTree) -> None:
        assert lines(tree)[0].split()[0] == "◐"

    with_tree(check, tree)


def test_a_marked_file_that_is_gone_has_a_red_cross_and_no_tick() -> None:
    def colour(tree: FileTree, words: str) -> object:
        return next(
            part.style.color for part in tree.render_line(0) if part.style and part.text == words
        )

    tree = filled()
    gone = replace(ROWS[-1], marked="yes", problem="missing")
    tree.listed = {"": (gone,)}

    async def check(opened: OpenStand, tree: FileTree) -> None:
        assert lines(tree)[0].split()[0] == "×"
        assert colour(tree, "× ") == colour(tree, "gone") == colour(tree, gone.name)
        tree.listed = {**tree.listed, "": (replace(gone, problem=None),)}
        await opened.pilot.pause()
        assert lines(tree)[0].split()[0] == "✓"
        assert colour(tree, "✓ ") != colour(tree, gone.name)
        # Without a mark it is in nobody's way.
        tree.listed = {**tree.listed, "": (replace(gone, marked="no"),)}
        await opened.pilot.pause()
        assert lines(tree)[0].split()[0] == "·"

    with_tree(check, tree)


def test_viewing_shows_no_marks() -> None:
    async def check(opened: OpenStand, tree: FileTree) -> None:
        assert "✓" not in "".join(lines(tree))
        assert lines(tree)[0].split()[0] == "▸"

    with_tree(check, filled(mode="viewing"))


def test_folders_stand_out_by_colour_where_there_are_no_marks() -> None:
    def colour(tree: FileTree, words: str) -> object:
        line = tree.render_line(place(tree, words)[1])
        return next(part.style.color for part in line if part.style and words in part.text)

    async def check(opened: OpenStand, tree: FileTree) -> None:
        # The arrows have the accent colour. The first folder is under the cursor.
        for folder in ("letters/", "legal/"):
            assert colour(tree, folder) == colour(tree, "▾")
        assert colour(tree, "24.0 KB") == colour(tree, "▾")
        assert colour(tree, "will.pdf") != colour(tree, "▾")
        # One that can't be opened stays grey.
        assert colour(tree, "photos/") == colour(tree, "too many files")
        tree.mode = "marking"
        await opened.pilot.pause()
        assert colour(tree, "legal/") == colour(tree, "will.pdf")

    with_tree(check, filled(mode="viewing"))


def test_the_marks_come_and_go_with_what_the_list_is_for() -> None:
    async def check(opened: OpenStand, tree: FileTree) -> None:
        tree.mode = "viewing"
        await opened.pilot.pause()
        assert "✓" not in "".join(lines(tree))
        assert not opened.desk.sees("space mark")
        tree.mode = "marking"
        await opened.pilot.pause()
        assert "✓" in "".join(lines(tree))
        assert opened.desk.sees("space mark")

    with_tree(check)


def test_names_are_shown_letter_by_letter() -> None:
    tree = FileTree()
    tree.listed = {
        "": (
            FileRow(key="1", name="[red]tax[/red] [2026].pdf", folder=False, size=1),
            FileRow(key="2", name="two\nlines\x1b[31m.txt", folder=False, size=1),
            FileRow(key="3", name="[/]", folder=True),
            FileRow(key="4", name="", folder=False),
        )
    }

    async def check(opened: OpenStand, tree: FileTree) -> None:
        assert opened.desk.sees("[red]tax[/red] [2026].pdf", "two�lines�[31m.txt", "[/]/")

    with_tree(check, tree)


@pytest.mark.parametrize(
    "name",
    [
        pytest.param("Screenshot at 5.33.00\u202fPM.png", id="space before PM on a Mac"),
        pytest.param("Facture\u00a0n\u00b0 12.pdf", id="no-break space"),
        pytest.param("\u8cc7\u6599\u3000\u4e00.pdf", id="wide space"),
        pytest.param("family \U0001f468\u200d\U0001f469\u200d\U0001f467.jpg", id="joined emoji"),
        pytest.param("\u0646\u0627\u0645\u0647\u200c\u0647\u0627.txt", id="Persian non-joiner"),
        pytest.param("co\u00adoperative.txt", id="soft hyphen"),
    ],
)
def test_ordinary_names_in_any_language_are_shown_as_they_are(name: str) -> None:
    tree = FileTree()
    tree.listed = {
        "": (
            FileRow(key="1", name=name, folder=False, size=1_400),
            FileRow(key="2", name="plain.txt", folder=False, size=1_400),
            FileRow(key="3", name=name * 20, folder=False, size=1_400),
        )
    }

    async def check(opened: OpenStand, tree: FileTree) -> None:
        strips = [tree.render_line(y) for y in range(3)]
        assert f" {name} " in strips[0].text
        assert "\u2026" in strips[2].text
        # Every row is as wide as the list, and ends with its size.
        assert {strip.cell_length for strip in strips} == {tree.size.width}
        assert all(strip.text.rstrip().endswith("1.4 KB") for strip in strips)

    with_tree(check, tree)


def test_codes_that_would_change_the_screen_are_replaced() -> None:
    """Also half of a character that could not be read: a terminal can't be sent that."""

    codes = (
        "\t",
        "\r",
        "\x1b",
        "\x7f",
        "\x9b",
        "\u2028",
        "\u2029",
        *"\u202a\u202b\u202c\u202d\u202e",
        *"\u2066\u2067\u2068\u2069",
        "\udcff",
    )
    tree = FileTree()
    tree.listed = {
        "": tuple(
            FileRow(key=ascii(code), name=f"photo{code}gpj.exe", folder=False, size=1)
            for code in codes
        )
    }

    async def check(opened: OpenStand, tree: FileTree) -> None:
        assert tree.size.height >= len(codes)
        shown = {ascii(code): tree.render_line(y).text for y, code in enumerate(codes)}
        replaced = "photo\N{REPLACEMENT CHARACTER}gpj.exe"
        assert {code: line for code, line in shown.items() if replaced not in line} == {}

    with_tree(check, tree)


def test_a_long_name_is_cut_and_keeps_its_size_in_line() -> None:
    tree = FileTree()
    tree.listed = {
        "": (
            FileRow(key="1", name="x" * 300, folder=False, size=1_400),
            FileRow(key="2", name="資料" * 60, folder=False, size=1_400),
            FileRow(key="3", name="short", folder=False, size=1_400),
        )
    }

    async def check(opened: OpenStand, tree: FileTree) -> None:
        assert all("…" in line for line in lines(tree)[:2])
        strips = [tree.render_line(y) for y in range(3)]
        assert {strip.cell_length for strip in strips} == {tree.size.width}
        assert all(strip.text.rstrip().endswith("1.4 KB") for strip in strips)

    with_tree(check, tree)


def test_a_long_folder_gives_way_to_the_name_of_its_file_and_what_changed() -> None:
    folders = ("a", "folder/" * 30, "folder/" * 30, "資料/" * 40)
    names = ("short.txt", "short.txt", "x" * 40, "x" * 300)
    tree = FileTree(mode="viewing")
    tree.listed = {
        "": tuple(
            FileRow(key=str(place), name=name, folder=False, size=1_400)
            for place, name in enumerate(names)
        )
    }

    async def check(opened: OpenStand, tree: FileTree) -> None:
        tree.facts = {str(place): folder for place, folder in enumerate(folders)}
        tree.changes = {str(place): (ChangeWords("changed", "changed"),) for place in range(4)}
        await opened.pilot.pause()
        strips = [tree.render_line(y) for y in range(4)]
        assert {strip.cell_length for strip in strips} == {tree.size.width}
        near, far, longer, longest = (strip.text.split() for strip in strips)
        assert near == ["short.txt", "a", "changed", "1.4", "KB"]
        for name, said in (("short.txt", far), ("x" * 40, longer)):
            assert [said[0], *said[2:]] == [name, "changed", "1.4", "KB"]
            assert said[1].startswith("folder/") and said[1].endswith("…")
        # With no room for the folder at all, the name is cut too.
        assert longest[0].endswith("x…") and longest[1:] == ["changed", "1.4", "KB"]

    with_tree(check, tree)


def test_the_number_of_files_does_not_give_way_to_the_name_of_a_folder() -> None:
    tree = FileTree(mode="viewing")
    tree.listed = {"": (FileRow(key="1", name="x" * 300, folder=True, size=1_400, count=12),)}

    async def check(opened: OpenStand, tree: FileTree) -> None:
        tree.changes = {"1": (ChangeWords("new", "2 new"), ChangeWords("changed", "1 changed"))}
        await opened.pilot.pause()
        assert "x… 12 files  2 new, 1 changed " in lines(tree)[0]

    with_tree(check, tree)


def test_a_long_reason_takes_the_place_of_the_size() -> None:
    tree = FileTree()
    tree.listed = {
        "": tuple(
            FileRow(key=words, name="photos", folder=True, size=4_400_000_000, problem=words)
            for words in ("too_large", "too_many_files", "unreadable")
        )
    }

    async def check(opened: OpenStand, tree: FileTree) -> None:
        assert [line.partition("photos/")[2].strip() for line in lines(tree)] == [
            "4.4 GB  too big",
            "too many files",
            "can't be opened",
        ]

    with_tree(check, tree)


# Keys


def test_the_cursor_starts_on_the_first_row() -> None:
    async def check(opened: OpenStand, tree: FileTree) -> None:
        assert under_cursor(tree) == "/r/letters"
        await opened.press("down", "down")
        assert under_cursor(tree) == "/r/legal/deed.pdf"

    with_tree(check)


def test_space_asks_to_mark_the_row_and_changes_nothing_itself() -> None:
    async def check(opened: OpenStand, tree: FileTree) -> None:
        before = lines(tree)
        await opened.press("space")
        assert marked(opened) == ["/r/letters"]
        assert lines(tree) == before
        assert opened.screen.heard(FileTree.Chosen) == []

    with_tree(check)


def test_space_shows_the_row_it_marks_when_that_was_out_of_view() -> None:
    async def check(opened: OpenStand, tree: FileTree) -> None:
        await opened.press("down", "down")
        for notches in (15, 30):
            await opened.wheel(tree, notches)
            assert not opened.desk.sees("row-002")
            await opened.press("space")
            assert opened.desk.sees("row-002")
        assert marked(opened) == ["/l/002", "/l/002"]

    with_tree(check, long_list())


def test_a_mark_does_not_move_a_list_that_shows_the_row() -> None:
    async def check(opened: OpenStand, tree: FileTree) -> None:
        await opened.wheel(tree, 15)
        before = names(tree)
        await opened.click(tree, place(tree, before[0]))
        await opened.press("space")
        await opened.click(tree, place(tree, before[-1]))
        await opened.press("space")
        assert names(tree) == before
        assert len(marked(opened)) == 4

    with_tree(check, long_list())


def test_right_and_left_open_and_close_a_folder_and_say_so() -> None:
    async def check(opened: OpenStand, tree: FileTree) -> None:
        await opened.press("right")
        (opened_folder,) = opened.screen.heard(Tree.NodeExpanded)
        assert opened_folder.node.data == ROWS[0]
        await opened.press("right")
        assert opened.screen.heard(Tree.NodeCollapsed) == []
        await opened.press("left")
        (closed_folder,) = opened.screen.heard(Tree.NodeCollapsed)
        assert closed_folder.node.data == ROWS[0]
        assert marked(opened) == []

    with_tree(check)


def test_left_on_a_file_goes_to_its_folder() -> None:
    async def check(opened: OpenStand, tree: FileTree) -> None:
        await opened.press("down", "down", "down")
        assert under_cursor(tree) == "/r/legal/will.pdf"
        await opened.press("left")
        assert under_cursor(tree) == "/r/legal"
        assert opened.desk.sees("will.pdf")
        await opened.press("left")
        assert not opened.desk.sees("will.pdf")

    with_tree(check)


def test_enter_chooses_only_where_something_is_chosen() -> None:
    async def choosing(opened: OpenStand, tree: FileTree) -> None:
        await opened.wait_to_see("enter choose")
        assert not opened.desk.sees("space mark")
        await opened.press("down", "enter", "space")
        assert [message.row.key for message in opened.screen.heard(FileTree.Chosen)] == ["/r/legal"]
        # Choosing a folder does not open or close it, and opening one does not choose it.
        await opened.press("up", "right")
        assert len(opened.screen.heard(FileTree.Chosen)) == 1
        assert opened.desk.sees("will.pdf")
        assert marked(opened) == []

    async def marking(opened: OpenStand, tree: FileTree) -> None:
        await opened.wait_to_see("space mark", "→ open folder")
        assert not opened.desk.sees("enter choose")
        await opened.press("enter")
        assert opened.screen.heard(FileTree.Chosen) == []

    with_tree(choosing, filled(mode="choosing"))
    with_tree(marking)


def test_the_last_line_names_the_keys_in_the_approved_order() -> None:
    def expect(words: str) -> Callable[[OpenStand, FileTree], Awaitable[None]]:
        def last_line(opened: OpenStand) -> str:
            return " ".join(opened.desk.text.splitlines()[-1].split())

        async def check(opened: OpenStand, tree: FileTree) -> None:
            # The line of keys is drawn after the tree has the focus.
            await opened.desk.until(lambda: last_line(opened) == words, words)

        return check

    with_tree(expect("space mark ↑↓ move → open folder"))
    with_tree(expect("↑↓ move → open folder"), filled(mode="viewing"))
    with_tree(expect("↑↓ move enter choose → open folder"), filled(mode="choosing"))


def test_the_page_keys_go_through_the_list_and_home_and_end_to_its_ends() -> None:
    async def check(opened: OpenStand, tree: FileTree) -> None:
        await opened.press("pagedown")
        page = under_cursor(tree)
        assert page not in ("/l/000", "/l/099")
        await opened.press("end")
        assert under_cursor(tree) == "/l/099"
        await opened.press("pageup", "home")
        assert under_cursor(tree) == "/l/000"

    with_tree(check, long_list())


def test_viewing_neither_marks_nor_chooses() -> None:
    async def check(opened: OpenStand, tree: FileTree) -> None:
        await opened.press("space", "enter")
        await opened.click(tree, place(tree, "notes.txt"))
        assert under_cursor(tree) == "/r/notes.txt"
        assert marked(opened) == []
        assert opened.screen.heard(FileTree.Chosen) == []

    with_tree(check, filled(mode="viewing"))


def test_a_row_with_a_problem_still_reports_what_the_user_asks() -> None:
    """What may be marked is for the task to say: a file that is gone has to lose its mark."""

    tree = FileTree()
    tree.listed = {
        "": (
            FileRow(
                key="/r/gone.pdf", name="gone.pdf", folder=False, marked="yes", problem="missing"
            ),
        )
    }

    async def check(opened: OpenStand, tree: FileTree) -> None:
        await opened.press("space")
        assert marked(opened) == ["/r/gone.pdf"]

    with_tree(check, tree)


# Mouse


def test_a_click_marks_the_row_and_a_click_on_the_arrow_opens_it() -> None:
    async def check(opened: OpenStand, tree: FileTree) -> None:
        await opened.click(tree, place(tree, "notes.txt"))
        assert marked(opened) == ["/r/notes.txt"]
        assert opened.screen.heard(Tree.NodeSelected) == []
        assert under_cursor(tree) == "/r/notes.txt"
        await opened.click(tree, place(tree, "▾"))
        assert marked(opened) == ["/r/notes.txt"]
        assert not opened.desk.sees("will.pdf")

    with_tree(check)


def test_a_click_chooses_in_a_picker() -> None:
    async def check(opened: OpenStand, tree: FileTree) -> None:
        await opened.click(tree, place(tree, "keys.kdbx"))
        assert [message.row.key for message in opened.screen.heard(FileTree.Chosen)] == [
            "/r/keys.kdbx"
        ]
        assert marked(opened) == []

    with_tree(check, filled(mode="choosing"))


def test_a_disabled_list_does_nothing() -> None:
    async def check(opened: OpenStand, tree: FileTree) -> None:
        await opened.click(tree, place(tree, "notes.txt"))
        await opened.press("space")
        assert marked(opened) == []
        assert not tree.has_focus

    with_tree(check, filled(disabled=True))


# When the rows change


def test_a_new_mark_leaves_cursor_focus_and_folders_alone() -> None:
    async def check(opened: OpenStand, tree: FileTree) -> None:
        tree.focus()
        await opened.press("down", "down", "down")
        node = tree.cursor_node
        tree.listed = {
            "": tree.rows,
            "/r/legal": (LEGAL[0], replace(LEGAL[1], marked="no", share=None)),
        }
        await opened.pilot.pause()
        assert next(line for line in lines(tree) if "will.pdf" in line).split()[0] == "·"
        assert tree.cursor_node is node
        assert tree.has_focus

    with_tree(check)


def test_a_file_that_became_a_folder_can_be_opened() -> None:
    async def check(opened: OpenStand, tree: FileTree) -> None:
        await opened.press("end", "right")
        assert opened.screen.heard(Tree.NodeExpanded) == []
        tree.listed = {**tree.listed, "": (*ROWS[:-1], replace(ROWS[-1], folder=True))}
        await opened.pilot.pause()
        await opened.press("right")
        assert len(opened.screen.heard(Tree.NodeExpanded)) == 1

    with_tree(check)


def test_the_cursor_stays_on_its_file_when_rows_come_and_go() -> None:
    async def check(opened: OpenStand, tree: FileTree) -> None:
        tree.focus()
        await opened.press("end", "up")
        assert under_cursor(tree) == "/r/notes.txt"
        new = FileRow(key="/r/aaa", name="aaa", folder=False, size=1)
        tree.listed = {**tree.listed, "": (new, *ROWS)}
        await opened.pilot.pause()
        assert under_cursor(tree) == "/r/notes.txt"
        assert tree.has_focus
        await opened.press("down")
        assert under_cursor(tree) == "/r/keys.kdbx"

    with_tree(check)


def test_the_cursor_goes_to_a_neighbour_when_its_file_is_gone() -> None:
    async def check(opened: OpenStand, tree: FileTree) -> None:
        await opened.press("end")
        tree.listed = {**tree.listed, "": ROWS[:-1]}
        await opened.pilot.pause()
        assert under_cursor(tree) == "/r/notes.txt"
        await opened.press("space")
        assert marked(opened) == ["/r/notes.txt"]

    with_tree(check)


def test_an_emptied_list_marks_nothing_and_can_be_filled_again() -> None:
    async def check(opened: OpenStand, tree: FileTree) -> None:
        tree.listed = {**tree.listed, "": ()}
        await opened.pilot.pause()
        assert lines(tree) == []
        await opened.press("space", "right", "left", "down", "space")
        assert marked(opened) == []
        tree.listed = {**tree.listed, "": ROWS}
        await opened.pilot.pause()
        assert under_cursor(tree) == "/r/letters"

    with_tree(check)


def test_a_closed_folder_stays_closed_and_an_open_one_open() -> None:
    async def check(opened: OpenStand, tree: FileTree) -> None:
        await opened.press("down", "left")
        assert not opened.desk.sees("will.pdf")
        tree.listed = {**tree.listed, "": ROWS[1:]}
        await opened.pilot.pause()
        assert not opened.desk.sees("will.pdf")

        await opened.press("home", "right")
        tree.listed = {**tree.listed, "": ROWS}
        await opened.pilot.pause()
        assert opened.desk.sees("will.pdf")

    with_tree(check)


def test_files_appear_in_a_folder_that_was_opened_before_it_was_listed() -> None:
    async def check(opened: OpenStand, tree: FileTree) -> None:
        await opened.press("right")
        letter = FileRow(key="/r/letters/a.txt", name="a.txt", folder=False, size=1)
        tree.listed = {"": tree.rows, "/r/letters": (letter,), "/r/legal": LEGAL}
        await opened.pilot.pause()
        assert opened.desk.sees("a.txt", "will.pdf")
        assert under_cursor(tree) == "/r/letters"

    with_tree(check)


@pytest.mark.parametrize("by", ["keys", "clicks"])
def test_a_folder_closed_before_it_was_listed_stays_closed(by: str) -> None:
    async def check(opened: OpenStand, tree: FileTree) -> None:
        if by == "keys":
            await opened.press("right", "left")
        else:
            await opened.click(tree, place(tree, "▸"))
            await opened.click(tree, place(tree, "▾"))
        letter = FileRow(key="/r/letters/a.txt", name="a.txt", folder=False, size=1)
        tree.listed = {"": tree.rows, "/r/letters": (letter,), "/r/legal": LEGAL}
        await opened.pilot.pause()
        assert not opened.desk.sees("a.txt")
        await opened.press("right")
        assert opened.desk.sees("a.txt")

    with_tree(check)


def test_a_folder_closed_in_the_very_moment_its_files_come_stays_closed() -> None:
    async def check(opened: OpenStand, tree: FileTree) -> None:
        await opened.press("right")
        node = tree.cursor_node
        assert node is not None
        # Nothing is awaited in between, so the tree has not heard its own message yet.
        node.collapse()
        tree.listed = {"": tree.rows, "/r/letters": listed("/r/letters"), "/r/legal": LEGAL}
        await opened.pilot.pause()
        assert not opened.desk.sees("ers-inside-0")
        # The same for a folder that opened by itself.
        await opened.press("down")
        node = tree.cursor_node
        assert node is not None
        node.collapse()
        tree.listed = {**tree.listed, "": ROWS[1:]}
        await opened.pilot.pause()
        assert opened.desk.sees("legal/")
        assert not opened.desk.sees("will.pdf")

    with_tree(check)


@pytest.mark.parametrize("files_come", ["first", "last"])
def test_a_folder_opened_and_closed_in_the_very_moment_its_files_come_stays_closed(
    files_come: str,
) -> None:
    async def check(opened: OpenStand, tree: FileTree) -> None:
        def fill() -> None:
            tree.listed = {"": tree.rows, "/r/letters": listed("/r/letters"), "/r/legal": LEGAL}

        # Nothing is awaited in between, so the tree has handled none of its own messages yet.
        if files_come == "first":
            fill()
        tree.action_open_folder()
        tree.action_close_folder()
        if files_come == "last":
            fill()
        await opened.pilot.pause()
        assert opened.desk.sees("letters/", "will.pdf")
        assert not opened.desk.sees("ers-inside-0")
        # The user decides from here on.
        await opened.press("right")
        assert opened.desk.sees("ers-inside-0")

    with_tree(check)


def test_a_folder_opened_in_the_very_moment_its_files_come_shows_them() -> None:
    async def check(opened: OpenStand, tree: FileTree) -> None:
        tree.action_open_folder()
        tree.listed = {"": tree.rows, "/r/letters": listed("/r/letters"), "/r/legal": LEGAL}
        await opened.pilot.pause()
        assert opened.desk.sees("ers-inside-0")
        assert len(opened.screen.heard(Tree.NodeExpanded)) == 1

    with_tree(check)


def test_a_folder_the_user_never_touched_opens_when_its_files_come() -> None:
    async def check(opened: OpenStand, tree: FileTree) -> None:
        tree.listed = {**tree.listed, "": ROWS[:-1]}
        await opened.pilot.pause()
        assert not opened.desk.sees("ers-inside-0")
        tree.listed = {"": tree.rows, "/r/letters": listed("/r/letters"), "/r/legal": LEGAL}
        await opened.pilot.pause()
        assert opened.desk.sees("ers-inside-0", "will.pdf")

    with_tree(check)


def test_an_opened_folder_shows_as_open_while_its_files_are_on_the_way() -> None:
    async def check(opened: OpenStand, tree: FileTree) -> None:
        await opened.press("right")
        tree.listed = {**tree.listed, "": ROWS[:-1]}
        await opened.pilot.pause()
        assert lines(tree)[0].split()[:3] == ["·", "▾", "letters/"]

    with_tree(check)


def test_a_folder_that_was_away_comes_back_as_the_user_left_it() -> None:
    async def check(opened: OpenStand, tree: FileTree) -> None:
        async def away_and_back() -> None:
            tree.listed = {**tree.listed, "": (ROWS[0], *ROWS[2:])}
            await opened.pilot.pause()
            assert not opened.desk.sees("legal/")
            tree.listed = {**tree.listed, "": ROWS}
            await opened.pilot.pause()
            assert opened.desk.sees("legal/")

        await opened.press("down", "left")
        await away_and_back()
        assert not opened.desk.sees("will.pdf")
        await opened.press("home", "down", "right")
        await away_and_back()
        assert opened.desk.sees("will.pdf")

    with_tree(check)


def test_an_opened_folder_that_comes_back_without_its_files_can_be_opened_again() -> None:
    """Opening it is what tells the screen to list it."""

    async def check(opened: OpenStand, tree: FileTree) -> None:
        await opened.press("right")
        tree.listed = {**tree.listed, "": ROWS[1:]}
        await opened.pilot.pause()
        tree.listed = {**tree.listed, "": ROWS}
        await opened.pilot.pause()
        assert lines(tree)[0].split()[:3] == ["·", "▸", "letters/"]
        opened.screen.messages.clear()
        await opened.press("home", "right")
        (message,) = opened.screen.heard(Tree.NodeExpanded)
        assert message.node.data == ROWS[0]

    with_tree(check)


# When the rows change while the user looks somewhere else

LONG = tuple(
    FileRow(key=f"/l/{n:03}", name=f"row-{n:03}", folder=n % 10 == 5, size=n) for n in range(100)
)


def long_list() -> FileTree:
    tree = FileTree()
    tree.listed = {"": LONG}
    return tree


def listed(key: str, count: int = 4) -> tuple[FileRow, ...]:
    return tuple(
        FileRow(key=f"{key}/{n}", name=f"{key[-3:]}-inside-{n}", folder=False, size=n)
        for n in range(count)
    )


def names(tree: FileTree) -> list[str]:
    return [line.replace("▸", "").replace("▾", "").split()[1] for line in lines(tree)]


def test_a_folder_opened_after_scrolling_stays_where_it_is_when_its_files_come() -> None:
    async def check(opened: OpenStand, tree: FileTree) -> None:
        await opened.wheel(tree, 15)
        before = names(tree)
        assert "row-000" not in before
        folder = place(tree, "row-045/")
        await opened.click(tree, (place(tree, "▸")[0], folder[1]))
        (message,) = opened.screen.heard(Tree.NodeExpanded)
        assert message.node.data == LONG[45]
        tree.listed = {"": tree.rows, "/l/045": listed("/l/045")}
        await opened.pilot.pause()
        assert place(tree, "row-045/") == folder
        assert place(tree, "045-inside-0")[1] == folder[1] + 1
        assert names(tree)[0] == before[0]
        assert under_cursor(tree) == "/l/000"

    with_tree(check, long_list())


def test_a_row_that_goes_away_does_not_move_what_the_user_looks_at() -> None:
    async def check(opened: OpenStand, tree: FileTree) -> None:
        await opened.wheel(tree, 15)
        before = names(tree)
        # Below what is shown, above it, and with the row under the cursor.
        for rows in (LONG[:-1], LONG[:10] + LONG[11:], LONG[1:]):
            tree.listed = {**tree.listed, "": rows}
            await opened.pilot.pause()
            assert names(tree) == before

    with_tree(check, long_list())


def test_files_that_come_above_do_not_move_what_the_user_looks_at() -> None:
    async def check(opened: OpenStand, tree: FileTree) -> None:
        await opened.press("down", "down", "down", "down", "down", "right")
        await opened.wheel(tree, 15)
        before = names(tree)
        tree.listed = {"": tree.rows, "/l/005": listed("/l/005", 30)}
        await opened.pilot.pause()
        assert names(tree) == before
        # The next key goes on from the row under the cursor and shows it.
        await opened.press("down")
        assert under_cursor(tree) == "/l/005/0"
        assert opened.desk.sees("005-inside-0")

    with_tree(check, long_list())


def test_the_first_row_seen_takes_over_when_the_one_at_the_top_is_gone() -> None:
    async def check(opened: OpenStand, tree: FileTree) -> None:
        await opened.wheel(tree, 15)
        top = int(names(tree)[0].removeprefix("row-").removesuffix("/"))
        line = place(tree, f"row-{top + 2:03}")[1]
        tree.listed = {**tree.listed, "": LONG[: top - 5] + LONG[top + 2 :]}
        await opened.pilot.pause()
        assert place(tree, f"row-{top + 2:03}")[1] == line

    with_tree(check, long_list())


def test_a_lit_row_in_view_stays_there_when_rows_come_between_it_and_the_first_one() -> None:
    async def check(opened: OpenStand, tree: FileTree) -> None:
        await opened.press("end")
        await opened.pilot.wait_for_animation()
        last, line = LONG[-1], tree.cursor_line
        top = tree.scroll_offset.y
        assert top <= line < top + tree.size.height
        tree.listed = {
            **tree.listed,
            "": (*LONG[:-1], *(replace(LONG[0], key=f"/n/{n}") for n in range(5)), last),
        }
        await opened.pilot.pause()
        assert under_cursor(tree) == last.key
        assert tree.cursor_line == line + 5
        top = tree.scroll_offset.y
        assert top <= tree.cursor_line < top + tree.size.height

    with_tree(check, long_list())


def test_a_much_shorter_list_shows_its_rows() -> None:
    async def check(opened: OpenStand, tree: FileTree) -> None:
        await opened.press("end")
        await opened.pilot.wait_for_animation()
        tree.listed = {**tree.listed, "": LONG[:3]}
        await opened.pilot.pause()
        assert names(tree) == ["row-000", "row-001", "row-002"]
        assert under_cursor(tree) == "/l/002"

    with_tree(check, long_list())


def test_the_screen_is_told_only_of_the_row_under_the_cursor_when_rows_change() -> None:
    async def check(opened: OpenStand, tree: FileTree) -> None:
        await opened.press("end")
        opened.screen.messages.clear()
        tree.listed = {**tree.listed, "": (LONG[99], LONG[0], LONG[1])}
        await opened.pilot.pause()
        assert under_cursor(tree) == "/l/099"
        told = [message.node.data for message in opened.screen.heard(Tree.NodeHighlighted)]
        assert set(told) <= {LONG[99]}

    with_tree(check, long_list())


def test_the_list_follows_the_width_of_the_window() -> None:
    async def check(opened: OpenStand, tree: FileTree) -> None:
        narrow = place(tree, "7.7 KB")[0]
        await opened.desk.resize(*LARGE_WINDOW)
        # The window has its size before the list has its new width.
        await opened.desk.until(
            lambda: place(tree, "7.7 KB")[0] == narrow + 40, "the list at the new width"
        )

    with_tree(check)


# Many files

MANY = tuple(
    FileRow(key=f"/m/{n:04}", name=f"file-{n:04}.txt", folder=False, size=n) for n in range(5_000)
)


@pytest.mark.parametrize("in_a_folder", [False, True])
def test_five_thousand_files_can_be_walked_and_marked(in_a_folder: bool) -> None:
    folder = FileRow(key="/m", name="m", folder=True, count=len(MANY))

    def show(tree: FileTree, files: tuple[FileRow, ...]) -> None:
        tree.listed = {"": (folder,), "/m": files} if in_a_folder else {"": files}

    tree = FileTree()
    show(tree, MANY)

    async def check(opened: OpenStand, tree: FileTree) -> None:
        tree.focus()
        await opened.press("end")
        await opened.desk.until(lambda: opened.desk.sees("file-4999.txt"), "the last file")
        await opened.press("up", "space")
        assert marked(opened) == ["/m/4998"]

        show(tree, tuple(replace(row, marked="yes") for row in MANY))
        await opened.desk.until(lambda: "·" not in "".join(lines(tree)[1:]), "the marks")
        assert under_cursor(tree) == "/m/4998"
        assert opened.desk.sees("file-4999.txt")

        show(tree, MANY[2_500:])
        await opened.pilot.pause()
        assert under_cursor(tree) == "/m/4998"

    with_tree(check, tree)


def test_what_is_known_about_a_row_stands_after_its_name_also_where_rows_are_marked() -> None:
    async def check(opened: OpenStand, tree: FileTree) -> None:
        before = lines(tree)
        tree.facts = {"/r/letters": "6 PDFs\x1b[31m"}
        await opened.pilot.pause()
        letters, *others = lines(tree)
        # It takes the place of the number of files, and its codes are not sent on.
        assert "letters/ 6 PDFs\ufffd[31m" in letters
        assert "9 files" not in letters
        assert others == before[1:]

    with_tree(check)
