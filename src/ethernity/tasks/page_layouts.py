"""How the codes of a backup are shared out over its pages, and which layout photos show.

A code says which place it has in its document, but not on which page it was printed. How many
codes a page has depends only on the design and the paper. So the pages have numbers once the
photos fit just one of the layouts that Ethernity prints.
"""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from functools import cache

from ethernity.page_sizes import PAPER_SIZES
from ethernity.render.backend_dispatch import plan_qr_pages
from ethernity.render.designs import list_design_definitions
from ethernity.render.doc_types import DOC_TYPE_MAIN

# The places of the codes on each page, in their order.
Pages = tuple[range, ...]
# The first and the last place of the codes in one photo.
Seen = tuple[int, int]


@dataclass(frozen=True, slots=True)
class PageLayout:
    """How many codes the first page of a backup has room for, and each page after it."""

    first: int
    later: int

    def pages(self, codes: int) -> Pages:
        starts = (0, *range(self.first, codes, self.later))
        return tuple(range(*ends) for ends in zip(starts, (*starts[1:], codes), strict=True))


@cache
def printed_layouts() -> tuple[PageLayout, ...]:
    """The layouts of all designs on all papers. It reads their files: call it from a worker."""

    layouts = []
    for name, design in list_design_definitions().items():
        for paper in PAPER_SIZES.values():
            if design.supports_page_size(DOC_TYPE_MAIN, paper):
                pages = plan_qr_pages(name, paper, DOC_TYPE_MAIN)
                layouts.append(PageLayout(pages.first.capacity, pages.later.capacity))
    return tuple(dict.fromkeys(layouts))


def pages_shown(codes: int, photos: Sequence[Seen], layouts: Iterable[PageLayout]) -> Pages | None:
    """The pages of a document with so many codes, when the photos leave no doubt about them.

    A photo can lack codes at the ends of its page, or show half of a page, or several pages
    laid beside each other. So one layout alone has to fit, no other may explain the photos
    in such a way, and enough of the pages must have been read from end to end.
    """

    printed = {layout.pages(codes) for layout in layouts}
    fitting = [pages for pages in printed if _shows_a_page_each(photos, pages)]
    if len(fitting) != 1:
        return None
    (pages,) = fitting
    others = [other for other in printed if other != pages]
    if any(
        _is_made_of(pages, other) or _shows_halves_or_several(photos, other) for other in others
    ):
        return None
    whole = sum((page[0], page[-1]) in photos for page in pages)
    enough = min(len(pages), 2 if len(pages) <= 3 else 3)
    return pages if whole >= enough else None


def _on_pages(photos: Iterable[Seen], pages: Pages) -> list[tuple[int, int]]:
    """The first and the last page that each photo shows, counted from 1."""

    starts = [page[0] for page in pages]
    return [(bisect_right(starts, first), bisect_right(starts, last)) for first, last in photos]


def _shows_a_page_each(photos: Collection[Seen], pages: Pages) -> bool:
    shown = _on_pages(photos, pages)
    return len(set(shown)) == len(photos) and all(first == last for first, last in shown)


def _is_made_of(pages: Pages, smaller: Pages) -> bool:
    """Whether each page holds whole pages of another layout: photos cannot tell the two apart."""

    return {page[0] for page in pages} <= {page[0] for page in smaller}


def _shows_halves_or_several(photos: Sequence[Seen], pages: Pages) -> bool:
    """Whether each photo can show one page, half of one, or whole pages beside each other."""

    photos_of: Counter[int] = Counter()
    for photo, (first, last) in zip(photos, _on_pages(photos, pages), strict=True):
        whole = photo == (pages[first - 1][0], pages[last - 1][-1])
        if first != last and not whole:
            return False
        photos_of.update(range(first, last + 1))
    return max(photos_of.values(), default=0) <= 2


__all__ = ["PageLayout", "Pages", "Seen", "pages_shown", "printed_layouts"]
