"""The files that come back, read from the cells they are drawn with."""

from __future__ import annotations

import asyncio
import re
import sys
from collections.abc import Iterable
from itertools import pairwise

import pytest

from ethernity.app.desk.pictures.files import FilesFacts, FilesPicture, FilesState
from ethernity.app.desk.shown_text import shown_text
from tests.support.cells import (
    EVERY_ROOM,
    LARGE_ROOM,
    LONG,
    SMALL_ROOM,
    USUAL_ROOM,
    Cells,
    brightness,
    draw,
    hex_of,
    on_screen,
    places_of,
    text_of,
    words_of,
)
from tests.support.samples import size_id

pytestmark = pytest.mark.slow

HUGE = (245, 83)
ROOMS = [*EVERY_ROOM, HUGE]
TINY = [(1, 1), (2, 2), (3, 1), (5, 3), (12, 4)]
Files = tuple[tuple[str, int], ...]
FEW: Files = (
    ("accounts.kdbx", 7300),
    ("notes.txt", 905),
    ("legal/deed-14-elm-street.pdf", 9200),
    ("legal/trust.pdf", 3100),
    ("legal/will.pdf", 4900),
)


OWN: Files = (
    ("accounts.kdbx", 7475),
    ("gpg-secret-key.asc", 3277),
    ("recovery-codes.txt", 905),
    ("seed-phrase.txt", 195),
    ("legal/deed-14-elm-street.pdf", 9421),
    ("legal/life-insurance.pdf", 6246),
    ("legal/trust.pdf", 3174),
    ("legal/will-2026.pdf", 5018),
)


def many(count: int, folders: int) -> Files:
    return tuple((f"box{at * folders // count:03}/{at:05}.jpg", 1000) for at in range(count))


SETS = {
    "one": FEW[:1],
    "few": FEW,
    "many": many(301, 9),
    "too many for their folders": many(120, 40),
    "thousands": many(3000, 12),
}


def still(facts: FilesFacts, size: tuple[int, int] = USUAL_ROOM) -> Cells:
    """The picture with animations off."""
    return stills([(facts, size)])[0]


def stills(cases: Iterable[tuple[FilesFacts, tuple[int, int]]]) -> list[Cells]:
    """The same for many pictures, without a new app for each."""

    async def run() -> list[Cells]:
        async with on_screen(FilesPicture, animations=False) as (picture, _, _):
            seen = []
            for facts, size in cases:
                picture.facts = facts
                seen.append(draw(picture, size))
            return seen

    return asyncio.run(run())


def saved(files: Files) -> FilesFacts:
    return FilesFacts(files, len(files), "saved")


def paper_light(cells: Cells) -> float:
    """How bright all halves are together."""

    return sum(brightness(cell.upper) + brightness(cell.lower) for row in cells for cell in row)


def ticks(cells: Cells) -> int:
    return words_of(cells).count("✓")


@pytest.mark.parametrize("size", ROOMS, ids=size_id)
def test_few_files_have_their_names_below_their_folder(size: tuple[int, int]) -> None:
    words = words_of(still(saved(FEW), size))
    assert "✓ Files  2" in words and "✓ legal/  3" in words
    for name in ("accounts.kdbx", "notes.txt", "trust.pdf", "will.pdf"):
        assert f"✓ {name}" in words
    for kind in ("KDBX", "TXT", "PDF"):
        assert kind in words


def test_five_papers_have_room_for_their_names_beside_each_other() -> None:
    """In the usual window, with the room that a note below them takes."""

    legal = tuple((f"legal/{name}.pdf", 9) for name in ("deed", "will", "trust", "policy", "tax"))
    others = tuple((f"{name}.txt", 9) for name in ("notes", "codes", "names"))
    words = words_of(still(saved((*legal, *others)), (65, 25)))
    assert "✓ deed.pdf   ✓ will.pdf   ✓ trust.pdf  ✓ policy.pdf ✓ tax.pdf" in words
    assert "✓ notes.txt  ✓ codes.txt  ✓ names.txt" in words


