"""The files that come back: a small paper for each, grey until it is ready.

The light follows the count of the run and is never ahead of it. A few files are ready so fast that
nobody would see it, so the picture may take up to a second to catch up. A tick says that a file is
saved, and comes only once the run has ended well.
"""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter
from collections.abc import Callable, Collection, Iterator, Sequence
from dataclasses import dataclass
from functools import lru_cache
from itertools import groupby, zip_longest
from math import ceil
from pathlib import PurePosixPath
from time import monotonic
from typing import Literal, NamedTuple

from textual.color import Color
from textual.geometry import Region, Size
from textual.reactive import reactive

from ethernity.app.desk.file_rows import format_size
from ethernity.app.desk.pictures.canvas import Canvas, colours_of, letters_of
from ethernity.app.desk.pictures.drawing import Drawing, SmallPicture, clipped, clipped_middle, lay
from ethernity.app.desk.pictures.page import Look
from ethernity.app.desk.pictures.wall import WallLook
from ethernity.app.desk.short_names import short_names
from ethernity.app.desk.shown_text import shown_text
from ethernity.jobs.shared.file_summary import format_count

# "ready": the run is over and the files were ready, but nobody knows whether they are saved.
FilesState = Literal["waiting", "running", "given up", "ready", "saved"]

# Seconds in which the light goes over all files at most, that one file takes, and that all take
# to go dark again.
_ALL_LIT, _ONE_LIT, _GOES_DARK = 1.0, 0.25, 0.3
# How much of a file is seen before it is ready, and in how many steps it lights up.
_GREY, _STEPS = 0.2, 10
_RATIO = 1.3
# The widths of a paper with a name below it. A single row of them can have this part of the height.
_NARROWEST_CARD, _WIDEST_CARD, _MOST_HEIGHT = 11, 28, 0.85
# The free cells between two such papers: usually, and so many that names have more room. Papers
# can also be this much narrower for that.
_BETWEEN, _MOST_BETWEEN = 3, 9
_NARROWER = 3
# The free cells after a name, before the tick of the next one. One is enough for a name that is
# whole only then. A cut one would look like a whole one.
_AFTER_NAME = 2
# Papers of two folders that are nearly as far apart, by so many cells, are exactly as far apart.
# The larger number counts when that costs nothing.
_NEARLY, _NEARLY_FREE = 3, 6
_WITH_SIZE = 15
_BETWEEN_GROUPS = 3
# More files than this don't share a dot while their folders are told apart.
_MOST_TO_A_DOT = 20
_OWN_NAME = "Files"
# The colours of a paper that are not those of the wall.
_PARTS = ("paper", "blank", "edge", "waiting")


@dataclass(frozen=True, slots=True)
class FilesFacts:
    """The files with their sizes, in the order in which the run makes them, and how far it is."""

    files: tuple[tuple[str, int], ...] = ()
    done: int = 0
    state: FilesState = "waiting"


class _Folder(NamedTuple):
    """Files that stand together. ``members`` are their places in the order of the run."""

    name: str
    members: tuple[int, ...]


class _Paper(NamedTuple):
    """The size of a paper in cells and half lines, and how far it is to the next ones."""

    columns: int
    halves: int
    along: int
    down: int
    named: bool = False

    @property
    def is_blank(self) -> bool:
        return self.columns <= 3

    @property
    def corner(self) -> int:
        """The side of the corner that is folded over. The smallest papers have none."""
        return 2 if self.named else 0 if self.is_blank else 1


def _card(columns: int, between: int = _BETWEEN) -> _Paper:
    """A paper with a name. It ends with a line, its name is on the next, and then one is free."""

    halves = 2 * round(columns * _RATIO / 2)
    return _Paper(columns, halves, columns + between, halves + 4, named=True)


def _small(columns: int) -> _Paper:
    halves = max(1, round(columns * _RATIO))
    return _Paper(columns, halves, columns + 1, halves + 1)


