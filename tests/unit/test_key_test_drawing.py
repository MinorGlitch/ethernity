"""The test of the key, read from the cells it draws."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import replace
from itertools import product
from unicodedata import normalize

import pytest

from ethernity.app.desk.pictures.press import (
    KeyTestPicture,
    TestFacts as Facts,
)
from tests.support.cells import (
    EVERY_ROOM,
    KEY_BACK,
    LONG,
    MOMENTS,
    ONE_READ,
    OPENED,
    PAPER,
    SMALL_ROOM,
    USUAL_ROOM,
    Cell,
    Cells,
    OpenStand,
    brightness,
    draw,
    hex_of,
    key_test,
    on_screen,
    passphrase_test,
    text_of,
    words_of,
)
from tests.support.runs import HeldClock
from tests.support.samples import size_id

pytestmark = pytest.mark.slow

LINES = frozenset("━┃┓┛┗┏┫┣┳┻╋")


class _Seen:
    """One moment of the picture, by its parts."""

    def __init__(self, picture: KeyTestPicture, size: tuple[int, int]) -> None:
        self.cells: Cells = draw(picture, size)
        look = picture.wall_look()
        self.green, self.red = hex_of(look.checked), hex_of(look.failed)
        self.key, self.quiet = hex_of(look.making), hex_of(look.empty_behind)
        lines = [
            (x, y, cell)
            for y, row in enumerate(self.cells)
            for x, cell in enumerate(row)
            if cell.letter in LINES and cell.letter
        ]
        self.lines = [cell.ink for _, _, cell in lines]
        # The line to the backup ends furthest on the right, at the height of the key.
        self.right, self.middle = max((x, y) for x, y, _ in lines)
        start = self.right
        while self.cells[self.middle][start - 1].letter in LINES - {""}:
            start -= 1
        self.last_line = [cell.ink for cell in self.cells[self.middle][start : self.right + 1]]
        self.first = min(x for x, _, _ in lines)
        self.stubs = [cell.ink for x, _, cell in lines if x == self.first]

    @property
    def line_to_the_key(self) -> set[str]:
        """The colours of the last cells before the key, which all sheets share."""

        row = self.cells[self.middle]
        end = self.first
        while row[end].letter not in LINES - {"┃"} or row[end + 1].letter in LINES:
            end += 1
        return {row[end].ink}

    @property
    def words(self) -> str:
        return words_of(self.cells)

    @property
    def signs(self) -> list[str]:
        """The names with a tick or a cross before them."""

        text = self.words
        names = ("Shard 1", "Shard 2", "Shard 3", "Key", "Backup", "2 files", "Passphrase")
        return [sign + name for name in names for sign in "✓×" if f"{sign} {name}" in text]

    def sheet(self, number: int) -> str:
        """The brightest colour of the page above the name of a sheet, which is its paper."""

        labels = [
            next(y for y, row in enumerate(self.cells) if f"Shard {other}" in text_of(row))
            for other in range(1, number + 1)
        ]
        above = labels[-2] + 1 if number > 1 else 0
        page = [
            half
            for row in self.cells[above : labels[-1]]
            for cell in row[: self.first]
            for half in (cell.upper, cell.lower)
        ]
        return max(page, key=brightness)

    def key_has(self, colour: str) -> bool:
        """Whether a part of the key itself has this colour, not only a line."""

        return any(
            colour in (cell.upper, cell.lower) for row in self.cells for cell in row[self.first :]
        )

    def paper(self) -> list[list[Cell]]:
        """The cells right of all lines, where the backup is."""

        return [row[self.right + 1 :] for row in self.cells]


def _with_test(
    look: Callable[[KeyTestPicture, HeldClock, OpenStand], Awaitable[None]],
    *,
    animations: bool = True,
) -> None:
    async def run() -> None:
        clock = HeldClock()
        picture = KeyTestPicture(clock)
        async with on_screen(picture, animations=animations) as opened:
            await look(picture, clock, opened)

    asyncio.run(run())


def _in_each_size(
    facts: Facts, sizes: Sequence[tuple[int, int]] = EVERY_ROOM, *, animations: bool = True
) -> list[_Seen]:
    """The picture long after the run said this, in rooms of these sizes."""

    seen: list[_Seen] = []

    async def look(picture: KeyTestPicture, clock: HeldClock, _: OpenStand) -> None:
        picture.facts = facts
        clock.now += LONG
        seen.extend(_Seen(picture, size) for size in sizes)

    _with_test(look, animations=animations)
    return seen


def _after(facts: Facts, size: tuple[int, int] = USUAL_ROOM, *, animations: bool = True) -> _Seen:
    return _in_each_size(facts, [size], animations=animations)[0]


def test_nothing_is_drawn_without_a_backup() -> None:
    async def look(picture: KeyTestPicture, clock: HeldClock, _: OpenStand) -> None:
        ground = hex_of(picture.wall_look().page.ground)
        for facts in (Facts(), replace(OPENED, backup=None)):
            picture.facts = facts
            clock.now += LONG
            assert {cell for row in draw(picture, USUAL_ROOM) for cell in row} == {
                Cell(ground, ground)
            }
            assert not picture.is_moving()

    _with_test(look)


# With sheets


@pytest.mark.parametrize("size", EVERY_ROOM, ids=size_id)
def test_each_step_turns_green_only_when_it_has_passed(size: tuple[int, int]) -> None:
    async def look(picture: KeyTestPicture, clock: HeldClock, _: OpenStand) -> None:
        signs, stubs, backup = [], [], []
        for facts in MOMENTS:
            picture.facts = facts
            clock.now += LONG
            seen = _Seen(picture, size)
            signs.append(seen.signs)
            stubs.append([ink == seen.green for ink in seen.stubs])
            backup.append({ink == seen.green for ink in seen.last_line})
            assert seen.red not in seen.lines
            assert ("deed.pdf" in seen.words) == facts.backup_is_open
        read = ["✓Shard 1", "✓Shard 2"]
        assert signs == [[], read[:1], read, [*read, "✓Key"], [*read, "✓Key", "✓2 files"]]
        # The third sheet is not needed, so it has no line at all.
        assert stubs == [[False, False], [True, False], *[[True, True]] * 3]
        assert backup == [*[{False}] * 4, {True}]

    _with_test(look)


@pytest.mark.parametrize("facts", [*MOMENTS, passphrase_test(), passphrase_test(is_open=True)])
@pytest.mark.parametrize("animations", [True, False])
def test_no_moment_is_ahead_of_the_run(facts: Facts, animations: bool) -> None:
    """Also when everything comes at once, the picture only ever follows."""

    async def look(picture: KeyTestPicture, clock: HeldClock, _: OpenStand) -> None:
        picture.facts = facts
        read, ticks, greens = facts.parts.count("read"), [], []
        for _step in range(50):
            seen = _Seen(picture, USUAL_ROOM)
            signs = set(seen.signs)
            ticks.append(len(signs))
            greens.append(seen.lines.count(seen.green))
            sheets = {sign for sign in signs if "Shard" in sign}
            assert sheets <= {f"✓Shard {number}" for number in range(1, read + 1)}
            assert ("✓Key" in signs) <= (facts.key_is_back and len(sheets) == read)
            assert (seen.green in seen.last_line) <= facts.backup_is_open
            assert ("✓2 files" in signs) <= (set(seen.last_line) == {seen.green})
            assert ("deed.pdf" in seen.words) <= ("✓2 files" in signs)
            clock.now += 0.05
        assert ticks == sorted(ticks) and greens == sorted(greens)
        assert ticks[-1] == read + facts.key_is_back + facts.backup_is_open

    _with_test(look, animations=animations)


def test_a_line_grows_from_the_sheet_on_after_it_was_read() -> None:
    async def look(picture: KeyTestPicture, clock: HeldClock, _: OpenStand) -> None:
        picture.facts = key_test(0)
        clock.now += LONG
        before = _Seen(picture, USUAL_ROOM)
        assert before.green not in before.lines
        picture.facts = ONE_READ
        greens = []
        for _step in range(12):
            seen = _Seen(picture, USUAL_ROOM)
            greens.append(seen.lines.count(seen.green))
            clock.now += 0.05
        assert greens[0] == 0
        assert greens == sorted(greens) and len(set(greens)) > 3

    _with_test(look)


def test_read_awaited_and_spare_sheets_look_different() -> None:
    seen = _after(ONE_READ)
    read, awaited, spare = (brightness(seen.sheet(number)) for number in (1, 2, 3))
    assert seen.sheet(1) == PAPER
    assert read > awaited > spare
    inks = [
        next(cell.ink for row in seen.cells for cell in _word(row, f"Shard {number}"))
        for number in (1, 2, 3)
    ]
    assert len(set(inks)) == 3


def _word(row: list[Cell], word: str) -> list[Cell]:
    at = text_of(row).find(word)
    return row[at : at + len(word)] if at >= 0 else []


def test_a_key_that_did_not_come_back_has_no_tick() -> None:
    # The run always says that the key is back before it opens the backup with it. Without that
    # the picture must not say it either.
    assert "✓Key" not in _after(key_test(2, is_open=True)).signs


def test_cards_that_are_too_small_for_a_page_have_the_numbers_of_the_sheets() -> None:
    # Sheets 2, 5 and 8 are here. In this room they are only cards with a number.
    facts = replace(key_test(3, needed=3), numbers=(2, 5, 8))
    [seen] = _in_each_size(facts, [(61, 10)])
    left = [text_of(row[: seen.first]).split() for row in seen.cells]
    assert [words for words in left if words] == [["2"], ["5"], ["8"]]


@pytest.mark.parametrize("sheets", [3, 0])
def test_before_a_test_no_line_has_a_light_and_nothing_moves(sheets: int) -> None:
    async def look(picture: KeyTestPicture, clock: HeldClock, _: OpenStand) -> None:
        picture.facts = replace(key_test(0, sheets=sheets, needed=2), resting=True)
        clock.now += LONG
        seen = _Seen(picture, USUAL_ROOM)
        assert seen.signs == [] and seen.green not in seen.lines
        assert not picture.is_moving()
        clock.now += 0.4
        assert _Seen(picture, USUAL_ROOM).cells == seen.cells
        picture.facts = replace(picture.facts, resting=False)
        assert picture.is_moving()

    _with_test(look)


# A test that failed


@pytest.mark.parametrize("size", EVERY_ROOM, ids=size_id)
@pytest.mark.parametrize(
    ("facts", "signs"),
    [
        (key_test(0, failed=True), []),
        (key_test(1, failed=True), ["✓Shard 1"]),
        (key_test(2, failed=True), ["✓Shard 1", "✓Shard 2", "×Key"]),
        (key_test(2, key=True, failed=True), ["✓Shard 1", "✓Shard 2", "✓Key"]),
        (passphrase_test(failed=True), []),
    ],
    ids=["first shard", "second shard", "key", "backup", "without shards"],
)
def test_a_failed_test_stops_at_a_red_step(
    facts: Facts, signs: list[str], size: tuple[int, int]
) -> None:
    async def look(picture: KeyTestPicture, clock: HeldClock, _: OpenStand) -> None:
        # It fails while it is on the screen, as in a run.
        picture.facts = replace(facts, failed=False)
        clock.now += LONG
        running = _Seen(picture, size)
        assert running.red not in running.lines and not running.key_has(running.red)
        assert picture.is_moving()

        picture.facts = facts
        clock.now += LONG
        seen = _Seen(picture, size)
        assert seen.signs == signs
        assert not picture.is_moving()

        at_backup = facts.key_is_back or not facts.sheets
        at_key = not at_backup and "awaited" not in facts.parts
        assert (set(seen.last_line) == {seen.red}) == at_backup
        assert seen.key_has(seen.red) == at_key
        assert seen.green not in seen.last_line
        read = facts.parts.count("read")
        if facts.sheets:
            rest = [seen.quiet] * (2 - read)
            if not (at_key or at_backup):
                rest[0] = seen.red
            assert seen.stubs == [seen.green] * read + rest
        assert "deed.pdf" not in seen.words and "2 files" not in seen.words

        clock.now += 0.4
        assert _Seen(picture, size).cells == seen.cells

    _with_test(look)


def test_a_failure_at_a_sheet_that_is_not_shown_has_a_red_line_too() -> None:
    # In the smallest window only the first of 16 sheets are shown.
    seen = _after(key_test(10, sheets=16, needed=12, failed=True), SMALL_ROOM)
    assert "+" in seen.words
    assert seen.red in seen.lines
    assert seen.stubs == [seen.green] * 8 + [seen.red]
    assert seen.line_to_the_key == {seen.red}


@pytest.mark.parametrize("size", EVERY_ROOM, ids=size_id)
@pytest.mark.parametrize(("sheets", "read"), [(3, 0), (3, 1), (5, 3), (16, 4), (16, 11)])
def test_only_the_red_line_goes_on_to_the_key_when_a_sheet_failed(
    sheets: int, read: int, size: tuple[int, int]
) -> None:
    [seen] = _in_each_size(key_test(read, sheets=sheets, needed=read + 1, failed=True), [size])
    assert seen.line_to_the_key == {seen.red}
    assert "×" not in seen.words and not seen.key_has(seen.red)


def test_the_sheets_that_are_only_counted_have_a_line_once_the_test_is_at_them() -> None:
    async def look(picture: KeyTestPicture, clock: HeldClock, _: OpenStand) -> None:
        def stubs(read: int) -> list[str]:
            picture.facts = key_test(read, sheets=16, needed=12)
            clock.now += LONG
            seen = _Seen(picture, SMALL_ROOM)
            return ["green" if ink == seen.green else "other" for ink in seen.stubs]

        assert stubs(7) == ["green"] * 7 + ["other"]
        assert stubs(8) == stubs(11) == ["green"] * 8 + ["other"]
        assert stubs(12) == ["green"] * 9

    _with_test(look)


# Without sheets


@pytest.mark.parametrize("animations", [True, False])
def test_without_sheets_the_passphrase_is_the_key(animations: bool) -> None:
    waiting = _after(passphrase_test(), animations=animations)
    assert "Passphrase" in waiting.words and "Key" in waiting.words
    assert waiting.signs == []
    assert waiting.key_has(waiting.key)
    assert waiting.green not in waiting.lines

    opened = _after(passphrase_test(is_open=True), animations=animations)
    assert opened.signs == ["✓2 files"]
    assert set(opened.last_line) == {opened.green}
    # The line from the passphrase was not tested, so it is not green.
    assert opened.lines.count(opened.green) == len(opened.last_line)


# Motion


@pytest.mark.parametrize("facts", [OPENED, passphrase_test(is_open=True)])
def test_nothing_moves_once_the_backup_is_open(facts: Facts) -> None:
    async def look(picture: KeyTestPicture, clock: HeldClock, _: OpenStand) -> None:
        picture.facts = facts
        assert picture.is_moving()
        assert picture.open_since is None
        clock.now += LONG
        assert not picture.is_moving()
        assert picture.open_since is not None

    _with_test(look)


def test_a_light_runs_only_along_the_line_that_the_test_is_at() -> None:
    async def look(picture: KeyTestPicture, clock: HeldClock, _: OpenStand) -> None:
        picture.facts = KEY_BACK
        clock.now += LONG
        lit = set()
        for _step in range(30):
            seen = _Seen(picture, USUAL_ROOM)
            lit.add(tuple(seen.last_line))
            others = len(seen.lines) - len(seen.last_line)
            assert seen.lines.count(seen.green) == others
            clock.now += 0.05
        assert len(lit) > 5

    _with_test(look)


def test_without_animations_the_end_is_there_at_once() -> None:
    async def look(picture: KeyTestPicture, clock: HeldClock, _: OpenStand) -> None:
        for facts in MOMENTS:
            picture.facts = facts
            assert not picture.is_moving()
            at_once = _Seen(picture, USUAL_ROOM)
            clock.now += LONG
            assert _Seen(picture, USUAL_ROOM).cells == at_once.cells
        assert _Seen(picture, USUAL_ROOM).signs == ["✓Shard 1", "✓Shard 2", "✓Key", "✓2 files"]

    _with_test(look, animations=False)


def test_a_new_run_begins_without_any_tick() -> None:
    async def look(picture: KeyTestPicture, clock: HeldClock, _: OpenStand) -> None:
        picture.facts = OPENED
        clock.now += LONG
        picture.facts = key_test(0)
        assert _Seen(picture, USUAL_ROOM).signs == []
        assert picture.open_since is None
        picture.facts = OPENED
        assert _Seen(picture, USUAL_ROOM).signs == []
        assert picture.open_since is None

    _with_test(look)


def test_a_late_step_still_brings_the_picture_to_its_end() -> None:
    async def look(picture: KeyTestPicture, clock: HeldClock, opened: OpenStand) -> None:
        def text() -> str:
            return "\n".join(picture.render_line(y).text for y in range(picture.size.height))

        picture.facts = KEY_BACK
        clock.now += LONG
        picture.facts = OPENED
        await opened.pilot.pause()
        assert "2 files" not in text()
        # The machine was busy, and the next step comes a little late.
        clock.now += 1
        picture.step_on()
        await opened.pilot.pause()
        assert "2 files" in text()

    _with_test(look)


# The files in the backup


def _opened(names: Sequence[str]) -> list[_Seen]:
    """The opened backup with these files in it, in each size."""

    files = [(name, 1000) for name in names]
    return _in_each_size(key_test(2, key=True, is_open=True, files=files))


def test_all_files_are_named_when_they_fit() -> None:
    for seen in _opened(["a.txt", "b.txt", "c.txt"]):
        assert all(name in seen.words for name in ("a.txt", "b.txt", "c.txt"))
        assert "3 files" in seen.words and "more" not in seen.words


def test_files_that_do_not_fit_are_counted() -> None:
    names = [f"n{number}." for number in range(200)]
    for seen in _opened(names):
        shown = [name for name in names if name in seen.words]
        assert 0 < len(shown) < 200
        assert shown == names[: len(shown)]
        assert f"+{200 - len(shown)} more" in seen.words


def test_an_opened_backup_without_a_list_of_files_still_says_that_it_is_open() -> None:
    for seen in _opened([]):
        assert "✓Backup" in seen.signs
        assert "file" not in seen.words


def _assert_letters_stay_on_the_paper(seen: _Seen) -> None:
    rows = [row for row in seen.paper() if any(cell.upper == PAPER for cell in row)]
    assert rows
    for row in rows:
        paper = [x for x, cell in enumerate(row) if cell.upper == PAPER]
        letters = [x for x, cell in enumerate(row) if cell.letter != " "]
        assert all(paper[0] < x < paper[-1] for x in letters), text_of(row)


@pytest.mark.parametrize(
    ("name", "shown"),
    [
        ("[red]x[/]", "[red]x[/]"),
        ("[/x", "[/x"),
        ("a\x1b[2Jb", "a\ufffd[2Jb"),
        ("a\nb\tc", "a\ufffdb\ufffdc"),
        ("\u202egpj", "\ufffdgpj"),
        ("日本.txt", "日本.txt"),
        ("한" * 90, "한한한"),
        ("x" * 300, "xxxx"),
        ("👩\u200d👩\u200d👧" * 6, "👩"),
        ("🇩🇪" * 40, "🇩🇪"),
    ],
    ids=[
        "markup",
        "bracket",
        "escape",
        "line break",
        "turned",
        "wide",
        "long wide",
        "long",
        "joined",
        "flags",
    ],
)
def test_a_name_is_plain_text_on_the_paper(name: str, shown: str) -> None:
    for seen in _opened([name]):
        assert shown in seen.words
        _assert_letters_stay_on_the_paper(seen)


@pytest.mark.parametrize("name", ["한" * 90, "x" * 300])
def test_a_name_that_is_cut_says_so(name: str) -> None:
    assert all("…" in seen.words for seen in _opened([name]))


@pytest.mark.parametrize("name", ["café.txt", "한국.txt"])
def test_a_name_in_parts_as_a_mac_can_write_it_keeps_its_accents(name: str) -> None:
    for seen in _opened([normalize("NFD", name)]):
        assert name in normalize("NFC", seen.words)


# Many sheets


@pytest.mark.parametrize("sheets", [4, 9, 16, 40, 255])
def test_sheets_that_do_not_fit_are_counted(sheets: int) -> None:
    for seen in _in_each_size(key_test(1, sheets=sheets, needed=sheets)):
        left = "\n".join(text_of(row[: seen.first]) for row in seen.cells)
        # The name on a page is in capital letters. The one below it, or on a small one, counts.
        numbers = [int(number) for number in re.findall(r"^[ ✓]*(?:Shard )?(\d+) *$", left, re.M)]
        more = [int(number) for number in re.findall(r"\+(\d+)", left)]
        assert numbers == list(range(1, len(numbers) + 1))
        assert len(numbers) + sum(more) == sheets
        # Each one that is shown has its line, and only the first was read.
        assert len(seen.stubs) == len(numbers)
        greens = [ink == seen.green for ink in seen.stubs]
        assert greens == [True] + [False] * (len(numbers) - 1)


def test_sixteen_sheets_in_the_smallest_window_show_eight() -> None:
    assert "+8" in _after(key_test(1, sheets=16, needed=3), SMALL_ROOM).words


@pytest.mark.parametrize("sheets", [0, 1, 3, 16])
def test_the_picture_fills_exactly_its_room(sheets: int) -> None:
    async def look(picture: KeyTestPicture, clock: HeldClock, _: OpenStand) -> None:
        needed = min(sheets, 2)
        picture.facts = key_test(needed, sheets=sheets, needed=needed, key=sheets > 0, is_open=True)
        clock.now += LONG
        for size in product((1, 8, 30, 48, 64, 110, 248), (1, 4, 12, 29, 49, 85)):
            draw(picture, size)

    _with_test(look)