def test_the_last_name_of_a_row_goes_on_where_nothing_is_beside_it() -> None:
    legal = tuple((f"legal/{name}-of-the-house.pdf", 9) for name in ("deed", "plan", "will", "tax"))
    others = tuple((name, 9) for name in ("accounts-at-the-bank.kdbx", "recovery-codes.txt"))
    words = words_of(still(saved((*legal, *others)), (61, 23)))
    # These papers have moved apart for the first name. The row above has no room for that.
    assert "✓ accounts-at-the-bank.kdbx  ✓ recovery-codes.txt" in words
    # The last name there has the fewest cells, and the others are cut as that one is.
    cut = [f"✓ {name}" for name in ("deed-of-th…", "plan-of-th…", "will-of-th…", "tax-of-the…")]
    assert "   ".join(cut) in words
    # Beside another folder it ends before that one begins.
    names = ("deed-of-the-house.pdf", "accounts-at-the-bank.kdbx")
    files = tuple((f"{folder}/{name}", 9) for folder in ("one", "two") for name in names)
    words = words_of(still(saved(files), (61, 12)))
    assert "✓ one/  2" in words and "✓ two/  2" in words
    assert re.search(r"(✓ [-a-z]+…  +){3}✓ [-a-z]+…", words)


def test_a_name_of_joined_emoji_does_not_run_into_the_next_one() -> None:
    """A family is one emoji of several. Where a terminal can't join them, each has its cells."""

    name = "\N{ZERO WIDTH JOINER}".join("\U0001f468\U0001f469\U0001f467\U0001f466") + " us.png"
    files = tuple((f"{folder}/{name}", 9) for folder in "abcdefgh")
    sizes = ((61, 23), (65, 25), (85, 33))
    pictures = stills((saved(files), size) for size in sizes)
    for size, cells in zip(sizes, pictures, strict=True):
        words = words_of(cells)
        # Every name has its end or its sign, and at least a free cell before the next tick.
        ticks = [line for line in words.splitlines() if "\U0001f468" in line]
        assert sum(line.count("✓") for line in ticks) == 8, size
        assert all(re.search(r"\S✓", line) is None for line in ticks), size
        # At the least it lacks its kind, which is on the paper.
        assert sum(line.count(" us") + line.count("…") for line in ticks) == 8, size


def test_a_name_that_is_cut_keeps_what_tells_it_from_the_next_one() -> None:
    files = tuple((f"scan-of-the-house-2024-{at:03}.jpg", 5000) for at in range(1, 13))
    pictures = stills((saved(files), size) for size in ROOMS)
    for size, cells in zip(ROOMS, pictures, strict=True):
        names = re.findall(r"✓ (scan?-?\S+)", words_of(cells))
        assert len(names) == len(set(names)) == 12, size
        assert len({len(name) for name in names if "…" in name}) <= 1, size
        for at, name in enumerate(names, 1):
            assert name.endswith(f"{at:03}") or name == f"scan-of-the-house-2024-{at:03}.jpg", size


@pytest.mark.parametrize("size", [*ROOMS, (61, 23), (85, 33), (105, 38)], ids=size_id)
def test_names_are_whole_or_begin_as_they_do_and_never_run_together(size: tuple[int, int]) -> None:
    words = words_of(still(saved(OWN), size))
    names = {path.rpartition("/")[2] for path, _ in OWN}
    # A name can lack its kind and nothing else. The paper above it has the kind on it.
    stems = {name.rpartition(".")[0] for name in names}
    shown = re.findall(r"✓ ([a-z]\S*?)(?= |$)(?=( *✓)?)", words, re.MULTILINE)
    shown = [(name, before_next) for name, before_next in shown if not name.endswith("/")]
    assert len(shown) == len(OWN)
    for name, before_next in shown:
        if name.endswith("…"):
            assert any(whole.startswith(name[:-1]) for whole in names)
            assert len(name) > 8 or size[0] < 65
            # A whole name can end next to the tick after it. A cut one would look like a whole.
            assert before_next != " ✓" or size[0] < 65
        else:
            assert name in names | stems
    assert "accounts.kdbx" in words