_SMALL = (*(_small(columns) for columns in range(_NARROWEST_CARD - 2, 1, -1)), _Paper(2, 2, 3, 3))
_DOT = _small(1)


class _Place(NamedTuple):
    """Where a folder is, how many papers are beside each other, and how far it is to the next.

    ``words`` are the cells that the line above it needs.
    """

    x: int
    y: int
    beside: int
    width: int
    along: int
    words: int


class _Layout(NamedTuple):
    """Where the papers are. ``each`` files share one, more than one only with very many.

    ``has_folders`` is False when there are too many of them. Then all files stand together, and
    the line above says how many folders they are in. ``sized`` is True when every paper has room
    for the size of its file. ``names`` has the words below every file, and ``headings`` those
    above every folder, as far as there is room for them.
    """

    folders: tuple[_Folder, ...]
    places: tuple[_Place, ...]
    paper: _Paper
    each: int
    size: Size
    has_folders: bool = True
    sized: bool = False
    names: tuple[str, ...] = ()
    headings: tuple[str, ...] = ()

    @property
    def has_summary(self) -> bool:
        """Whether a line says what all of them are. The heading of an only folder does that."""
        return not self.has_folders or (self.each > 1 and len(self.folders) > 1)


@lru_cache(maxsize=32)
def _layout(files: tuple[tuple[str, int], ...], width: int, height: int) -> _Layout:
    """The largest papers with which all files fit, with their names if there is room for them.

    The folders are worth more than the size of the papers, down to a dot for several files.
    """

    folders = _folders([path for path, _ in files], whole=True)
    tried: _Layout | None = None
    for tried in _ways(files, folders, width, height):
        if tried.size.width <= width and tried.size.height <= height:
            break
    if tried is None:
        raise ValueError("There are no files to draw.")
    if tried.paper.named:
        tried = _with_names([path for path, _ in files], tried, width, height)
    return tried._replace(
        sized=_have_room_for_sizes(files, tried.paper),
        headings=_headings(tried, width),
    )


def _with_names(paths: Sequence[str], found: _Layout, width: int, height: int) -> _Layout:
    """The same papers, or slightly narrower ones, so far apart that the names lack the least.

    The papers and their names are in the middle together. So a name is only cut when its row
    takes the whole width.
    """

    names = [shown_text(PurePosixPath(path).name) for path in paths]
    cells = [_NameCells(_cells(name), _cells(PurePosixPath(name).stem)) for name in names]
    best: tuple[_Lost, _Layout] | None = None
    paper = found.paper
    for columns in range(paper.columns, max(_NARROWEST_CARD, paper.columns - _NARROWER) - 1, -1):
        for between in range(paper.along - paper.columns, _MOST_BETWEEN + 1):
            tried = _try(found.folders, _card(columns, between), 1, width, height)
            if tried.size.width > width or tried.size.height > height:
                break
            tried = _spread(cells, tried, width, height)
            lost = _lost(cells, tried, width)
            if best is None or lost < best[0]:
                best = lost, tried
    layout = found if best is None else _in_step(cells, best[1], width, height)
    for folder, lacking in zip(layout.folders, _lacking(cells, layout, width), strict=True):
        # The others have room for all of their name.
        rooms = [lacking.get(index, cells[index].whole) for index in folder.members]
        short = short_names([names[index] for index in folder.members], rooms)
        for index, name in zip(folder.members, short, strict=True):
            names[index] = name
    ends = (x + 2 + _cells(names[index]) for index, x in _columns_of(layout))
    size = Size(max(layout.size.width, *ends), layout.size.height)
    return layout._replace(names=tuple(names), size=size)


def _columns_of(layout: _Layout) -> Iterator[tuple[int, int]]:
    """Each file and where its paper begins, from the left edge of the first one."""

    for folder, place in zip(layout.folders, layout.places, strict=True):
        for number, index in enumerate(folder.members):
            yield index, place.x + number % place.beside * place.along


