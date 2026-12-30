"""Which files on the disk can be a printed backup, for the dialogs that ask for one."""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from ethernity.app.desk.file_rows import FileProblem, FileRow, FolderListing, list_folder
from ethernity.app.desk.opening.backup_snapshot import BackupSource
from ethernity.jobs.shared.file_summary import format_count
from ethernity.jobs.shared.issues import TaskIssue
from ethernity.jobs.shared.recovery import frame_inputs
from ethernity.jobs.shared.recovery.source_assessment import require_access

_IMAGES = frozenset({".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tif", ".tiff", ".webp"})
_TEXTS = frozenset({".txt", ".text"})


def describe_backup_files(path: Path) -> str | None:
    """A few words about a file or folder, such as "6 PDFs". Looks at the disk.

    None when there is nothing to say. Only names count, so this never opens a file.
    """

    if not path.is_dir():
        return None if _kind_of(path) else "not a backup"
    rows = list_folder(path).rows
    kinds = Counter(_kind_of(Path(row.key)) for row in rows if not row.folder)
    nouns = (("pdf", "PDF"), ("image", "image"), ("text", "text file"))
    return ", ".join(format_count(kinds[kind], noun) for kind, noun in nouns if kinds[kind]) or None


def mark_backup_files(
    listing: FolderListing, loaded: Collection[Path] = (), *, only_scans: bool = False
) -> FolderListing:
    """The same rows, where a file that can't be a backup can't be chosen, and nothing twice.

    ``loaded`` are the pages of an opened backup. With ``only_scans``, text can't be chosen either:
    it can be a whole backup, but not more pages of one.
    """

    def problem_of(row: FileRow) -> FileProblem | None:
        path = Path(row.key)
        if row.problem is not None or path in loaded:
            return row.problem or "loaded"
        if row.folder:
            return None
        kind = _kind_of(path)
        if kind is None:
            return "not_backup"
        return "not_scan" if only_scans and kind == "text" else None

    rows = tuple(replace(row, problem=problem_of(row)) for row in listing.rows)
    return replace(listing, rows=rows)


def source_from_files(paths: Sequence[Path]) -> BackupSource:
    """What the chosen files are. Reads a text file, to tell typed text from exported codes."""

    if len(paths) != 1 or _kind_of(paths[0]) != "text" or paths[0].is_dir():
        return BackupSource.from_paths(paths)
    try:
        frame_inputs.frames_from_payloads(str(paths[0]))
    except (OSError, ValueError):
        # Reading it as the text of a guide says what is wrong with it, in words for the user.
        return BackupSource("text_file", tuple(paths))
    return BackupSource("export", tuple(paths))


@dataclass(frozen=True, slots=True)
class PagesToAdd:
    """The files and folders that can join an opened backup, and words about those that can't."""

    usable: tuple[Path, ...]
    words: str | None = None


def check_pages(paths: Sequence[Path]) -> PagesToAdd:
    """Scan each on its own, before any is added. Together, one bad file stops all of them."""

    faults = {path: fault for path in paths if (fault := _fault_of_pages(path)) is not None}
    words = None
    if len(faults) == 1:
        [(path, fault)] = faults.items()
        words = f"{path.name} {fault}. It is not added."
    elif faults:
        others = format_count(len(faults) - 1, "other")
        words = f"{next(iter(faults)).name} and {others} can't be used. They are not added."
    return PagesToAdd(tuple(path for path in paths if path not in faults), words)


def _fault_of_pages(path: Path) -> str | None:
    try:
        require_access(path)
        frame_inputs.frames_from_scan([str(path)])
    except OSError:
        return "can't be opened"
    except frame_inputs.NoQrFramesError:
        return "has no codes of a backup in it"
    except (ValueError, RuntimeError):
        return "can't be read"
    return None


def _kind_of(path: Path) -> str | None:
    suffix = path.suffix.lower()
    if suffix in _IMAGES:
        return "image"
    return {".pdf": "pdf"}.get(suffix) or ("text" if suffix in _TEXTS else None)


@dataclass(frozen=True, slots=True, kw_only=True)
class SignatureFile:
    """A file with signatures that were kept apart, as text or as exported codes.

    All are None when no file was chosen. ``issue`` is why the chosen one can't be used.
    """

    text: Path | None = None
    codes: Path | None = None
    issue: TaskIssue | None = None


def signatures_in(paths: Sequence[Path]) -> SignatureFile:
    """Tell how signatures are read from what the user chose. Call it from a worker."""

    if not paths:
        return SignatureFile()
    match source_from_files(paths).form:
        case "text_file":
            return SignatureFile(text=paths[0])
        case "export":
            return SignatureFile(codes=paths[0])
    return SignatureFile(
        issue=TaskIssue(
            code="SIGNATURE_FILE_NOT_TEXT",
            message="Signatures come as a text file. This is something else.",
            section="authentication",
        )
    )


__all__ = [
    "PagesToAdd",
    "SignatureFile",
    "check_pages",
    "describe_backup_files",
    "mark_backup_files",
    "signatures_in",
    "source_from_files",
]
