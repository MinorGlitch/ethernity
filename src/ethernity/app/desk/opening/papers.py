"""The papers of a backup while it is opened: its pages, its shards, and what is missing.

Every page and every shard is one paper. A code says which place it has in its backup and how many
codes there are, and a page holds a run of them. So a run that no file has is a page that is
missing, and its number is known when the photos fit only one of the layouts that are printed.
Which shards belong to the backup is only known from the snapshot, which has checked them.

``papers_facts`` works out everything the screen shows. Nothing here reads a file or draws.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from ethernity.app.desk.opening.backup_snapshot import OpenBackupSnapshot
from ethernity.app.desk.opening.page_layouts import PageLayout, Pages, Seen, pages_shown
from ethernity.app.desk.opening.read_files import FileCodes, FileState, ReadFile, ReadFiles
from ethernity.jobs.shared.file_summary import format_count
from ethernity.jobs.shared.recovery.recovery_inputs import CheckedSheet, SheetFault

PaperState = FileState
PaperKind = Literal["page", "shard", "signing_shard", "empty", "gap"]
# What a paper says about itself: nothing yet, being read, fine, less than it should have, unused.
Tone = Literal["quiet", "busy", "good", "asks", "wrong"]
Stage = Literal["nothing", "reading", "locked", "problem"]

STILL_READING = "Still reading it"
UNLOCKING = "Unlocking it"

# With more missing pages than this, their numbers are not named.
_NAMED_PAGES = 3
# From this many numbers on, those that follow each other are written as "2-7".
_SHORT_LIST = 5

_FAULTS: Mapping[SheetFault, tuple[str, ...]] = {
    "another_backup": ("From another backup", "Another backup"),
    "another_set": ("From another set", "Another set"),
    "not_verified": ("Can't be verified", "Not verified"),
    "not_opened": ("Can't be opened", "Not opened"),
    "no_sheet": ("No shard in it", "No shard"),
    "not_read": ("Can't be read", "Not read"),
}
_NOT_USED = "Not used"
# A shard is only used together with others of its own document. The backup and each update have
# their own shards.
_OF_ANOTHER_DOCUMENT = (*_FAULTS["another_set"], _NOT_USED)


@dataclass(frozen=True, slots=True)
class Paper:
    """One page or shard as a paper, or the gap where a page is missing.

    - ``kind`` is "empty" for a file among the pages that shows none.
    - ``number`` is the one of a shard, or of a page or the gap for one, when it is known.
    - ``state`` is "reading" also while a file is read once more. Then ``tone`` is not "busy".
    - ``tone`` is "quiet" also for a shard that was read, until the backup has checked it.
    - ``words`` are what stands below it. The first that fit are shown.
    - ``fault`` says why a shard is not used, in the same way.
    """

    file: Path | None
    kind: PaperKind
    state: PaperState = "read"
    tone: Tone = "quiet"
    number: int | None = None
    words: tuple[str, ...] = ()
    fault: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Asked:
    """What the user is asked for when pages are missing: the words, and those of the button."""

    words: str
    button: str


@dataclass(frozen=True, slots=True)
class Needed:
    """What it takes to open a backup, in words: every page, and the shards or the passphrase."""

    pages: str = "Every page"
    shards: str = "Shards"
    passphrase: str = "Passphrase"


@dataclass(frozen=True, slots=True)
class PapersFacts:
    """Everything the screen shows of the papers.

    - ``papers`` are the pages with their gaps, then the shards, one of each number.
    - ``gathered`` is whether the pages lie together as one backup, with the shards beside it.
    - ``pages`` is how many pages the backup has. 0 when it has only one, or when that is not sure.
    - ``places`` has the words of each shard that is still needed, and ``note`` says which.
    - ``title`` and ``fact`` are the heading. ``wrong`` is whether pages are missing.
    - ``doing`` says what goes on now, for the bar. Empty while nothing does.
    - ``asked`` is None when nothing better can be said than the app says anyway.
    - ``needed`` is there only while nothing is open.
    """

    papers: tuple[Paper, ...] = ()
    gathered: bool = False
    pages: int = 0
    places: tuple[str, ...] = ()
    note: str = ""
    title: str = "Reading"
    fact: str = ""
    doing: str = ""
    unlocking: bool = False
    wrong: bool = False
    asked: Asked | None = None
    needed: Needed | None = None


TO_OPEN = PapersFacts(title="Open a backup", needed=Needed())


def papers_facts(
    read: ReadFiles,
    found: OpenBackupSnapshot | None,
    *,
    stage: Stage,
    sheet_files: Collection[Path] = (),
    by_passphrase: bool = False,
    unlocking: bool = False,
    looks_at_pages: bool = False,
    pages_were_missing: bool = False,
) -> PapersFacts:
    """Work out the papers. ``found`` is what the last reading of the same pages found, if any.

    While the pages are read for the first time they lie in a row. Once the backup is known they
    are gathered, and stay so while it is read again for a shard or a passphrase. ``sheet_files``
    are the shards that are loaded on their own now. ``unlocking`` is whether the backup is being
    unlocked. With ``looks_at_pages`` it was read already, and only new files are looked at before
    they are added. With ``pages_were_missing``, the gaps stay while more pages are read.
    """

    pages = _Pages.of(read)
    if stage == "problem":
        return _with_missing_pages(read, pages)
    if found is None or found.phase == "failed":
        return _being_read(read, pages, sheet_files, gaps=pages_were_missing)

    shards = _shard_papers(read, found, sheet_files)
    papers = (*_page_papers(read, pages, gaps=False), *shards)
    # A passphrase needs no shards, so nothing is said about them.
    need = _Need("", (), "") if by_passphrase else _need(shards, found)
    facts = PapersFacts(
        papers, gathered=True, pages=pages.count, places=need.places, note=need.note
    )
    if stage == "locked":
        return replace(facts, title="Unlock", fact=need.words)
    if unlocking and not looks_at_pages:
        return replace(
            facts, title="Unlocking", fact="slow on purpose", doing=UNLOCKING, unlocking=True
        )
    return replace(facts, fact="" if looks_at_pages else need.words, doing=STILL_READING)


def _being_read(
    read: ReadFiles, pages: _Pages, sheet_files: Collection[Path], *, gaps: bool
) -> PapersFacts:
    papers = (*_page_papers(read, pages, gaps=gaps), *_shard_papers(read, None, sheet_files))
    return PapersFacts(papers, fact=pages.words if pages.total else "", doing=STILL_READING)


def _with_missing_pages(read: ReadFiles, pages: _Pages) -> PapersFacts:
    papers = (*_page_papers(read, pages, gaps=True), *_shard_papers(read, None, ()))
    return PapersFacts(
        papers, title="Pages", fact=pages.words, wrong=True, asked=_asked_for(papers, pages)
    )


def _asked_for(papers: Sequence[Paper], pages: _Pages) -> Asked | None:
    """Ask for the pages by their number, when it is known."""

    numbers = [paper.number for paper in papers if paper.kind == "gap" and paper.number]
    if len(numbers) > _NAMED_PAGES:
        return Asked(f"{len(numbers)} pages are missing", "Add the missing pages")
    if len(numbers) > 1:
        which = listed(numbers, "and")
        return Asked(f"Pages {which} are missing", f"Add pages {which}")
    if numbers:
        return Asked(f"Page {numbers[0]} is missing", f"Add page {numbers[0]}")
    if pages.all_were_seen and any(paper.tone == "asks" for paper in papers):
        return Asked("Some codes could not be read", "Add a better scan")
    if pages.have < pages.total:
        return Asked("Some pages are missing", "Add the missing pages")
    return None


# The pages


# A code by its document and its place in it. The signature has the place after all others.
_Code = tuple[bytes, int]


@dataclass(frozen=True, slots=True)
class _Page:
    """What was read of one page, from every photo of it. Or from a PDF, which can have them all."""

    files: tuple[Path, ...]
    codes: frozenset[_Code]

    def and_one_more(self, file: Path, codes: frozenset[_Code]) -> _Page:
        return _Page((*self.files, file), self.codes | codes)

    @property
    def first(self) -> _Code:
        return min(self.codes)

    @property
    def last(self) -> _Code:
        return max(self.codes)


@dataclass(frozen=True, slots=True)
class _Pages:
    """The pages that were read, in their order, and how those of the backup are laid out.

    ``layouts`` has the places of the codes on each page of a document. One is left out when the
    files don't tell for sure: with one PDF, or when the photos don't fit just one printed layout.
    """

    read: tuple[_Page, ...]
    totals: Mapping[bytes, int]
    one_page_each: bool
    layouts: Mapping[bytes, Pages]

    @classmethod
    def of(cls, read: ReadFiles) -> _Pages:
        items = [item for item in read.files if not item.is_shard]
        files = [item.found for item in items if item.found is not None]
        totals = {
            document.document: document.total for found in files for document in found.documents
        }
        one_page_each = all(item.is_one_page for item in items)
        pages: list[_Page] = []
        for found in files:
            codes = frozenset(_codes_of(found, totals))
            if codes:
                pages = _with_file(pages, found.file, codes, together=one_page_each)
        if one_page_each:
            order = list(dict.fromkeys(document for page in pages for document, _ in page.codes))
            pages.sort(key=lambda page: (order.index(page.first[0]), page.first[1]))
        layouts = _layouts_of(pages, totals, read.layouts) if one_page_each else {}
        return cls(tuple(pages), totals, one_page_each, layouts)

    @property
    def layout(self) -> Pages | None:
        """The pages of the backup. None with two documents, as each has a page 1 of its own."""

        return next(iter(self.layouts.values()), None) if len(self.totals) == 1 else None

    @property
    def have(self) -> int:
        return len(self._read_codes())

    @property
    def total(self) -> int:
        return sum(self.totals.values())

    @property
    def words(self) -> str:
        return f"{self.have} of {self.total} codes"

    @property
    def count(self) -> int:
        """How many pages all documents have. 0 for one, or when that is not sure of each."""

        count = sum(map(len, self.layouts.values()))
        return count if len(self.layouts) == len(self.totals) and count > 1 else 0

    @property
    def all_were_seen(self) -> bool:
        """Whether some code of every page was read. So the missing codes are on these pages."""

        if self.layout is not None:
            return len(self.layout) == len(self.read)
        if not self.one_page_each:
            return False
        between = sum(len(self.without_signatures(self.unread_on(page))) for page in self.read)
        return self.have + between == self.total

    def with_file(self, file: Path) -> _Page | None:
        return next((page for page in self.read if file in page.files), None)

    def number_of(self, page: _Page) -> int | None:
        """Which page it is, counted from 1. None when that is not sure."""

        if self.layout is None:
            return None
        return next(n for n, places in enumerate(self.layout, start=1) if page.first[1] in places)

    def unread_on(self, page: _Page) -> frozenset[_Code]:
        """The codes that are surely on this page, but could not be read."""

        if not self.one_page_each:
            return frozenset()
        number = self.number_of(page)
        if number is not None and self.layout is not None:
            document = page.first[0]
            return frozenset((document, place) for place in self.layout[number - 1]) - page.codes
        (document, first), (other, last) = page.first, page.last
        if document != other:
            return frozenset()
        return frozenset((document, place) for place in range(first, last)) - page.codes

    def without_signatures(self, codes: Collection[_Code]) -> set[_Code]:
        """Those that the heading counts."""

        return {code for code in codes if code[1] < self.totals.get(code[0], 0)}

    def _read_codes(self) -> set[_Code]:
        return self.without_signatures({code for page in self.read for code in page.codes})


def _codes_of(found: FileCodes, totals: Mapping[bytes, int]) -> Iterator[_Code]:
    for document in found.documents:
        for place in document.places:
            yield document.document, place
    for signed in found.signatures:
        yield signed, totals.get(signed, 0)


def _with_file(
    pages: Sequence[_Page], file: Path, codes: frozenset[_Code], *, together: bool
) -> list[_Page]:
    """Add what a file shows. Photos that share a code are photos of the same page."""

    same = [page for page in pages if together and page.codes & codes]
    if not same:
        return [*pages, _Page((file,), codes)]
    merged = same[0]
    for page in same[1:]:
        merged = _Page((*merged.files, *page.files), merged.codes | page.codes)
    merged = merged.and_one_more(file, codes)
    return [merged if page is same[0] else page for page in pages if page not in same[1:]]


def _layouts_of(
    pages: Sequence[_Page], totals: Mapping[bytes, int], layouts: Sequence[PageLayout]
) -> Mapping[bytes, Pages]:
    """Lay out every document for which the photos leave no doubt. None shows two documents."""

    photos: dict[bytes, list[Seen]] = {document: [] for document in totals}
    for page in pages:
        (document, first), (other, last) = page.first, page.last
        if document != other or document not in photos:
            return {}
        photos[document].append((first, last))
    # The signature is printed as the last code, also when no photo shows it.
    found = {
        document: pages_shown(totals[document] + 1, seen, layouts)
        for document, seen in photos.items()
    }
    return {document: shown for document, shown in found.items() if shown is not None}


def _page_papers(read: ReadFiles, pages: _Pages, *, gaps: bool) -> tuple[Paper, ...]:
    """The pages in their order, with a gap for each that nobody loaded, then the other files."""

    items = {item.file: item for item in read.files if not item.is_shard}
    row = [_page_paper(page, items, pages) for page in pages.read]
    if gaps and pages.layout is not None:
        shown = {paper.number for paper in row}
        for number in range(1, len(pages.layout) + 1):
            if number not in shown:
                row.insert(number - 1, Paper(None, "gap", number=number, words=(f"page {number}",)))
    others = [item for item in items.values() if pages.with_file(item.file) is None]
    return (*row, *map(_other_paper, others))


def _page_paper(page: _Page, items: Mapping[Path, ReadFile], pages: _Pages) -> Paper:
    file, number = page.files[0], pages.number_of(page)
    being_read = any(items[photo].state == "reading" for photo in page.files)
    state: PaperState = "reading" if being_read else items[file].state
    unread = pages.unread_on(page)
    tone: Tone = "asks" if unread else "good"
    return Paper(file, "page", state, tone, number, _words_of(page, unread, number, pages))


def _words_of(
    page: _Page, unread: Collection[_Code], number: int | None, pages: _Pages
) -> tuple[str, ...]:
    """How many codes were read, counted like the heading: without the one of the signature."""

    codes, missing = (len(pages.without_signatures(found)) for found in (page.codes, unread))
    if missing and number is not None:
        return (f"{codes} of {codes + missing}",)
    if unread and not missing:
        return ("no signature",)
    if not codes:
        return ("signature",)
    return format_count(codes, "code"), str(codes)


def _other_paper(item: ReadFile) -> Paper:
    """A file that is still to be read, or one that shows no page."""

    name = (item.file.stem,)
    if item.found is None:
        return Paper(item.file, "page", item.state, _tone_of(item), words=name)
    if item.found.fault is not None:
        return Paper(item.file, "empty", tone="wrong", words=name, fault=_FAULTS[item.found.fault])
    return Paper(item.file, "empty", words=("no codes",))


def _tone_of(item: ReadFile) -> Tone:
    return "busy" if item.state == "reading" else "quiet"


# The shards


def _shard_papers(
    read: ReadFiles, found: OpenBackupSnapshot | None, loaded: Collection[Path]
) -> tuple[Paper, ...]:
    """The shards that the backup has checked, then those of files that were loaded since.

    Two photos of the same shard count once. A shard that was taken away since is left out.
    """

    papers: dict[object, Paper] = {}
    checked: set[Path] = set()
    if found is not None:
        files = _files_of_shards(read)
        counted = found.sheet_count("passphrase")
        # The backup has checked every shard among its pages.
        checked.update(item.file for item in read.files if not item.as_shard)
        for sheet in found.sheets:
            if sheet.file is None:
                same = files[_same_shard(sheet, wrong=False)]
                # Several that can't be read are the same shard for all that is known. They come
                # in the order of their files.
                sheet = replace(sheet, file=same.pop(0) if same else None)
            elif sheet.file not in loaded:
                continue
            paper = _checked_paper(sheet, counted.belongs_to if counted is not None else None)
            papers.setdefault(_same_shard(sheet, wrong=not sheet.fits), paper)
        checked.difference_update(loaded)
        checked.update(sheet.file for sheet in found.sheets if sheet.file is not None)

    known = _known_documents(read, found)
    for item in read.files:
        if item.file not in checked:
            for key, paper in _unchecked_papers(item, known):
                papers.setdefault(key, paper)
    waiting = set(loaded) - checked - {item.file for item in read.files}
    for file in loaded:
        if file in waiting:
            papers[file] = Paper(file, "shard", "waiting", words=(file.stem,))
    return tuple(papers.values())


def _files_of_shards(read: ReadFiles) -> defaultdict[object, list[Path]]:
    """The files of the shards among the pages, which the backup has checked without their files.

    A shard beside the codes of a page has none. It is a paper of its own.
    """

    files: defaultdict[object, list[Path]] = defaultdict(list)
    for item in read.files:
        if item.as_shard or item.found is None or item.found.documents:
            continue
        for sheet in item.found.sheets:
            files[_same_shard(replace(sheet, file=None), wrong=False)].append(item.file)
    return files


def _same_shard(sheet: CheckedSheet, *, wrong: bool) -> object:
    """What two photos of one shard have in common. A wrong one never counts as a good one."""

    if sheet.number is None:
        return sheet.file, sheet.backup_id
    return sheet.kind, sheet.number, sheet.backup_id, wrong


def _known_documents(read: ReadFiles, found: OpenBackupSnapshot | None) -> frozenset[str]:
    """The ids of the documents that a shard can belong to. Empty while that is not known yet."""

    if found is None and not read.pages_known:
        return frozenset()
    ids = {
        document.document.hex()
        for item in read.files
        if item.found is not None and not item.as_shard
        for document in item.found.documents
    }
    if found is not None and found.documents == 1 and found.backup_id is not None:
        ids.add(found.backup_id)  # A backup that was typed has no files with pages.
    return frozenset(ids)


def _unchecked_papers(item: ReadFile, known: frozenset[str]) -> Iterator[tuple[object, Paper]]:
    """The shards in a file that the backup has not checked yet, as they name themselves.

    None of them is good yet. One that names another document than the pages is wrong already.
    """

    found = item.found
    if found is None:
        if item.as_shard:
            words = (item.file.stem,)
            yield item.file, Paper(item.file, "shard", item.state, _tone_of(item), words=words)
        return
    if item.as_shard and not found.sheets:
        yield item.file, _unusable_paper(item.file, found.fault or "no_sheet")
    # Beside a page, a shard is a paper of its own.
    file = item.file if item.is_shard else None
    for sheet in found.sheets:
        stranger = bool(known) and sheet.backup_id is not None and sheet.backup_id not in known
        if sheet.number is None:
            paper = _unusable_paper(file, sheet.fault or "not_read")
        elif stranger:
            paper = _numbered_paper(file, sheet, "wrong", _FAULTS["another_backup"])
        else:
            paper = _numbered_paper(file, sheet, "quiet")
        yield _same_shard(sheet, wrong=paper.tone == "wrong"), paper


def _checked_paper(sheet: CheckedSheet, counted: str | None) -> Paper:
    """A shard as the backup sees it: one of its own, or one that is not used.

    ``counted`` is the document whose shards are counted. A shard of another one is not wrong, but
    is not used beside them.
    """

    if sheet.fits:
        if sheet.kind == "passphrase" and sheet.belongs_to != counted:
            paper = _numbered_paper(sheet.file, sheet, "quiet")
            return replace(paper, fault=_OF_ANOTHER_DOCUMENT)
        return _numbered_paper(sheet.file, sheet, "good")
    fault = sheet.fault or "not_read"
    if sheet.number is None:
        return _unusable_paper(sheet.file, fault)
    return _numbered_paper(sheet.file, sheet, "wrong", _FAULTS[fault])


def _unusable_paper(file: Path | None, fault: SheetFault) -> Paper:
    name = (file.stem,) if file is not None else ()
    return Paper(file, "shard", tone="wrong", words=name, fault=(*_FAULTS[fault], _NOT_USED))


def _numbered_paper(
    file: Path | None, sheet: CheckedSheet, tone: Tone, fault: tuple[str, ...] = ()
) -> Paper:
    is_key = sheet.kind == "signing_key"
    return Paper(
        file,
        "signing_shard" if is_key else "shard",
        tone=tone,
        number=sheet.number,
        words=(f"{'Key shard' if is_key else 'Shard'} {sheet.number}",),
        fault=(*fault, _NOT_USED) if fault else (),
    )


@dataclass(frozen=True, slots=True)
class _Need:
    """What to say about the shards. ``places`` has the words of each one still needed."""

    words: str = "No shards yet"
    places: tuple[str, ...] = ("any shard",)
    note: str = "The first one shows how many you need"


def _need(papers: Sequence[Paper], found: OpenBackupSnapshot) -> _Need:
    """How many shards there are, how many it takes, and which ones can still come.

    Only those count that the backup has checked. One that it has not checked yet has its place.
    """

    coming = sum(
        paper.kind == "shard" and paper.tone in ("quiet", "busy") and not paper.fault
        for paper in papers
    )
    count = found.sheet_count("passphrase")
    if count is None:
        return _Need(places=(), note="") if coming else _Need()
    words = f"{min(len(count.loaded), count.needed)} of {count.needed} shards"
    if count.complete:
        return _Need(words, (), "")
    places, note = _free_places(count.missing, count.others)
    places = places[coming:]
    return _Need(words, places, note if places else "")


def _free_places(missing: int, others: Sequence[int]) -> tuple[tuple[str, ...], str]:
    """The words in each free place, and the note below them that says which shards can fill it."""

    if missing == len(others):
        return tuple(f"shard {number}" for number in others), ""
    if missing == 1 and len(others) == 2:
        return (f"shard {others[0]} or {others[1]}",), ""
    if missing == 1 and len(others) <= _SHORT_LIST:
        return ("any shard",), f"Shard {listed(others, 'or')}"
    return ("any shard",) * missing, f"Any {missing} of shards {listed(others, 'and')}"


def listed(numbers: Sequence[int], joined: str) -> str:
    """Write numbers as "2, 3, 4 and 5". Many are shorter as "2-7, 9 and 12-20"."""

    parts = [str(number) for number in numbers]
    if len(numbers) > _SHORT_LIST:
        runs: list[list[int]] = []
        for number in numbers:
            if runs and runs[-1][-1] == number - 1:
                runs[-1].append(number)
            else:
                runs.append([number])
        parts = [
            part
            for run in runs
            for part in ([f"{run[0]}-{run[-1]}"] if len(run) > 2 else map(str, run))
        ]
    *first, last = parts
    return f"{', '.join(first)} {joined} {last}" if first else last


__all__ = [
    "STILL_READING",
    "TO_OPEN",
    "UNLOCKING",
    "Asked",
    "Needed",
    "Paper",
    "PaperKind",
    "PaperState",
    "PapersFacts",
    "Stage",
    "Tone",
    "listed",
    "papers_facts",
]