def _spread(cells: Sequence[_NameCells], layout: _Layout, width: int, height: int) -> _Layout:
    """Share out the cells of each row, so that all names in it have the same room or are whole."""

    alongs: list[int] = []
    numbered = zip(layout.folders, layout.places, strict=True)
    for _, row in groupby(numbered, key=lambda one: one[1].y):
        alongs += _Row([_Needs.of(*one, cells) for one in row], layout.paper).alongs(width)
    return _moved(layout, alongs, width, height) or layout


def _in_step(cells: Sequence[_NameCells], layout: _Layout, width: int, height: int) -> _Layout:
    """Put the papers of folders below each other in line when they nearly are.

    A cell or two off looks like a mistake, so this may cost a name its last letters. A few more
    cells are taken only when no name loses by it.
    """

    alongs = [place.along for place in layout.places]
    seen = [
        number for number, place in enumerate(layout.places) if not place.x and place.beside > 1
    ]
    left = sorted({alongs[number] for number in seen})
    while left:
        for apart in (_NEARLY_FREE, _NEARLY):
            near = [along for along in left if along <= left[0] + apart]
            group = [number for number in seen if alongs[number] in near]
            ways = []
            for along in range(near[0], near[-1] + 1):
                tried = [along if number in group else old for number, old in enumerate(alongs)]
                if (moved := _moved(layout, tried, width, height)) is not None:
                    ways.append((_lost(cells, moved, width), -along, tried, moved))
            if not ways:
                continue
            lost, _, tried, moved = min(ways, key=lambda way: way[:2])
            if near[-1] <= near[0] + _NEARLY or lost <= _lost(cells, layout, width):
                alongs, layout = tried, moved
                break
        left = left[len(near) :]
    return layout


def _moved(layout: _Layout, alongs: Sequence[int], width: int, height: int) -> _Layout | None:
    """The same rows with so many cells from paper to paper. None when they don't stay the same."""

    moved = _try(layout.folders, layout.paper, 1, width, height, alongs=alongs)
    rows = [[place.y for place in one.places] for one in (layout, moved)]
    return moved if moved.size.width <= width and rows[0] == rows[1] else None


class _Needs(NamedTuple):
    """What a folder needs for its names.

    ``inner`` are the cells of the longest name with a paper after it. ``last`` has the names
    with nothing after them, each with the number of papers before it. ``words`` are the cells of
    the line above them.
    """

    beside: int
    words: int
    inner: int
    last: tuple[tuple[int, int], ...]

    @classmethod
    def of(cls, folder: _Folder, place: _Place, cells: Sequence[_NameCells]) -> _Needs:
        beside = place.beside
        whole = [cells[index].whole for index in folder.members]
        # The last file can have a free place beside it.
        ends = {*range(beside - 1, len(whole), beside), len(whole) - 1}
        inner = max((need for at, need in enumerate(whole) if at not in ends), default=0)
        longest: dict[int, int] = {}
        for at in ends:
            longest[at % beside] = max(whole[at], longest.get(at % beside, 0))
        return cls(beside, place.words, inner, tuple(longest.items()))