SERIES = {
    "photos": [f"IMG_20240812_1530{at:02}_original.jpg" for at in range(1, 7)],
    "scans": [f"IMG_{at:04}-original.jpg" for at in range(1, 7)],
    "contracts": [f"Purchase agreement, signed copy {at}.pdf" for at in range(1, 5)],
    "two contracts": [f"Purchase agreement for the house, signed copy {at}.pdf" for at in (1, 2)],
}


@pytest.mark.parametrize("names", SERIES.values(), ids=SERIES)
def test_the_files_of_a_series_are_told_apart(names: list[str]) -> None:
    """The last one of a row has more room, or less. It is cut like the others all the same."""

    sizes = [*ROOMS, (61, 23), (65, 25), (105, 34)]
    facts = saved(tuple((name, 9) for name in names))
    for cells in stills((facts, size) for size in sizes):
        shown = names_in(cells)
        assert len(shown) == len(set(shown)) == len(names)
        # Each has something that only this one has, and not just more or less of the same.
        numbers = [name.rpartition(".")[0].removesuffix("original").strip("-_") for name in names]
        for name, number in zip(shown, numbers, strict=True):
            assert number[-1] in name.replace("original", "").replace("20240812", "")


def names_in(cells: Cells) -> list[str]:
    """The words after each tick, without the line above a folder."""

    lines = words_of(cells).splitlines()
    found = [part.strip() for line in lines for part in line.split("✓")[1:]]
    return [name for name in found if not re.search(r"  \d+$", name)]


def test_no_name_is_cut_while_there_is_free_room_beside_it(subtests: pytest.Subtests) -> None:
    """The papers of a folder take the free cells of their row, as far as the names need them."""

    names = [f"Purchase agreement for the house, signed by {name}.pdf" for name in ("Ann", "Bob")]
    facts = saved(tuple((name, 9) for name in names))
    widths = range(58, 125, 3)
    pictures = stills((facts, (width, 20)) for width in widths)
    for width, cells in zip(widths, pictures, strict=True):
        with subtests.test(width=width):
            row = next(text for text in map(text_of, cells) if text.count("✓") == 2)
            _assert_names_fill_row(row, names)


def _assert_names_fill_row(row: str, names: list[str]) -> None:
    first, second = (part.strip() for part in row.split("✓")[1:])
    left, right = (len(row) - len(text) for text in (row.lstrip(), row.rstrip()))
    assert "  ✓" in row[left + 1 :] or first in names
    if "…" in row:
        # Both have the same room, and no cell is free but the two between them and an odd one.
        assert first[:-3] == second[:-3] and first[-3:] + second[-3:] == "AnnBob"
        assert left + right <= 1
    else:
        # What a name lacks is its kind at most, and only while there is no room for it.
        assert first.startswith(names[0][:-4]) and second.startswith(names[1][:-4])
        assert [first, second] == names or left + right < 8
        # The papers and their names are in the middle together.
        assert abs(left - right) <= 1


@pytest.mark.parametrize("size", EVERY_ROOM, ids=size_id)
def test_papers_and_their_names_are_in_the_middle_together(size: tuple[int, int]) -> None:
    """The last name of a row goes on after its paper. So the paper is not in the middle alone."""

    names = [f"tax-return-{year}-with-all-receipts-and-notes.pdf" for year in range(2015, 2019)]
    texts = [text_of(row) for row in still(saved(tuple((name, 9) for name in names)), size)]
    rows = [text for text in texts if "tax-return" in text]
    assert len(rows) == 2
    for row in rows:
        left, right = (size[0] - len(text) for text in (row.lstrip(), row.rstrip()))
        assert abs(left - right) <= 1
        # A name is only cut where the row takes the whole width.
        assert "…" not in row or left == 0


