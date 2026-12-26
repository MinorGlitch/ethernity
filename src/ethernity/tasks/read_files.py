"""What was read of each file of an opened backup, kept while the backup is open.

A worker reads the files one by one and tells each step. The steps make up ``ReadFiles``, which
says for every file whether it waits, is being read, or was read, and what was found in it.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal

from ethernity.encoding.framing import Frame, FrameType
from ethernity.tasks.page_layouts import PageLayout
from ethernity.tasks.recovery_inputs import CheckedSheet, SheetFault, SheetsIn, check_sheets

FileState = Literal["waiting", "reading", "read"]


@dataclass(frozen=True, slots=True)
class DocumentCodes:
    """The codes of one document that a file has: their places, and how many the document has."""

    document: bytes
    total: int
    places: frozenset[int]


@dataclass(frozen=True, slots=True)
class FileCodes:
    """What was read from one file.

    - ``codes`` are all of them, also the one with the signature.
    - ``signatures`` are the documents whose signature is in it. It is the last code of each.
    - ``sheets`` are the shards in it, as they name themselves. Whether they belong to the backup
      is only known once all of it was read.
    - ``one_page`` is False for a PDF, which can have every page of a backup.
    - ``fault`` says why nothing could be read from it.
    - ``version`` is the one of the file on the disk when it was read.
    - ``frames`` are the codes themselves. ``OpenBackup`` keeps those of an export, so that it is
      not read again for each shard that is added.
    """

    file: Path
    codes: int = 0
    documents: tuple[DocumentCodes, ...] = ()
    sheets: tuple[CheckedSheet, ...] = ()
    one_page: bool = True
    fault: SheetFault | None = None
    signatures: frozenset[bytes] = frozenset()
    version: str = field(default="", compare=False)
    frames: tuple[Frame, ...] = field(default=(), repr=False, compare=False)

    @property
    def page_codes(self) -> int:
        return sum(len(document.places) for document in self.documents)


def is_one_page(file: Path) -> bool:
    """Whether a file can only show one page, as a photo does."""

    return file.suffix.lower() != ".pdf"


def codes_in(file: Path, frames: Sequence[Frame], *, version: str = "") -> FileCodes:
    """Sort the codes of one file into those of pages and those of shards."""

    places: dict[bytes, set[int]] = {}
    totals: dict[bytes, int] = {}
    for frame in frames:
        if frame.frame_type == FrameType.MAIN_DOCUMENT:
            places.setdefault(frame.doc_id, set()).add(frame.index)
            totals[frame.doc_id] = frame.total
    documents = tuple(
        DocumentCodes(document, totals[document], frozenset(found))
        for document, found in places.items()
    )
    sheets = tuple(
        sheet
        for sheet in check_sheets([SheetsIn(tuple(frames), file)], ())
        if sheet.fault != "no_sheet"
    )
    return FileCodes(
        file,
        len(frames),
        documents,
        sheets,
        is_one_page(file),
        signatures=frozenset(
            frame.doc_id for frame in frames if frame.frame_type == FrameType.AUTH
        ),
        version=version,
        frames=tuple(frames),
    )


@dataclass(frozen=True, slots=True)
class Expected:
    """The files that are about to be read: pages, or shards that were loaded on their own."""

    files: tuple[Path, ...]
    as_shards: bool = False


@dataclass(frozen=True, slots=True)
class Began:
    """The reading of one file began."""

    file: Path


@dataclass(frozen=True, slots=True)
class PagesRead:
    """Every file with pages was read. So it is known which backup they are of.

    ``layouts`` are those in which its pages can have been printed.
    """

    layouts: tuple[PageLayout, ...] = ()


# What a worker tells while it reads. A ``FileCodes`` says that its file was read, or can't be.
ReadStep = Expected | Began | FileCodes | PagesRead


@dataclass(frozen=True, slots=True)
class ReadFile:
    """One file of the backup, and what was found in it once it was read.

    ``as_shard`` is whether it was loaded on its own as a shard. A file that is read among the
    pages is one of them, also when it was loaded as a shard before or is loaded as one too.
    """

    file: Path
    state: FileState = "waiting"
    found: FileCodes | None = None
    as_shard: bool = False

    @property
    def is_shard(self) -> bool:
        """Whether it lies with the shards. Among the pages, only a file with nothing else does."""

        found = self.found
        if self.as_shard or found is None:
            return self.as_shard
        return bool(found.sheets) and not (found.documents or found.signatures)

    @property
    def is_one_page(self) -> bool:
        return self.found.one_page if self.found is not None else is_one_page(self.file)


@dataclass(frozen=True, slots=True)
class ReadFiles:
    """The files of the opened backup in the order they are read. What was read of them stays.

    ``told`` are those that were told since the last reading of the pages began, and
    ``pages_known`` is whether that reading came to its end. ``reads_shards`` is whether the files
    that are read now were loaded as shards. ``layouts`` are those of ``PagesRead``.
    """

    files: tuple[ReadFile, ...] = ()
    told: frozenset[Path] = frozenset()
    pages_known: bool = False
    reads_shards: bool = False
    layouts: tuple[PageLayout, ...] = ()

    def after(self, step: ReadStep) -> ReadFiles:
        """The same files one step later."""

        if isinstance(step, Expected):
            read = replace(self, reads_shards=step.as_shards)
            if not step.as_shards:
                read = replace(read, told=frozenset(), pages_known=False)
            return read._expecting(step.files)
        if isinstance(step, PagesRead):
            return replace(self._with_the_pages_told(), layouts=step.layouts)
        if isinstance(step, Began):
            # What was found in a file before stays while it is read again.
            return self._with(step.file, lambda item: replace(item, state="reading"))
        return self._with(step.file, lambda item: replace(item, state="read", found=step))

    def found_in(self, file: Path) -> FileCodes | None:
        """What was read from a file. None when it was not read yet."""

        return next((item.found for item in self.files if item.file == file), None)

    def with_shards(self, loaded: Collection[Path]) -> ReadFiles:
        """Forget the shards that are no longer loaded."""

        kept = tuple(item for item in self.files if not item.as_shard or item.file in loaded)
        return replace(self, files=kept)

    def _with_the_pages_told(self) -> ReadFiles:
        """Forget the pages that are no longer there, like a photo that left the folder.

        When no file was told, the pages are the ones of before and nobody had to read them.
        """

        kept = tuple(item for item in self.files if item.as_shard or item.file in self.told)
        return replace(self, files=kept if self.told else self.files, pages_known=True)

    def _expecting(self, files: Iterable[Path]) -> ReadFiles:
        read = self
        for file in dict.fromkeys(files):
            read = read._with_one(file, lambda item: item)
        return read

    def _with(self, file: Path, change: Callable[[ReadFile], ReadFile]) -> ReadFiles:
        return replace(self._with_one(file, change), told=self.told | {file})

    def _with_one(self, file: Path, change: Callable[[ReadFile], ReadFile]) -> ReadFiles:
        """Change one file, or add it. While the pages are read, it is one of them."""

        def changed(item: ReadFile) -> ReadFile:
            return change(replace(item, as_shard=item.as_shard and self.reads_shards))

        if all(item.file != file for item in self.files):
            new = ReadFile(file, as_shard=self.reads_shards)
            return replace(self, files=(*self.files, changed(new)))
        files = tuple(changed(item) if item.file == file else item for item in self.files)
        return replace(self, files=files)


__all__ = [
    "Began",
    "DocumentCodes",
    "Expected",
    "FileCodes",
    "FileState",
    "PagesRead",
    "ReadFile",
    "ReadFiles",
    "ReadStep",
    "codes_in",
    "is_one_page",
]