class _Row(NamedTuple):
    """Folders beside each other."""

    folders: list[_Needs]
    paper: _Paper

    def alongs(self, width: int) -> list[int]:
        """How far it is from paper to paper in each folder, when the row is so wide at most.

        Every name has the same room, and what a short one doesn't need goes to the others.
        """

        longest = max(max(one.inner, *(need for _, need in one.last)) for one in self.folders)
        for after in (_AFTER_NAME, 1):
            if self._ends_at(longest, after) <= width:
                return self._steps(longest, after)
        room = bisect_right(range(longest), width, key=lambda room: self._ends_at(room)) - 1
        return self._steps(max(0, room))

    def _steps(self, room: int, after: int = _AFTER_NAME) -> list[int]:
        least = min(_BETWEEN, self.paper.along - self.paper.columns)
        # The tick is before the name.
        needs = [
            one.inner if one is self.folders[-1] else max(one.inner, *(n for _, n in one.last))
            for one in self.folders
        ]
        return [max(self.paper.columns + least, 2 + min(need, room) + after) for need in needs]

    def _ends_at(self, room: int, after: int = _AFTER_NAME) -> int:
        """How wide the row is when no name is longer than this."""

        x = 0
        steps = self._steps(room, after)
        for one, along in zip(self.folders[:-1], steps, strict=False):
            x += max(one.beside * along - 1, one.words) + _BETWEEN_GROUPS
        end, along = self.folders[-1], steps[-1]
        names = [before * along + 2 + min(need, room) for before, need in end.last]
        return x + max((end.beside - 1) * along + self.paper.columns, end.words, *names)


class _NameCells(NamedTuple):
    """The cells of a whole name, and of one that lacks only what is printed on its paper."""

    whole: int
    stem: int


class _Lost(NamedTuple):
    """What the names lack: ``letters`` is what the worst one of each folder lacks, all in all.

    ``cut`` counts the names that are not whole. That matters less: a name that is whole at the
    cost of the one beside it would be no gain.
    """

    letters: int
    cut: int


def _lost(cells: Sequence[_NameCells], layout: _Layout, width: int) -> _Lost:
    """Names in a folder that are alike are cut to the least room. So that one counts for all."""

    letters = cut = 0
    for rooms in _lacking(cells, layout, width):
        least = min(rooms.values(), default=0)
        letters += max(0, max((cells[index].stem for index in rooms), default=0) - least)
        cut += len(rooms)
    return _Lost(letters, cut)


def _lacking(cells: Sequence[_NameCells], layout: _Layout, width: int) -> list[dict[int, int]]:
    """The names of each folder that have too little room below their papers, and how much it is."""

    lacking = []
    for folder, place, end in zip(layout.folders, layout.places, _ends(layout, width), strict=True):
        rooms = {}
        for number, index in enumerate(folder.members):
            # Its tick is before it. The edge of the picture can be nearer than what comes next.
            column = number % place.beside
            x = place.x + column * place.along
            is_last = column == place.beside - 1 or index == folder.members[-1]
            to_next = (end if is_last else x + place.along) - x - 2
            to_edge = width - x - 2
            if cells[index].whole > min(to_next - 1, to_edge):
                rooms[index] = min(to_next - _AFTER_NAME, to_edge)
        lacking.append(rooms)
    return lacking


def _ends(layout: _Layout, width: int) -> Iterator[int]:
    """Where the folder begins that is beside each one, or a place beyond the edge."""

    for place, after in zip_longest(layout.places, layout.places[1:]):
        yield after.x if after is not None and after.y == place.y else 2 * width


def _cells(words: str) -> int:
    """The cells that the words take on a canvas, where joined emoji have their own cells."""
    return sum(cells for _, cells in letters_of(words))


