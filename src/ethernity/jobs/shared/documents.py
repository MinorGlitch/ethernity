"""Facts about printed documents, including saved PDFs after publication."""

from __future__ import annotations

import stat
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pypdf import PdfReader
from pypdf.errors import PdfReadError

# The PDFs a task can make. "backup" holds the encrypted files, also those of an update or a rebuilt
# backup. "sheet" and "signing_sheet" are recovery sheets for the passphrase and the signing key.
DocumentKind = Literal["backup", "guide", "inventory", "sheet", "signing_sheet", "kit"]


@dataclass(frozen=True, slots=True)
class CreatedDocument:
    """A PDF that a task has saved.

    ``pages`` is None when they were not counted. Leave the number out then.
    """

    path: Path
    kind: DocumentKind
    pages: int | None


_PdfLook = Literal["there", "gone", "unknown"]


def counted_documents(
    kinds: tuple[tuple[DocumentKind, tuple[Path, ...]], ...],
) -> tuple[CreatedDocument, ...]:
    """Count update and replacement PDFs independently, skipping any that have gone."""

    documents = []
    for kind, paths in kinds:
        for path in paths:
            pages = None
            try:
                pages = len(PdfReader(path).pages)
            except (FileNotFoundError, NotADirectoryError):
                continue
            except (OSError, ValueError, PdfReadError):
                pass
            documents.append(CreatedDocument(path=path, kind=kind, pages=pages))
    return tuple(documents)


def saved_documents(
    output_paths: tuple[Path, ...],
    kinds: tuple[tuple[DocumentKind, tuple[Path, ...]], ...],
) -> tuple[CreatedDocument, ...]:
    """Report surviving PDFs in print order and count pages in the original file order.

    If a device is unreachable, none of its files can reliably be called missing.
    """
    looks = {path: _look_at_pdf(path) for path in output_paths}
    gone = {path for path, look in looks.items() if look == "gone"}
    if "unknown" in looks.values():
        gone, pages = set(), {}
    else:
        pages = {} if gone else _count_pages(output_paths)
    return tuple(
        CreatedDocument(path=path, kind=kind, pages=pages.get(path))
        for kind, paths in kinds
        for path in paths
        if path not in gone
    )


def _look_at_pdf(path: Path) -> _PdfLook:
    """Whether a saved PDF is still there.

    ``Path.is_file`` can't tell: from Python 3.14 on it also answers False when the disk refuses.
    """

    try:
        return "there" if stat.S_ISREG(path.stat().st_mode) else "gone"
    except (FileNotFoundError, NotADirectoryError):
        return "gone"
    except (OSError, ValueError):
        return "unknown"


def _count_pages(paths: tuple[Path, ...]) -> dict[Path, int]:
    """Count the pages up to the first PDF that can't be read.

    The backup is saved by now, and good without the numbers.
    """

    pages: dict[Path, int] = {}
    with suppress(OSError, ValueError, PdfReadError):
        for path in paths:
            pages[path] = len(PdfReader(path).pages)
    return pages
