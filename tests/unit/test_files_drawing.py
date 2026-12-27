"""The files that come back, read from the cells they are drawn with."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable, Iterable
from itertools import pairwise

import pytest

from ethernity.app.desk.files_picture import FilesFacts, FilesPicture, FilesState
from ethernity.tasks.shown_text import shown_text
from tests.support.desk_run import HeldClock
from tests.support.press_drawing import (
    LARGE,
    LONG,
    SIZES,
    SMALL,
    USUAL,
    Cells,
    brightness,
    draw,
    hex_of,
    on_screen,
    places_of,
    text_of,
    words_of,
)

HUGE = (245, 83)
ROOMS = [*SIZES, HUGE]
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


def with_files(
    look: Callable[[FilesPicture, HeldClock], Awaitable[None]], *, animations: bool = True
) -> None:
    async def run() -> None:
        clock = HeldClock()
        picture = FilesPicture(clock)
        async with on_screen(picture, animations=animations):
            await look(picture, clock)

    asyncio.run(run())


def still(facts: FilesFacts, size: tuple[int, int] = USUAL) -> Cells:
    """The picture with animations off."""
    return stills([(facts, size)])[0]


def stills(cases: Iterable[tuple[FilesFacts, tuple[int, int]]]) -> list[Cells]:
    """The same for many pictures, without a new app for each."""

    seen: list[Cells] = []

    async def look(picture: FilesPicture, _: HeldClock) -> None:
        for facts, size in cases:
            picture.facts = facts
            seen.append(draw(picture, size))

    with_files(look, animations=False)
    return seen


def saved(files: Files) -> FilesFacts:
    return FilesFacts(files, len(files), "saved")


def paper_light(cells: Cells) -> float:
    """How bright all halves are together."""

    return sum(brightness(cell.upper) + brightness(cell.lower) for row in cells for cell in row)


def ticks(cells: Cells) -> int:
    return words_of(cells).count("✓")


@pytest.mark.parametrize("size", ROOMS)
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
    assert "✓ accounts-at…  ✓ recovery-codes.txt" in words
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
    for size in ((61, 23), (65, 25), (85, 33)):
        words = words_of(still(saved(files), size))
        # Every name has its end or its sign, and at least a free cell before the next tick.
        ticks = [line for line in words.splitlines() if "\U0001f468" in line]
        assert sum(line.count("✓") for line in ticks) == 8
        assert all(re.search(r"\S✓", line) is None for line in ticks)
        assert sum(line.count("us.png") + line.count("…") for line in ticks) == 8


def test_a_name_that_is_cut_keeps_what_tells_it_from_the_next_one() -> None:
    files = tuple((f"scan-of-the-house-2024-{at:03}.jpg", 5000) for at in range(1, 13))
    for size in ROOMS:
        names = re.findall(r"✓ (scan?-?\S+)", words_of(still(saved(files), size)))
        assert len(names) == len(set(names)) == 12
        assert len({len(name) for name in names if "…" in name}) <= 1
        for at, name in enumerate(names, 1):
            assert name.endswith(f"{at:03}") or name == f"scan-of-the-house-2024-{at:03}.jpg"


@pytest.mark.parametrize("size", [*ROOMS, (61, 23), (85, 33), (105, 38)])
def test_names_are_whole_or_begin_as_they_do_and_never_run_together(size: tuple[int, int]) -> None:
    words = words_of(still(saved(OWN), size))
    names = {path.rpartition("/")[2] for path, _ in OWN}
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
            assert name in names
    assert "accounts.kdbx" in words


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


@pytest.mark.parametrize("size", [*ROOMS, (61, 23)])
@pytest.mark.parametrize("count", [1, 2])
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
            lines = [line for line in words_of(still(facts, SMALL)).splitlines() if line.strip()]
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
    for facts in (saved(files), FilesFacts(files, 1, "running"), FilesFacts(files)):
        words = words_of(still(facts, (61, 27)))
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
    for size in SIZES:
        words = words_of(still(saved(files), size))
        assert "cover" not in words or "2015/" in words


def test_a_name_with_wide_letters_or_signs_of_a_terminal_stays_in_its_place() -> None:
    files = (("写真写真写真写真写真写真写真.jpg", 5), ("a\x1b[31mred\n.txt", 5), ("‮txt.exe", 5))
    for cells in stills((saved(files), size) for size in (*SIZES, *TINY)):
        assert "\x1b" not in words_of(cells) and "\n" not in "".join(map(text_of, cells))
    # Such a sign is one that everybody can see, and what follows it stays in its column.
    for size in (USUAL, LARGE):
        cells = still(saved(files), size)
        (line,) = (row for row in cells if sum(cell.letter == "✓" for cell in row) == 3)
        ticks = [x for x, cell in enumerate(line) if cell.letter == "✓"]
        assert ticks[1] - ticks[0] == ticks[2] - ticks[1]
        assert all(line[x + 1].letter == " " != line[x + 2].letter for x in ticks)
        assert shown_text("\x1b") in text_of(line[ticks[1] :])
        assert "\u202e" not in text_of(line)


@pytest.mark.parametrize("files", SETS.values(), ids=SETS)
@pytest.mark.parametrize("size", ROOMS)
def test_everything_fits_and_one_picture_counts_all(size: tuple[int, int], files: Files) -> None:
    cells = still(saved(files), size)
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
    words = words_of(still(saved(many(301, 9)), SMALL))
    assert all(f"box{at:03}/" in words for at in range(9))


def test_too_many_folders_are_counted_and_a_dot_says_how_many_files_it_is() -> None:
    assert "120 files in 40 folders" in words_of(still(saved(many(120, 40)), SMALL))
    assert re.search(r"3000 files, \d+ to a dot", words_of(still(saved(many(3000, 12)), SMALL)))


@pytest.mark.parametrize("size", TINY)
@pytest.mark.parametrize("files", SETS.values(), ids=SETS)
def test_it_draws_in_the_smallest_room(size: tuple[int, int], files: Files) -> None:
    still(saved(files), size)
    still(FilesFacts(files, 1, "running"), size)
    still(FilesFacts(), size)


# How far the run is


@pytest.mark.parametrize("files", SETS.values(), ids=SETS)
def test_the_light_is_never_ahead_of_the_count(files: Files) -> None:
    async def look(picture: FilesPicture, clock: HeldClock) -> None:
        picture.facts = FilesFacts(files)
        dark = paper_light(draw(picture, HUGE))
        for done in range(0, len(files), max(1, len(files) // 5)):
            picture.facts = FilesFacts(files, done, "running")
            clock.now += LONG
            shown = words_of(draw(picture, HUGE))
            assert not picture.is_moving()
            counts = re.findall(r"(\d+) of (\d+)", shown)
            whole = re.findall(r"▪ \S+  (\d+)(?! of)", shown)
            assert sum(int(count) for count, _ in counts) <= done
            assert counts or whole
            if not done:
                assert not counts and paper_light(draw(picture, HUGE)) == dark
            assert "✓" not in shown

    with_files(look)


def test_each_moment_has_at_most_as_much_light_as_the_run_has_files() -> None:
    async def look(picture: FilesPicture, clock: HeldClock) -> None:
        picture.facts = FilesFacts(FEW, 0, "running")
        dark = paper_light(draw(picture, USUAL))
        picture.facts = FilesFacts(FEW, 5, "running")
        clock.now += LONG
        all_lit = paper_light(draw(picture, USUAL))
        clock.now += LONG
        picture.facts = FilesFacts(FEW, 0, "waiting")
        picture.facts = FilesFacts(FEW, 2, "running")
        seen = []
        for _ in range(40):
            clock.now += 0.05
            seen.append(paper_light(draw(picture, USUAL)))
        assert all(before <= after for before, after in pairwise(seen))
        assert dark < seen[-1] < dark + 0.6 * (all_lit - dark)

    with_files(look)


@pytest.mark.parametrize("state", ["waiting", "running", "ready", "given up"])
def test_only_saved_files_have_a_tick(state: FilesState) -> None:
    for files in SETS.values():
        assert ticks(still(FilesFacts(files, len(files), state))) == 0
        assert ticks(still(saved(files))) > 0


def test_the_ticks_come_once_the_light_is_there() -> None:
    async def look(picture: FilesPicture, clock: HeldClock) -> None:
        picture.facts = FilesFacts(FEW, 0, "running")
        picture.facts = saved(FEW)
        assert ticks(draw(picture, USUAL)) == 0
        clock.now += 1.3
        assert ticks(draw(picture, USUAL)) == len(FEW) + 2
        assert not picture.is_moving()

    with_files(look)


def test_a_run_that_is_given_up_goes_dark_and_nothing_makes_it_brighter_again() -> None:
    async def look(picture: FilesPicture, clock: HeldClock) -> None:
        dark = draw_at(picture, FilesFacts(FEW, 0, "running"))
        picture.facts = FilesFacts(FEW, 3, "running")
        clock.now += LONG
        picture.facts = FilesFacts(FEW, 3, "given up")
        seen = [paper_light(draw(picture, USUAL))]
        for done in (3, 4, 5, 5, 5, 5, 5):
            clock.now += 0.06
            # A report of the run can still be on its way.
            picture.facts = FilesFacts(FEW, done, "given up")
            seen.append(paper_light(draw(picture, USUAL)))
        assert all(before >= after for before, after in pairwise(seen))
        assert seen[-1] == paper_light(dark)
        assert not picture.is_moving()
        assert ticks(draw(picture, USUAL)) == 0

    with_files(look)


def test_a_run_that_is_given_up_is_dark_at_once_with_animations_off() -> None:
    async def look(picture: FilesPicture, _: HeldClock) -> None:
        dark = paper_light(draw_at(picture, FilesFacts(FEW, 0, "running")))
        assert paper_light(draw_at(picture, FilesFacts(FEW, 3, "running"))) != dark
        assert paper_light(draw_at(picture, FilesFacts(FEW, 3, "given up"))) == dark
        assert not picture.is_moving()

    with_files(look, animations=False)


def draw_at(picture: FilesPicture, facts: FilesFacts) -> Cells:
    picture.facts = facts
    return draw(picture, USUAL)


def test_nothing_moves_from_its_place() -> None:
    """The papers light up where they are, also with animations off."""

    places = []
    for facts in (FilesFacts(FEW), FilesFacts(FEW, 2, "running"), saved(FEW)):
        cells = still(facts, LARGE)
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
def test_with_animations_off_the_end_is_there_at_once(state: FilesState) -> None:
    ends = []

    async def look(picture: FilesPicture, clock: HeldClock) -> None:
        picture.facts = FilesFacts(FEW, 0, "running")
        picture.facts = FilesFacts(FEW, 3, "running")
        picture.facts = FilesFacts(FEW, 3 if state != "saved" else 5, state)
        clock.now += LONG
        ends.append(draw(picture, USUAL))

    with_files(look)
    assert still(FilesFacts(FEW, 3 if state != "saved" else 5, state)) == ends[0]


def test_the_name_of_a_file_is_grey_before_and_light_after() -> None:
    before, after = still(FilesFacts(FEW)), still(saved(FEW))
    ink = {}
    for name, cells in (("before", before), ("after", after)):
        row = next(row for row in cells if "accounts" in text_of(row))
        ink[name] = brightness(row[text_of(row).index("accounts")].ink)
    assert ink["before"] < ink["after"]


def test_the_tick_is_green() -> None:
    async def look(picture: FilesPicture, _: HeldClock) -> None:
        picture.facts = saved(FEW)
        green = hex_of(picture.wall_look().checked)
        inks = {cell.ink for row in draw(picture, USUAL) for cell in row if cell.letter == "✓"}
        assert inks == {green}

    with_files(look, animations=False)