def _headings(layout: _Layout, width: int) -> tuple[str, ...]:
    """The name above every folder. Its count has the same room at every moment of a run."""

    if not layout.has_folders:
        return ()
    left = max(0, (width - layout.size.width) // 2)
    parts = [PurePosixPath(folder.name).parts for folder in layout.folders]
    shared = Counter(part for of_folder in parts for part in set(of_folder))
    return tuple(
        _heading(
            folder.name,
            min(place.width, width - left - place.x) - _beside_name(folder, layout),
            shared,
        )
        for folder, place in zip(layout.folders, layout.places, strict=False)
    )


def _beside_name(folder: _Folder, layout: _Layout) -> int:
    """The cells that a heading needs for its sign and its count."""

    count = 2 * len(str(len(folder.members))) + len(" of ")
    return 2 + 2 + count + (0 if layout.has_summary else _cells(_to_a_dot(layout.each)))


def _to_a_dot(each: int) -> str:
    return f", {each} to a dot" if each > 1 else ""


def _heading(name: str, room: int, shared: Counter[str]) -> str:
    """A path as far as there is room: its last folder first, then what the fewest others have."""

    if _cells(shown_text(name)) <= room or not name.endswith("/"):
        return clipped(name, room)
    parts = PurePosixPath(name).parts
    last = len(parts) - 1
    kept: set[int] = {last}
    if _cells(shown_text(_joined(parts, kept))) > room:
        return clipped_middle(f"{parts[last]}/", room, end=room)
    for index in sorted(range(last), key=lambda index: (shared[parts[index]], -index)):
        if _cells(shown_text(_joined(parts, {*kept, index}))) <= room:
            kept.add(index)
    return shown_text(_joined(parts, kept))


def _joined(parts: Sequence[str], kept: Collection[int]) -> str:
    """The path with a sign for every run of folders that are left out."""

    shown: list[str] = []
    for index, part in enumerate(parts):
        if index in kept:
            shown.append(part)
        elif not shown or shown[-1] != "…":
            shown.append("…")
    return "/".join(shown) + "/"


def _ways(
    files: tuple[tuple[str, int], ...], folders: tuple[_Folder, ...], width: int, height: int
) -> Iterator[_Layout]:
    """All ways to lay the files out, the best first. The last one is the smallest there is."""

    paths = [path for path, _ in files]
    top_folders = _folders(paths, whole=False)
    # Above a row of papers is a line, and one is below it.
    widest = min(width, max(_WIDEST_CARD, int(2 * (_MOST_HEIGHT * height - 2) / _RATIO)))
    cards = [_card(columns) for columns in range(widest, _NARROWEST_CARD - 1, -1)]
    cards.append(_card(_NARROWEST_CARD, between=2))
    both = (folders,) if top_folders == folders else (folders, top_folders)
    for some in both:
        # Below the first folder alone, two files of one name can't be told apart.
        if some is folders or _are_told_apart(paths, some):
            yield from (_try(some, card, 1, width, height) for card in cards)
    for papers in (_SMALL, (_DOT,)):
        for some in both:
            yield from (_try(some, paper, 1, width, height) for paper in papers)
    for some in both:
        for each in range(2, _MOST_TO_A_DOT + 1):
            yield _try(some, _DOT, each, width, height)
    is_one = len(folders) == 1
    all_files = folders if is_one else (_Folder(_OWN_NAME, tuple(range(len(files)))),)
    for paper in (*_SMALL, _DOT):
        yield _try(all_files, paper, 1, width, height, has_folders=is_one)
    for each in range(2, len(files) + 1):
        yield _try(all_files, _DOT, each, width, height, has_folders=is_one)


def _folders(paths: Sequence[str], *, whole: bool) -> tuple[_Folder, ...]:
    """The files by their folder, or by the first part of it, in the order of the run."""

    found: dict[str, list[int]] = {}
    for index, path in enumerate(paths):
        parts = PurePosixPath(path).parts[:-1]
        found.setdefault("/".join(parts if whole else parts[:1]), []).append(index)
    return tuple(
        _Folder(f"{name}/" if name else _OWN_NAME, tuple(members))
        for name, members in found.items()
    )


def _are_told_apart(paths: Sequence[str], folders: Sequence[_Folder]) -> bool:
    return all(
        max(Counter(PurePosixPath(paths[index]).name for index in folder.members).values()) == 1
        for folder in folders
    )


def _try(
    folders: tuple[_Folder, ...],
    paper: _Paper,
    each: int,
    width: int,
    height: int,
    *,
    has_folders: bool = True,
    alongs: Sequence[int] = (),
) -> _Layout:
    """Lay the folders beside and below each other. It ends early when they don't fit.

    ``alongs`` says for each folder how far it is from one paper to the next, where that is not
    the same in all.
    """

    between = paper.along - paper.columns
    # The names of two folders beside each other have a free cell between them too.
    beyond = 1 if paper.named else between
    most = max(1, (width + between) // paper.along)
    layout = _Layout(folders, (), paper, each, Size(0, 0), has_folders)
    # The line above them all is in the place of their headings when the folders aren't shown.
    y = 2 if has_folders and layout.has_summary else 0
    places: list[_Place] = []
    x = row_height = widest = 0
    for folder, along in zip(folders, alongs or [paper.along] * len(folders), strict=True):
        count = ceil(len(folder.members) / each)
        # Rows of one length, or nearly: no paper is alone on the last one.
        rows = ceil(count / most)
        beside = ceil(count / rows)
        words = min(width, _cells(shown_text(folder.name)) + _beside_name(folder, layout))
        # At the end of a row the papers can go up to the edge.
        needs = max((beside - 1) * along + paper.columns, words)
        wide = max(beside * along - beyond, words)
        high = 1 + ceil(((rows - 1) * paper.down + paper.halves) / 2) + paper.named
        if x and x + needs > width:
            x, y, row_height = 0, y + row_height + 1, 0
        places.append(_Place(x, y, beside, wide, along, words))
        widest, row_height = max(widest, x + needs), max(row_height, high)
        x += wide + _BETWEEN_GROUPS
        if y + row_height > height and len(places) < len(folders):
            break
    return layout._replace(places=tuple(places), size=Size(widest, y + row_height))


def _have_room_for_sizes(files: Sequence[tuple[str, int]], paper: _Paper) -> bool:
    """Whether every paper has room for the kind and the size of its file: all have it or none."""

    if not paper.named or paper.columns < _WITH_SIZE:
        return False
    return all(
        _cells(_kind_of(path)) + len(format_size(size)) + 1 <= paper.columns - 4
        for path, size in files
    )


def _kind_of(path: str) -> str:
    return PurePosixPath(path).suffix[1:].upper()


@lru_cache(maxsize=512)
def _paper_of(kind: str, size: str, paper: _Paper, look: Look, edge: Color) -> SmallPicture:
    """A paper with a folded corner. ``kind`` is what the name of the file ends with."""

    columns, halves = paper.columns, paper.halves
    canvas = Canvas(columns, (halves + 1) // 2, look.ground)
    ground, ink = look.paper, look.ink
    whole = Region(0, 0, columns, halves)
    canvas.fill(whole, ground)
    if not paper.is_blank and edge.a:
        canvas.fill(whole, ground.blend(edge.with_alpha(1), edge.a))
        canvas.fill(whole.shrink((1, 1, 1, 1)), ground)
    if paper.is_blank:
        return SmallPicture(canvas, halves)
    grey = ground.blend(ink, 0.22)
    corner = paper.corner
    canvas.fill(Region(columns - 2 * corner, 0, corner, corner), ground.blend(ink, 0.12))
    canvas.fill(Region(columns - corner, corner, corner, corner), ground.blend(ink, 0.35))
    if not paper.named:
        for y in range(2, halves - 1, 2):
            canvas.fill(Region(1, y, columns - (2 if y > corner else 3), 1), grey)
        return SmallPicture(canvas, halves)
    foot = halves - 4
    for index, y in enumerate(range(4, foot - 2, 2)):
        canvas.fill(Region(2, y, (columns - 4) * (4, 3, 4, 2)[index % 4] // 4, 1), grey)
    canvas.write(2, foot, clipped(kind, columns - 4), ink, bold=True)
    canvas.write(columns - 2 - len(size), foot, size, ground.blend(ink, 0.6))
    return SmallPicture(canvas, halves)


class FilesPicture(Drawing):
    """Every file in a place of its own. Nothing moves: a file only lights up.

    Pale paper is hardly seen on a light desk. So there it is white and has an edge, and one that
    waits is fainter. The smallest papers have nothing printed on them, and are dark there.
    """

    COMPONENT_CLASSES = {f"files-picture--{part}" for part in _PARTS}
    DEFAULT_CSS = """
    FilesPicture {
        & > .files-picture--paper, & > .files-picture--blank {
            color: $paper;
        }
        & > .files-picture--edge {
            color: transparent;
        }
        & > .files-picture--waiting {
            color: $unchecked;
        }
        &:light > .files-picture--paper {
            color: white;
        }
        &:light > .files-picture--blank {
            color: $foreground;
        }
        &:light > .files-picture--edge {
            color: $paper-ink 50%;
        }
        &:light > .files-picture--waiting {
            color: $unchecked 60%;
        }
    }
    """

    facts: reactive[FilesFacts] = reactive(FilesFacts())

    def __init__(self, clock: Callable[[], float] = monotonic) -> None:
        super().__init__(clock)
        # How far the light was at ``_since``. The last file has all of its light a bit after it.
        self._from = 0.0
        self._since = clock()
        # How many files can have light. Once the run is given up, no more come to that.
        self._done = 0

    def watch_facts(self, before: FilesFacts, facts: FilesFacts) -> None:
        if (before.done, before.state) == (facts.done, facts.state):
            return
        # What the run still tells once it is given up doesn't change how the files go dark.
        if before.state == facts.state == "given up":
            return
        starts = facts.state == "running" and before.state != "running"
        self._from = 0.0 if starts else self._light(before)
        self._since = self._clock()
        if facts.state != "given up":
            self._done = facts.done
        if self._is_seen:
            self.step_on()

    @property
    def _speed(self) -> float:
        """How many files light up in a second."""
        return max(1 / _ONE_LIT, len(self.facts.files) / _ALL_LIT)

    @property
    def _fade(self) -> float:
        """Over how many files the light grows from nothing to all of it."""
        return max(1.0, self._speed * _ONE_LIT)

    def _light(self, facts: FilesFacts) -> float:
        """How far the light is. File ``n`` begins to light up when it is at ``n``."""

        if facts.state == "given up":
            return self._from
        end = self._end_of(facts)
        if self.is_still:
            return end
        return min(end, self._from + (self._clock() - self._since) * self._speed)

    def _end_of(self, facts: FilesFacts) -> float:
        return facts.done + self._fade if facts.done else 0.0

    def is_moving(self) -> bool:
        facts = self.facts
        if self.is_still or facts.state == "waiting":
            return False
        if facts.state == "given up":
            return self._from > 0 and self._clock() - self._since < _GOES_DARK
        return self._light(facts) < self._end_of(facts)

    def draw(self, canvas: Canvas, width: int, height: int, look: WallLook) -> None:
        files = self.facts.files
        if not files:
            return
        layout = _layout(files, width, height)
        left = max(0, (width - layout.size.width) // 2)
        top = max(0, (height - layout.size.height) // 2)
        light = self._light(self.facts)
        lit = [self._brightness(index, light) for index in range(len(files))]
        if layout.has_summary:
            self._write_summary(canvas, left, top, lit, layout, look)
        for number, (folder, place) in enumerate(zip(layout.folders, layout.places, strict=False)):
            at = place._replace(x=left + place.x, y=top + place.y)
            of_folder = [lit[index] for index in folder.members]
            self._draw_papers(canvas, folder, at, layout, of_folder, look)
            if layout.has_folders:
                self._write_heading(canvas, layout, number, at, of_folder, look)

    def _brightness(self, index: int, light: float) -> float:
        """How much of its light this file has, from 0 to 1."""

        if index >= self._done:
            return 0.0
        lit = max(0.0, min(1.0, (light - index) / self._fade))
        if self.facts.state == "given up":
            gone = 1.0 if self.is_still else (self._clock() - self._since) / _GOES_DARK
            lit *= max(0.0, 1 - gone)
        return lit

    def _are_saved(self, lit: Sequence[float]) -> bool:
        return self.facts.state == "saved" and min(lit) >= 1

    def _draw_papers(
        self,
        canvas: Canvas,
        folder: _Folder,
        place: _Place,
        layout: _Layout,
        lit: Sequence[float],
        look: WallLook,
    ) -> None:
        paper, each = layout.paper, layout.each
        fresh, blank, edge, faint = colours_of(self, [f"files-picture--{part}" for part in _PARTS])
        waiting = look.page.ground.blend(faint.with_alpha(1), faint.a)
        page = look.page._replace(paper=fresh)
        if paper.is_blank:
            page, waiting = page._replace(paper=blank), look.empty
        for number in range(ceil(len(lit) / each)):
            shared = lit[number * each : (number + 1) * each]
            part = sum(shared) / len(shared)
            index = folder.members[number * each]
            path, size = self.facts.files[index]
            x = place.x + number % place.beside * place.along
            y = 2 * (place.y + 1) + number // place.beside * paper.down
            picture = _paper_of(
                _kind_of(path) if paper.named else "",
                format_size(size) if layout.sized else "",
                paper,
                page,
                edge,
            )
            seen = _GREY + (1 - _GREY) * round(part * _STEPS) / _STEPS
            lay(canvas, x, y, picture, waiting, seen)
            # What is behind the paper is seen where its corner is folded over.
            corner = Region(x + paper.columns - paper.corner, y, paper.corner, paper.corner)
            canvas.fill(corner, look.page.ground)
            if paper.named:
                # The tick has its place from the start, so that the name stays where it is.
                if self._are_saved(shared):
                    canvas.write(x, y + paper.halves, "✓", look.checked, bold=True)
                ink = look.empty_label.blend(look.making_label, part)
                canvas.write(x + 2, y + paper.halves, layout.names[index], ink)

    def _write_heading(
        self,
        canvas: Canvas,
        layout: _Layout,
        number: int,
        place: _Place,
        lit: Sequence[float],
        look: WallLook,
    ) -> None:
        name, count = layout.headings[number], self._count(lit)
        if not layout.has_summary:
            count += _to_a_dot(layout.each)
        ink = self._write_sign(canvas, place.x, 2 * place.y, lit, look)
        canvas.write(place.x + 2, 2 * place.y, name, ink, bold=True)
        canvas.write(place.x + 4 + _cells(name), 2 * place.y, count, look.label)

    def _write_summary(
        self,
        canvas: Canvas,
        x: int,
        y: int,
        lit: Sequence[float],
        layout: _Layout,
        look: WallLook,
    ) -> None:
        """Say what the dots stand for, and how many folders there are when they aren't shown."""

        words = f"{self._count(lit)} {'file' if len(lit) == 1 else 'files'}"
        if not layout.has_folders:
            paths = [path for path, _ in self.facts.files]
            words = f"{words} in {format_count(len(_folders(paths, whole=True)), 'folder')}"
        words += _to_a_dot(layout.each)
        ink = self._write_sign(canvas, x, 2 * y, lit, look)
        canvas.write(x + 2, 2 * y, clipped(words, canvas.area.width - x - 2), ink, bold=True)

    def _count(self, lit: Sequence[float]) -> str:
        total, done = len(lit), sum(part >= 1 for part in lit)
        is_going = self.facts.state == "running" and 0 < done < total
        return f"{done} of {total}" if is_going else str(total)

    def _write_sign(
        self, canvas: Canvas, x: int, y: int, lit: Sequence[float], look: WallLook
    ) -> Color:
        """Write a tick when all these files are saved. Returns the ink of the words beside it."""

        has_begun = self.facts.state == "saved" or max(lit) >= 1
        ink = look.making_label if has_begun else look.label
        if self._are_saved(lit):
            canvas.write(x, y, "✓", look.checked, bold=True)
        else:
            canvas.write(x, y, "▪", ink)
        return ink


__all__ = ["FilesFacts", "FilesPicture", "FilesState"]