@pytest.mark.parametrize(
    "size", [(58, 20), (61, 27), (73, 25), (85, 33), (109, 20), (150, 27)], ids=size_id
)
def test_papers_of_folders_below_each_other_stand_in_line(size: tuple[int, int]) -> None:
    rows = [text for text in map(text_of, still(saved(OWN), size)) if text.count("✓") == 4]
    above, below = ([x for x, letter in enumerate(row) if letter == "✓"] for row in rows)
    assert above == below


@pytest.mark.parametrize("size", [(85, 33), (109, 20), (121, 23), (150, 38)], ids=size_id)
def test_two_free_cells_follow_a_name_where_the_row_has_them(size: tuple[int, int]) -> None:
    """With one free cell the next tick looks like a part of the name."""

    words = words_of(still(saved(OWN), size))
    assert "recovery-codes.txt" in words
    assert re.search(r"\S ✓", words) is None


async def test_many_folders_with_long_names_take_little_work() -> None:
    """The app stands still while the picture is laid out, so the work grows with their number."""

    async def work_for(folders: int) -> int:
        files = tuple(
            (f"folder-{at:02}/certificate-of-the-insurance-for-the-house-{at}.pdf", 9)
            for at in range(folders)
        )
        calls = 0

        def count(_frame: object, event: str, _argument: object) -> None:
            nonlocal calls
            calls += event == "call"

        async with on_screen(FilesPicture, animations=False) as (picture, _, _):
            picture.facts = saved(files)
            before = sys.getprofile()
            sys.setprofile(count)
            try:
                draw(picture, HUGE)
            finally:
                sys.setprofile(before)

        return calls

    assert await work_for(80) < 4 * await work_for(20)


def test_every_name_ends_with_a_free_cell_before_the_next_mark() -> None:
    sets = [tuple((f"{'n' * length}{at}.txt", 9) for at in range(4)) for length in range(4, 24)]
    sizes = ((61, 23), (65, 25), (105, 34))
    for cells in stills((saved(files), size) for files in sets for size in sizes):
        assert all(re.search(r"\S✓", text_of(row)) is None for row in cells)


def test_papers_move_apart_when_more_names_are_whole_then() -> None:
    files = tuple((f"{name}.txt", 9) for name in ("a photo of the old house, 1987", "b", "c"))
    words = words_of(still(saved(files), (120, 25)))
    assert "a photo of the old house, 1987.txt" in words
    apart = words_of(still(saved(tuple((name[-5:], 9) for name, _ in files)), (120, 25)))
    # Without a long name they are as close as ever.
    first, second = (
        next(line for line in shown.splitlines() if ".txt" in line and "✓" in line)
        for shown in (words, apart)
    )
    assert first.rindex("✓") - first.index("✓") > second.rindex("✓") - second.index("✓")


@pytest.mark.parametrize(
    "size,count", [((61, 23), 1), (SMALL_ROOM, 2), (USUAL_ROOM, 1), (LARGE_ROOM, 2), (HUGE, 1)]
)
def test_a_few_papers_are_as_large_as_the_room_lets_them(size: tuple[int, int], count: int) -> None:
    cells = still(saved(FEW[:count]), size)
    ground = cells[0][-1].upper
    papers = [place for place in places_of(cells, ground.__ne__) if place.width > 5]
    assert len(papers) == count
    high = (papers[-1].bottom - papers[0].y) / 2 / size[1]
    wide = (papers[-1].right - papers[0].x) / size[0]
    assert high > 0.7 or wide > 0.9


def test_files_in_one_folder_have_one_line_above_them() -> None:
    dots = tuple((f"photos/{at:05}.jpg", 9) for at in range(3000))
    for files, name in (
        (dots, "photos/"),
        (tuple((path[7:], size) for path, size in dots), "Files"),
    ):
        for facts, count in (
            (saved(files), "3000"),
            (FilesFacts(files, 900, "running"), "900 of 3000"),
            (FilesFacts(files), "3000"),
        ):
            lines = [
                line for line in words_of(still(facts, SMALL_ROOM)).splitlines() if line.strip()
            ]
            assert len(lines) == 1
            assert re.search(rf"[✓▪] {name}  {count}, \d+ to a dot$", lines[0].rstrip())


