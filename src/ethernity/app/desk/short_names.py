"""The names of files that stand side by side, cut so that they can still be told apart."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from pathlib import PurePosixPath

from rich.cells import cell_len

from ethernity.app.desk.pictures.canvas import letters_of
from ethernity.app.desk.pictures.drawing import clipped, clipped_middle

# With fewer cells than this, a name has no room for a sign on both sides of a part of it.
_LEAST_AROUND = 6
# Rooms that differ by no more cells are one room. Else names look uneven by a letter or two.
_NEARLY = 3
# As far as they can't be told apart, two digits are the same.
_ANY_DIGIT = str.maketrans("123456789", "000000000")


def short_names(names: Sequence[str], rooms: Sequence[int]) -> list[str]:
    """Cut each name that is longer than its room. What it ends with is printed on the paper.

    Names of a series are those that differ in their numbers only, or not at all in the least of
    these rooms. When one of them is cut, all are cut to that room and in one way: at the end, or
    in the middle, or around the part that differs. More room for one of them would make it look
    like another kind of name.
    """

    cut = [index for index, name in enumerate(names) if _cells(name) > rooms[index]]
    if not cut:
        return list(names)
    least = min(rooms[index] for index in cut)
    short = list(names)
    for index in cut:
        room = rooms[index]
        short[index] = _cut_end(names[index], least if room <= least + _NEARLY else room)
    for index, name in _in_series(names, least).items():
        short[index] = name
    return short


def _in_series(names: Sequence[str], room: int) -> dict[int, str]:
    """The names that belong to a series, by their place. All of them are cut in one way."""

    begin = [_cut_end(name.translate(_ANY_DIGIT), room) for name in names]
    groups = [
        group
        for group in _alike(names, begin, by_kind=False)
        if any(_cells(names[index]) > room for index in group)
    ]
    together = sorted(index for group in groups for index in group)
    all_names = [names[index] for index in together]
    short = _cut_simply(all_names, room)
    if short is None and len(groups) > 1:
        found = {
            index: name
            for group in groups
            for index, name in zip(
                group, _cut_around([names[at] for at in group], room), strict=True
            )
        }
        short = [found[index] for index in together]
        if _alike(all_names, short, by_kind=True):
            # Two series lack what tells them apart. So they are cut as one.
            short = None
    return dict(zip(together, short or _cut_around(all_names, room), strict=True))


def _cut_simply(names: Sequence[str], room: int) -> list[str] | None:
    """All of them cut at their end or in their middle. None when some look the same then."""

    for cut in (_cut_end, _cut_middle):
        short = [cut(name, room) for name in names]
        if not _alike(names, short, by_kind=True):
            return short
    return None


def _cut_end(name: str, room: int) -> str:
    return clipped(_stem(name), room)


def _cut_middle(name: str, room: int) -> str:
    return clipped_middle(_stem(name), room, end=room)


def _cut_around(names: Sequence[str], room: int) -> list[str]:
    """Keep the part that is not the same in all, and as much of what is around it as fits."""

    if room < _LEAST_AROUND:
        return [_cut_end(name, room) for name in names]
    letters = [[letter for letter, _ in letters_of(_stem(name))] for name in names]
    start = _same(letters)
    after = _same([list(reversed(of_name[start:])) for of_name in letters])
    ways = list(_ways_around(letters, start, after, room))
    for short in ways:
        if not _alike(names, short, by_kind=True):
            return short
    short = ways[0]
    for group in _alike(names, short, by_kind=True):
        # In a part of them more is the same. So what differs there is elsewhere.
        if len(group) < len(names):
            of_group = _cut_around([names[index] for index in group], room)
            for index, name in zip(group, of_group, strict=True):
                short[index] = name
    return short


def _ways_around(
    letters: Sequence[Sequence[str]], start: int, after: int, room: int
) -> Iterator[list[str]]:
    """Ways to cut names that have so many letters in common at both ends, the best one first.

    With the last way a name has three signs, and is hard to read.
    """

    end = "…" if after else ""
    left = room - len(end)
    # The start and the part that differs. It can differ in two places, so either can be longer.
    kept = ["".join(of_name[: len(of_name) - after]) for of_name in letters]
    for tail in (left, left // 2, left // 3):
        yield [f"{clipped_middle(name, left, end=tail)}{end}" for name in kept]
    whole = ["".join(of_name) for of_name in letters]
    for tail in (room // 2, room // 3):
        yield [clipped_middle(name, room, end=tail) for name in whole]
    # They end alike and differ before that. So the start of the names makes room for it.
    yield [f"…{_part_from(start, of_name, room - 1)}" for of_name in letters]
    parts = [of_name[: len(of_name) - after] for of_name in letters]
    yield [f"…{_part_from(start, of_name, left - 1)}{end}" for of_name in parts]


def _part_from(start: int, letters: Sequence[str], room: int) -> str:
    """The letters from ``start`` on, and as many of those before them as there is room for."""

    while start and cell_len("".join(letters[start - 1 :])) <= room:
        start -= 1
    return clipped_middle("".join(letters[start:]), room, end=room)


def _same(names: Sequence[Sequence[str]]) -> int:
    """How many letters all of them begin with."""

    count = 0
    for letters in zip(*names, strict=False):
        if len(set(letters)) > 1:
            break
        count += 1
    return count


def _alike(names: Sequence[str], short: Sequence[str], *, by_kind: bool) -> list[list[int]]:
    """The places of the names that look the same, group by group. A kind can make a difference."""

    groups: dict[tuple[str, str], list[int]] = {}
    for index, name in enumerate(names):
        groups.setdefault((short[index], _kind(name) if by_kind else ""), []).append(index)
    return [group for group in groups.values() if len(group) > 1]


def _cells(words: str) -> int:
    """The cells that the words take on a canvas, where joined emoji have their own cells."""
    return sum(cells for _, cells in letters_of(words))


def _kind(name: str) -> str:
    return PurePosixPath(name).suffix.upper()


def _stem(name: str) -> str:
    return PurePosixPath(name).stem


__all__ = ["short_names"]
