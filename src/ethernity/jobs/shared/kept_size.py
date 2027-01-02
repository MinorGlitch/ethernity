"""The size that something had when it was packed, for the next count of its pages."""

from __future__ import annotations

from collections.abc import Callable, Hashable

# When a backup is made, as far as its size for a count goes. The time takes 4 bytes less in one
# second of 128, so with the time of now two counts of the same files could differ.
COUNTED_AS_MADE_AT = 1_800_000_001


class KeptSize:
    """Remembers one number: how large what was packed last is, and what it was.

    Files take long to read and to pack, and how they are printed doesn't change their size.
    It never keeps what was packed. Whoever counts for a screen owns one, so it ends with that.
    Several counts can use it at once.

    A name tells everything that decides the size, and holds nothing secret. Files are named by
    what the disk says of them, such as their size and the time of their last change. A program
    that writes through a memory map can change a file without the disk saying so until it lets go
    of the map. Until then the size is that of before. What is made is always read anew.
    """

    def __init__(self) -> None:
        # Both are written as one, so that nobody ever sees a new name with an old size.
        self._kept: tuple[Hashable, int] | None = None

    def of(self, name: Callable[[], Hashable], pack: Callable[[], int]) -> int:
        """The size of what has this name now. It is packed unless it was the last time.

        ``name`` is asked again after the packing: what has changed meanwhile is not kept, because
        nobody knows which of the two was packed.
        """

        now = name()
        if (kept := self.size_of(now)) is not None:
            return kept
        size = pack()
        if name() == now:
            self.keep(now, size)
        return size

    @property
    def is_empty(self) -> bool:
        return self._kept is None

    def size_of(self, name: Hashable) -> int | None:
        """The size, if what was packed last has this name."""

        kept = self._kept
        return kept[1] if kept is not None and kept[0] == name else None

    def keep(self, name: Hashable, size: int) -> None:
        self._kept = (name, size)

    def forget(self) -> None:
        self._kept = None


__all__ = ["COUNTED_AS_MADE_AT", "KeptSize"]