def test_a_path_that_is_cut_keeps_what_tells_it_from_the_others() -> None:
    top = "home/alex/Documents/family records"
    files = tuple(
        (f"{top}/{year}/insurance/{what}/{name}.pdf", 900)
        for year, what in (("2024", "house and garden"), ("2023", "house and garden"))
        for name in ("policy", "claim")
    )
    texts = []
    states = (saved(files), FilesFacts(files, 1, "running"), FilesFacts(files))
    for cells in stills((facts, SMALL_ROOM) for facts in states):
        words = words_of(cells)
        found = re.findall(r"[✓▪] (\S.*?/)  \d", words)
        assert len(found) == 2
        assert "2024/" in found[0] and "2023/" in found[1]
        for name in found:
            assert name.endswith("/house and garden/") and "…" in name
            # Whole folders are left out, never a part of the name of one.
            assert set(name.strip("/").split("/")) <= {"…", *top.split("/"), "2024", "2023"} | {
                "insurance",
                "house and garden",
            }
        texts.append(found)
    # It stays as it is while the count beside it grows.
    assert texts[0] == texts[1] == texts[2]


def test_files_of_one_name_in_two_folders_keep_their_folders_apart() -> None:
    files = tuple((f"photos/{year}/cover.jpg", 9) for year in range(2015, 2025))
    pictures = stills((saved(files), size) for size in EVERY_ROOM)
    for size, cells in zip(EVERY_ROOM, pictures, strict=True):
        words = words_of(cells)
        assert re.findall(r"photos/(\d{4})/", words) == [str(y) for y in range(2015, 2025)], size
        if size == LARGE_ROOM:
            assert words.count("cover.jpg") == len(files)


def test_a_name_with_wide_letters_or_signs_of_a_terminal_stays_in_its_place() -> None:
    files = (("写真写真写真写真写真写真写真.jpg", 5), ("a\x1b[31mred\n.txt", 5), ("‮txt.exe", 5))
    sizes = (*EVERY_ROOM, *TINY)
    pictures = stills((saved(files), size) for size in sizes)
    for size, cells in zip(sizes, pictures, strict=True):
        assert "\x1b" not in words_of(cells) and "\n" not in "".join(map(text_of, cells))
        if size not in (USUAL_ROOM, LARGE_ROOM):
            continue
        # Such a sign is one that everybody can see, and what follows it stays in its column.
        lines = [row for row in cells if any(cell.letter == "✓" for cell in row)][1:]
        marks = [[x for x, cell in enumerate(line) if cell.letter == "✓"] for line in lines]
        assert sum(map(len, marks)) == 3, size
        for line, ticks in zip(lines, marks, strict=True):
            assert all(line[x + 1].letter == " " != line[x + 2].letter for x in ticks), size
            # Each paper is in one of the columns of the first row.
            assert set(ticks) <= set(marks[0]), size
        assert len({after - before for before, after in pairwise(marks[0])}) == 1, size
        assert shown_text("\x1b") in text_of(lines[0][marks[0][1] :]), size
        assert "\u202e" not in words_of(cells), size


@pytest.mark.parametrize("files", SETS.values(), ids=SETS)
def test_everything_fits_and_one_picture_counts_all(
    files: Files, subtests: pytest.Subtests
) -> None:
    pictures = stills((saved(files), size) for size in ROOMS)
    for size, cells in zip(ROOMS, pictures, strict=True):
        with subtests.test(size=size):
            _assert_all_files_counted(cells, files)


def _assert_all_files_counted(cells: Cells, files: Files) -> None:
    words = words_of(cells)
    ground = cells[0][-1].upper
    if summary := re.search(r"(\d+) files", words):
        assert int(summary[1]) == len(files)
    else:
        counts = re.findall(r"✓ (?:Files|\S+/)  (\d+)", words)
        assert sum(map(int, counts)) == len(files)
    # Papers and dots are laid with a free place between them, so each is a piece of its own.
    each = re.search(r"(\d+) to a dot", words)
    if each is None and not re.search(r"\.\w{3}", words):
        assert _pieces(cells, ground) == len(files)


def _pieces(cells: Cells, ground: str) -> int:
    """How many papers there are: a paper begins where neither above nor before it is one."""

    halves: list[list[bool]] = []
    for row in cells:
        halves.append([cell.letter == " " and cell.upper != ground for cell in row])
        halves.append([cell.letter == " " and cell.lower != ground for cell in row])
    count = 0
    for y, row in enumerate(halves):
        for x, used in enumerate(row):
            before = x > 0 and row[x - 1]
            above = y > 0 and halves[y - 1][x]
            # A folded corner is free, so a paper begins with its left upper corner.
            count += used and not before and not above
    return count


def test_the_smallest_window_keeps_the_folders_of_hundreds_of_files() -> None:
    words = words_of(still(saved(many(301, 9)), SMALL_ROOM))
    assert all(f"box{at:03}/" in words for at in range(9))


def test_too_many_folders_are_counted_and_a_dot_says_how_many_files_it_is() -> None:
    assert "120 files in 40 folders" in words_of(still(saved(many(120, 40)), SMALL_ROOM))
    assert re.search(
        r"3000 files, \d+ to a dot", words_of(still(saved(many(3000, 12)), SMALL_ROOM))
    )


@pytest.mark.parametrize("size", TINY, ids=size_id)
def test_it_draws_in_the_smallest_room(size: tuple[int, int]) -> None:
    facts = [FilesFacts()]
    for files in SETS.values():
        facts.extend((saved(files), FilesFacts(files, 1, "running")))
    stills((state, size) for state in facts)


# How far the run is


@pytest.mark.parametrize("files", SETS.values(), ids=SETS)
async def test_the_light_is_never_ahead_of_the_count(files: Files) -> None:
    async with on_screen(FilesPicture) as (picture, clock, _):
        picture.facts = FilesFacts(files)
        dark = paper_light(draw(picture, HUGE))
        for done in sorted({0, len(files) // 2, len(files) - 1}):
            picture.facts = FilesFacts(files, done, "running")
            clock.now += LONG
            cells = draw(picture, HUGE)
            shown = words_of(cells)
            assert not picture.is_moving()
            counts = re.findall(r"(\d+) of (\d+)", shown)
            whole = re.findall(r"▪ \S+  (\d+)(?! of)", shown)
            assert sum(int(count) for count, _ in counts) <= done
            assert counts or whole
            if not done:
                assert not counts and paper_light(cells) == dark
            assert "✓" not in shown


async def test_each_moment_has_at_most_as_much_light_as_the_run_has_files() -> None:
    async with on_screen(FilesPicture) as (picture, clock, _):
        picture.facts = FilesFacts(FEW, 0, "running")
        dark = paper_light(draw(picture, USUAL_ROOM))
        picture.facts = FilesFacts(FEW, 5, "running")
        clock.now += LONG
        all_lit = paper_light(draw(picture, USUAL_ROOM))
        clock.now += LONG
        picture.facts = FilesFacts(FEW, 0, "waiting")
        picture.facts = FilesFacts(FEW, 2, "running")
        seen = []
        start = clock.now
        for elapsed in (0.05, 0.2, 0.25, 0.5, 0.75, 1, 1.25, LONG):
            clock.now = start + elapsed
            seen.append(paper_light(draw(picture, USUAL_ROOM)))
        assert all(before <= after for before, after in pairwise(seen))
        assert dark < seen[-1] < dark + 0.6 * (all_lit - dark)


@pytest.mark.parametrize("files", SETS.values(), ids=SETS)
def test_only_saved_files_have_a_tick(files: Files) -> None:
    states: tuple[FilesState, ...] = ("waiting", "running", "ready", "given up", "saved")
    pictures = stills((FilesFacts(files, len(files), state), USUAL_ROOM) for state in states)
    for state, cells in zip(states, pictures, strict=True):
        assert (ticks(cells) > 0) == (state == "saved"), state


async def test_the_ticks_come_once_the_light_is_there() -> None:
    async with on_screen(FilesPicture) as (picture, clock, _):
        picture.facts = FilesFacts(FEW, 0, "running")
        picture.facts = saved(FEW)
        assert ticks(draw(picture, USUAL_ROOM)) == 0
        clock.now += 1.3
        assert ticks(draw(picture, USUAL_ROOM)) == len(FEW) + 2
        assert not picture.is_moving()


async def test_a_run_that_is_given_up_goes_dark_and_nothing_makes_it_brighter_again() -> None:
    async with on_screen(FilesPicture) as (picture, clock, _):
        dark = draw_at(picture, FilesFacts(FEW, 0, "running"))
        picture.facts = FilesFacts(FEW, 3, "running")
        clock.now += LONG
        picture.facts = FilesFacts(FEW, 3, "given up")
        seen = [paper_light(draw(picture, USUAL_ROOM))]
        for done in (3, 4, 5, 5, 5, 5, 5):
            clock.now += 0.06
            # A report of the run can still be on its way.
            picture.facts = FilesFacts(FEW, done, "given up")
            seen.append(paper_light(draw(picture, USUAL_ROOM)))
        assert all(before >= after for before, after in pairwise(seen))
        assert seen[-1] == paper_light(dark)
        assert not picture.is_moving()
        assert ticks(draw(picture, USUAL_ROOM)) == 0


async def test_a_run_that_is_given_up_is_dark_at_once_with_animations_off() -> None:
    async with on_screen(FilesPicture, animations=False) as (picture, _, _):
        dark = paper_light(draw_at(picture, FilesFacts(FEW, 0, "running")))
        assert paper_light(draw_at(picture, FilesFacts(FEW, 3, "running"))) != dark
        assert paper_light(draw_at(picture, FilesFacts(FEW, 3, "given up"))) == dark
        assert not picture.is_moving()


def draw_at(picture: FilesPicture, facts: FilesFacts) -> Cells:
    picture.facts = facts
    return draw(picture, USUAL_ROOM)


def test_nothing_moves_from_its_place() -> None:
    """The papers light up where they are, also with animations off."""

    places = []
    states = (FilesFacts(FEW), FilesFacts(FEW, 2, "running"), saved(FEW))
    for cells in stills((facts, LARGE_ROOM) for facts in states):
        ground = cells[0][0].upper
        places.append(
            [
                (x, y)
                for y, row in enumerate(cells)
                for x, cell in enumerate(row)
                if cell.upper != ground and cell.letter == " "
            ]
        )
    assert places[0] == places[1] == places[2]


@pytest.mark.parametrize("state", ["running", "saved", "ready", "given up"])
async def test_with_animations_off_the_end_is_there_at_once(state: FilesState) -> None:
    final = FilesFacts(FEW, 3 if state != "saved" else 5, state)
    async with on_screen(FilesPicture) as (picture, clock, _):
        picture.facts = FilesFacts(FEW, 0, "running")
        picture.facts = FilesFacts(FEW, 3, "running")
        picture.facts = final
        clock.now += LONG
        end = draw(picture, USUAL_ROOM)
    async with on_screen(FilesPicture, animations=False) as (picture, _, _):
        picture.facts = final
        assert draw(picture, USUAL_ROOM) == end


def test_the_name_of_a_file_is_grey_before_and_light_after() -> None:
    before, after = stills((facts, USUAL_ROOM) for facts in (FilesFacts(FEW), saved(FEW)))
    ink = {}
    for name, cells in (("before", before), ("after", after)):
        row = next(row for row in cells if "accounts" in text_of(row))
        ink[name] = brightness(row[text_of(row).index("accounts")].ink)
    assert ink["before"] < ink["after"]


async def test_the_tick_is_green() -> None:
    async with on_screen(FilesPicture, animations=False) as (picture, _, _):
        picture.facts = saved(FEW)
        green = hex_of(picture.wall_look().checked)
        inks = {cell.ink for row in draw(picture, USUAL_ROOM) for cell in row if cell.letter == "✓"}
        assert inks == {green}
