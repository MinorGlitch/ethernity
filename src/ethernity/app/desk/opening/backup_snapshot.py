"""What is loaded of an opened backup, and what reading it found.

``OpenBackupSnapshot`` has everything the screens show, and which of the four tasks can use the
backup. ``backup_reader`` makes it, and ``open_backup`` keeps it.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal, NamedTuple

from ethernity.app.desk.opening.read_files import ReadFiles, ReadStep
from ethernity.app.desk.opening.sheets import (
    CheckedSheet,
    SheetCount,
    count_sheets,
)
from ethernity.app.desk.shown_text import shown_text
from ethernity.formats.extension_mode import UpdateMode
from ethernity.jobs.rebuild.policy import RebuildSheets
from ethernity.jobs.shared.backup_facts import SheetKind, SheetQuorum
from ethernity.jobs.shared.file_summary import display_path, format_count
from ethernity.jobs.shared.recovery.inputs import RecoveryInputs
from ethernity.jobs.shared.recovery.session import RecoverySession

OpenTask = Literal["restore", "add_files", "replace_recovery_docs", "rebuild"]
SourceForm = Literal["folder", "files", "text", "text_file", "export"]
Phase = Literal["nothing", "reading", "locked", "open", "failed"]
Signatures = Literal["verified", "missing", "wrong"]
NewestAnswer = Literal["said_last", "fingerprint"]
VersionState = Literal[
    "usable", "not_loaded", "needs_earlier", "not_signed", "two_alike", "not_usable"
]

_FILE_FORMS: tuple[SourceForm, ...] = ("folder", "files")

_EXPORT_SUFFIXES = frozenset({".txt", ".text"})


@dataclass(frozen=True, slots=True)
class BackupSource:
    """Where a backup comes from: a folder, files, pasted text, or a file with text or codes.

    ``signature_text`` and ``signature_codes`` are for signatures that were kept apart.
    """

    form: SourceForm
    paths: tuple[Path, ...] = ()
    text: str | None = field(default=None, repr=False)
    signature_text: Path | None = None
    signature_codes: Path | None = None

    @classmethod
    def from_paths(cls, paths: Iterable[Path]) -> BackupSource:
        """A single folder stays a folder. Anything else is a list of files."""

        chosen = tuple(paths)
        if len(chosen) == 1 and chosen[0].is_dir():
            return cls("folder", chosen)
        return cls("files", chosen)

    @property
    def takes_files(self) -> bool:
        return self.form in _FILE_FORMS

    @property
    def name(self) -> str:
        if self.form == "text":
            return "pasted text"
        if len(self.paths) == 1:
            return display_path(self.paths[0])
        return format_count(len(self.paths), "file")

    def recovery_inputs(self) -> RecoveryInputs:
        """Use the same sources for reading the backup and running the chosen job."""
        return RecoveryInputs(
            source_paths=list(self.paths) if self.takes_files else [],
            recovery_text=self.text,
            recovery_text_file=self.paths[0] if self.form == "text_file" else None,
            payloads_file=self.paths[0] if self.form == "export" else None,
            auth_text_file=self.signature_text,
            auth_payloads_file=self.signature_codes,
        )

    def with_files(self, paths: Iterable[Path]) -> BackupSource:
        """The same backup with more pages. Only a folder or files can grow."""

        if not self.takes_files:
            raise ValueError("Pages can't be added to typed or exported text.")
        return replace(self, form="files", paths=tuple(dict.fromkeys((*self.paths, *paths))))


WayKey = Literal[
    "open_files",
    "open_another",
    "choose_another",
    "type_text",
    "add_sheets",
    "add_signing_sheets",
    "add_signing_pages",
    "add_files",
    "type_passphrase",
    "change_passphrase",
    "allow_unsigned",
    "newest_last",
    "load_newer",
    "check_fingerprint",
    "change_answer",
]

# The letter that does the same from anywhere on the desk.
KEYS: dict[WayKey, str] = {
    "open_files": "o",
    "open_another": "o",
    "choose_another": "o",
    "type_text": "t",
    "add_sheets": "a",
    "add_signing_sheets": "a",
    "add_signing_pages": "a",
    "add_files": "a",
    "type_passphrase": "p",
    "change_passphrase": "p",
    "allow_unsigned": "u",
    "newest_last": "n",
    "load_newer": "y",
    "check_fingerprint": "f",
    "change_answer": "n",
}


@dataclass(frozen=True, slots=True)
class Way:
    """An action offered by the opened backup, with the words on its button.

    "add_signing_pages" loads signing-key shards among the pages, where Rebuild needs them.
    "add_signing_sheets" loads them separately.
    """

    key: WayKey
    words: str

    @property
    def letter(self) -> str:
        return KEYS[self.key]


_MORE_PAGES = Way("add_files", "Load more pages")
_RECOVERY_SHEETS = Way("add_sheets", "Load shards")
_SIGNING_SHEETS = Way("add_signing_sheets", "Load signing-key shards")
_SIGNING_PAGES = Way("add_signing_pages", "Load signing-key shards")


@dataclass(frozen=True, slots=True)
class Refusal:
    """Why a task can't use the backup now.

    ``ways`` are what the user can load to change that. A way is only here when it can make the
    reason go away, so there is none when something has to be taken out of the folder.
    """

    words: str
    ways: tuple[Way, ...] = ()


@dataclass(frozen=True, slots=True)
class OpenProblem:
    """Why a backup can't be read or unlocked. It never has a secret in it."""

    code: str
    words: str
    detail: str = ""
    ways: tuple[Way, ...] = ()


# What an update did with a file. The format has none for taking a file away, so a file that a
# version lacks is not a change of it: see ``LoadedVersion.lacking``.
Change = Literal["new", "changed"]


@dataclass(frozen=True, slots=True)
class ChangeWords:
    """What is new or changed, in words such as "2 new"."""

    change: Change
    words: str


def count_changes(changes: Iterable[Change]) -> tuple[ChangeWords, ...]:
    """Say how many files are new, and how many changed. Nothing is said about none."""

    counts = Counter(changes)
    kinds: tuple[Change, ...] = ("new", "changed")
    return tuple(ChangeWords(kind, f"{counts[kind]} {kind}") for kind in kinds if counts[kind])


# How many of the files that a version lacks are named, and in how many cells of the screen at
# most. The others are counted, and a longer path is shortened in its middle.
_NAMED_LACKING = 2
_NAMED_CELLS = 48


class LackingWords(NamedTuple):
    """The files that a version lacks, for a sentence about them.

    ``files`` counts them, such as "2 files of earlier versions". ``names`` are the first of them
    and how many more there are, such as "a.txt, b.txt and 3 more".
    """

    files: str
    names: str


def lacking_words(version: LoadedVersion) -> LackingWords | None:
    """Words for the files of earlier versions that this one lacks. None when it lacks none."""

    lacking = version.lacking
    if not lacking:
        return None
    names = ", ".join(map(_named, lacking[:_NAMED_LACKING]))
    more = f" and {len(lacking) - _NAMED_LACKING} more" if len(lacking) > _NAMED_LACKING else ""
    one = len(lacking) == 1
    files = "1 file of an earlier version" if one else f"{len(lacking)} files of earlier versions"
    return LackingWords(files, f"{names}{more}")


def _named(path: str) -> str:
    return display_path(shown_text(path), max_chars=_NAMED_CELLS)


@dataclass(frozen=True, slots=True, kw_only=True)
class LoadedVersion:
    """The original or an update, or a gap where updates are missing.

    - ``index`` is 0 for the original.
    - ``fingerprint`` is None for a gap.
    - ``words`` say what is special about it, such as "newest you loaded".
    - ``is_newest`` marks the newest that can be used. Loaded ones after it are left out.
    - ``files`` are the paths and sizes of everything in it. Empty unless it is usable.
    - ``changes`` are the paths that are new or changed since the usable version before it.
    - ``compared_with`` is the index of that version, only when other updates lie between the two.
      What those did is among the ``changes`` then.
    - ``lacking`` are the paths that a usable version before it has and this one lacks, whichever
      of them it is. Updates must not take a file away, but one that was made without knowing an
      update before it does not have the files of that, and neither do the updates made on it.
      Restoring this version leaves them out.
    """

    index: int
    name: str
    state: VersionState
    words: str = ""
    fingerprint: str | None = None
    is_newest: bool = False
    files: tuple[tuple[str, int], ...] = field(default=(), repr=False)
    changes: tuple[tuple[str, Change], ...] = field(default=(), repr=False)
    compared_with: int | None = None
    lacking: tuple[str, ...] = field(default=(), repr=False)

    @property
    def change_counts(self) -> tuple[ChangeWords, ...]:
        """How many files are new, and how many changed."""

        return count_changes(change for _, change in self.changes)

    @property
    def lack(self) -> str:
        """How many files of the versions before it this one lacks, such as "1 not in this one"."""

        return f"{len(self.lacking)} not in this one" if self.lacking else ""

    @property
    def since(self) -> str:
        """Words for ``compared_with``, to stand after the counts of the changes."""

        if self.compared_with is None or not self.changes:
            return ""
        return f"since {version_name(self.compared_with) if self.compared_with else 'the original'}"

    @property
    def size(self) -> int:
        return sum(size for _, size in self.files)


@dataclass(frozen=True, slots=True)
class LeftOut:
    """The loaded updates that a restore of the newest usable version does not have, and why."""

    words: str
    detail: str


@dataclass(frozen=True, slots=True, kw_only=True)
class NewestQuestion:
    """The question whether a newer update was ever printed. ``said_last`` is the answer "no"."""

    words: str
    detail: str
    said_last: str


@dataclass(frozen=True, slots=True, kw_only=True)
class OpenBackupSnapshot:
    """What reading a backup found.

    - ``phase`` is "failed" when the pages can't be used, "locked" when they can, and "open" once
      the backup was really decrypted.
    - ``problem`` is what the user has to solve first. A locked backup need not have one.
    - ``backup_id`` is None while it is not known which document is the original.
    - ``signatures`` is the worst of all documents. "missing" and "wrong" are not the same thing.
    - ``unsigned`` is whether it was opened without checking signatures.
    - ``versions`` go from the original to the newest, with the gaps.
    - ``sheets`` are those among the pages (without a file) and those that were loaded.
    - ``by_passphrase`` is whether a passphrase unlocks it. Loaded recovery sheets then wait until
      there are enough of them, and no task gets them.
    - ``newest_works`` is whether everything that is loaded can be used together.
    """

    phase: Literal["locked", "open", "failed"]
    form: SourceForm
    problem: OpenProblem | None = None
    documents: int = 0
    backup_id: str | None = None
    signatures: Signatures = "missing"
    unsigned: bool = False
    sealed: bool | None = None
    update_mode: UpdateMode | None = None
    versions: tuple[LoadedVersion, ...] = ()
    foreign_documents: int = 0
    newest_works: bool = False
    sheets: tuple[CheckedSheet, ...] = ()
    by_passphrase: bool = False

    @property
    def newest(self) -> LoadedVersion | None:
        return next((version for version in self.versions if version.is_newest), None)

    @property
    def next_update(self) -> str | None:
        """The name of the update after the newest one, whether it was ever made or not."""

        return version_name(self.newest.index + 1) if self.newest is not None else None

    @property
    def left_out(self) -> LeftOut | None:
        """The updates after the newest usable version that are loaded, but can't be used."""

        newest = self.newest
        if newest is None:
            return None
        versions = [
            version
            for version in self.versions
            if version.index > newest.index and version.fingerprint is not None
        ]
        if not versions:
            return None
        *first, last = dict.fromkeys(f"{version.index:02}" for version in versions)
        words = (
            f"Updates {', '.join(first)} and {last} are left out"
            if first
            else f"Update {last} is left out"
        )
        faults = (_fault_of(version) for version in versions)
        return LeftOut(words, next((fault.words for fault in faults if fault is not None), ""))

    @property
    def status(self) -> str:
        """A few words for the header."""

        signed = {
            "verified": "signed",
            "missing": "not signed",
            "wrong": "wrong signature",
        }[self.signatures]
        return f"{signed}, {'unlocked' if self.phase == 'open' else 'locked'}"

    @property
    def needs(self) -> str | None:
        """What it takes to unlock the backup. None when it is open or has a problem."""

        if self.phase != "locked" or self.problem is not None:
            return None
        count = self.sheet_count("passphrase")
        if count is None:
            return "Type the passphrase or load shards"
        return count.words

    def version(self, index: int) -> LoadedVersion | None:
        found = (item for item in self.versions if item.index == index and item.fingerprint)
        return next(found, None)

    def sheet_count(self, kind: SheetKind, *, among_pages_only: bool = False) -> SheetCount | None:
        """Count the sheets that belong to the backup, also those that wait beside a passphrase."""

        return count_sheets(_usable_sheets(self.sheets, among_pages_only=among_pages_only), kind)

    def _rebuild_inputs(self, *, by_passphrase: bool) -> list[CheckedSheet]:
        """Only pages and files actually used to unlock the backup reach the job."""
        unlock, _ = files_to_use(
            files_with(self.sheets, "passphrase"), self.sheets, by_passphrase=by_passphrase
        )
        return [sheet for sheet in self.sheets if sheet.file is None or sheet.file in unlock]

    @property
    def rebuild_sheets(self) -> RebuildSheets:
        sheets = self._rebuild_inputs(by_passphrase=self.by_passphrase)
        original = self.versions[0].fingerprint if self.versions else None
        if original is None:
            return RebuildSheets()

        def quorum(document: str, kind: SheetKind) -> SheetQuorum | None:
            count = count_sheets(sheets, kind, belonging_to=document)
            return SheetQuorum(count.needed, count.total) if count else None

        newest = self.newest.fingerprint if self.newest is not None else None
        return RebuildSheets.inherit(original, newest, sealed=bool(self.sealed), quorum=quorum)

    def needs_newest(self, task: OpenTask) -> bool:
        """Whether the task has to know that nothing newer than what is loaded was printed."""

        if task == "replace_recovery_docs":
            return self.documents > 1
        return task in ("add_files", "rebuild")

    def newest_question(self, task: OpenTask) -> NewestQuestion | None:
        """None when the task needs no answer, or while something that is loaded can't be used."""

        newest = self.newest
        if newest is None or not self.newest_works or not self.needs_newest(task):
            return None
        detail = {
            "add_files": (
                f"Then there would be two updates {newest.index + 1:02}. "
                "You can't restore two of them together, only one or the other."
            ),
            "rebuild": "Its files would be missing from the new backup.",
            "replace_recovery_docs": "Load it first, so the new shards are made for all of it.",
        }.get(task, "")
        last = f"{newest.index:02}" if newest.index else "the original"
        return NewestQuestion(
            words=f"Did you ever print an {self.next_update}?",
            detail=detail,
            said_last=f"No, {last} is the last one",
        )

    def why_not(self, task: OpenTask) -> str | None:
        """Why the task can't use this backup now, in words. None when it can."""

        refusal = self.refusal(task)
        return refusal.words if refusal is not None else None

    def refusal(self, task: OpenTask) -> Refusal | None:
        """The same with what helps. Whoever changes a reason changes its ways here too."""

        if self.problem is not None:
            return Refusal(self.problem.words, self.problem.ways)
        if self.phase != "open":
            return Refusal("Unlock it first")
        if task == "restore":
            return None
        if self.unsigned:
            fault = "is wrong" if self.signatures == "wrong" else "is missing"
            return Refusal(f"Its signature {fault}. Only Restore can use it.")
        if not self.newest_works:
            return self._why_not_all()
        if task == "add_files":
            sealed = Refusal("This backup is sealed. It can't be updated.")
            return sealed if self.sealed else None
        if task == "replace_recovery_docs":
            return self._why_no_new_sheets()
        return self._why_no_rebuild()

    def _why_not_all(self) -> Refusal:
        if self.foreign_documents:
            return Refusal("Pages of another backup are among these. Take them out.")
        faults = (_fault_of(version) for version in self.versions)
        found = next((fault for fault in faults if fault is not None), None)
        if found is None:
            return Refusal("These updates don't fit together.")
        return found if self.form in _FILE_FORMS else Refusal(found.words)

    def _why_no_new_sheets(self) -> Refusal | None:
        if not self.sealed:
            return None
        count = self.sheet_count("signing_key")
        if count is None:
            words = "This backup is sealed. New shards need its signing-key shards."
            return Refusal(words, (_SIGNING_SHEETS,))
        if not count.complete:
            return Refusal(f"This backup is sealed. {count.words}.", (_SIGNING_SHEETS,))
        # The core takes every signing-key sheet it finds among the pages.
        if any(
            sheet.file is None and sheet.kind != "passphrase" and not sheet.fits
            for sheet in self.sheets
        ):
            return Refusal(
                "A signing-key shard among these pages doesn't fit. Move it out of the folder."
            )
        return None

    def _why_no_rebuild(self) -> Refusal | None:
        if self.form not in _FILE_FORMS:
            return Refusal("Load the pages as files to rebuild.")
        original = self.versions[0].fingerprint
        sheets = [
            sheet
            for sheet in self._rebuild_inputs(by_passphrase=False)
            if sheet.belongs_to == original
        ]
        if not all(sheet.fits for sheet in sheets):
            return Refusal(
                "Some shards don't belong together. Move the wrong ones out of the folder."
            )
        # Beside a passphrase the core gets no loaded sheets, but still finds those among the pages.
        used = [sheet for sheet in sheets if sheet.file is None or not self.by_passphrase]
        for kind in ("passphrase", "signing_key"):
            count = count_sheets(used, kind)
            if count is not None and not count.complete:
                loaded = count_sheets(sheets, kind)
                if loaded is not None and not loaded.complete:
                    return _too_few_sheets(sheets, loaded)
                return _too_few_sheets(used, count)
        inherited = self.rebuild_sheets
        if inherited.signing_key and inherited.passphrase_is_printed:
            waiting = count_sheets(sheets, "passphrase")
            if waiting is not None:
                return _too_few_sheets(sheets, waiting)
            words = "It has signing-key shards, but none for the passphrase. Load those too."
            return Refusal(words, (_RECOVERY_SHEETS,))
        return None


@dataclass(frozen=True, slots=True)
class BackupReading:
    """What a worker needs to read a backup. Two are equal when they would find the same.

    ``read_before`` is what was read of each file so far, so that no export is read twice for it.
    The sessions keep what was scanned of the other files. ``tell`` is called from the worker with
    every step of what it reads now.
    """

    source: BackupSource
    passphrase: str | None = field(default=None, repr=False)
    sheet_files: tuple[Path, ...] = ()
    allow_unsigned: bool = False
    session: RecoverySession = field(default_factory=RecoverySession, repr=False, compare=False)
    unsigned_session: RecoverySession = field(
        default_factory=RecoverySession, repr=False, compare=False
    )
    read_before: ReadFiles = field(default_factory=ReadFiles, repr=False, compare=False)
    tell: Callable[[OpenStep], None] | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class Unlocks:
    """The pages and the shards were checked, and the backup is being unlocked now.

    ``found`` is the locked backup, with the shards that belong to it. Unlocking can still fail.
    """

    reading: BackupReading = field(repr=False)
    found: OpenBackupSnapshot


# Everything a worker tells while it opens a backup: the files it reads, and then the unlocking.
OpenStep = ReadStep | Unlocks


def scans_in(files: Iterable[Path]) -> tuple[Path, ...]:
    return tuple(path for path in files if path.suffix.lower() not in _EXPORT_SUFFIXES)


def exports_in(files: Iterable[Path]) -> tuple[Path, ...]:
    return tuple(path for path in files if path.suffix.lower() in _EXPORT_SUFFIXES)


def files_with(sheets: Iterable[CheckedSheet], kind: SheetKind) -> frozenset[Path]:
    """The files that hold sheets of this kind, whether they fit or not."""

    return frozenset(
        sheet.file for sheet in sheets if sheet.file is not None and sheet.kind == kind
    )


def files_to_use(
    files: Iterable[Path], sheets: Sequence[CheckedSheet], *, by_passphrase: bool
) -> tuple[tuple[Path, ...], tuple[Path, ...]]:
    """The files with sheets that unlock the backup, and those with signing-key sheets.

    None unlocks it beside a passphrase, because the core takes one or the other, never both. A
    file with a wrong sheet is in neither, because the core stops at the first wrong one. A file
    that was not read yet counts as one that unlocks.
    """

    wrong = {sheet.file for sheet in sheets if not sheet.fits}
    signing = files_with(sheets, "signing_key")
    usable = [path for path in files if path not in wrong]
    return (
        tuple(path for path in usable if path not in signing and not by_passphrase),
        tuple(path for path in usable if path in signing),
    )


def _usable_sheets(
    sheets: Sequence[CheckedSheet], *, among_pages_only: bool = False
) -> tuple[CheckedSheet, ...]:
    """Leave out files that hold a wrong sheet. The core refuses all the others in them too."""

    wrong = {sheet.file for sheet in sheets if sheet.file is not None and not sheet.fits}
    return tuple(
        sheet
        for sheet in sheets
        if sheet.file not in wrong and not (among_pages_only and sheet.file is not None)
    )


def _too_few_sheets(sheets: Iterable[CheckedSheet], count: SheetCount) -> Refusal:
    """All sheets of a kind have to be there, or none of them among the pages."""

    is_recovery = count.kind == "passphrase"
    among_pages = {
        sheet.number for sheet in sheets if sheet.kind == count.kind and sheet.file is None
    }
    those = "the one" if len(among_pages) == 1 else "those"
    if among_pages.issuperset(count.loaded):
        those = "it" if len(among_pages) == 1 else "them"
    else:
        those = f"{those} among the pages"
    found = len(count.loaded)
    noun = "shards" if is_recovery else "signing-key shards"
    or_else = f", or move {those} out of the folder" if among_pages else ""
    return Refusal(
        f"Found {found} of the {count.needed} {noun} needed. Load another{or_else}.",
        (_RECOVERY_SHEETS if is_recovery else _SIGNING_PAGES,),
    )


def _fault_of(version: LoadedVersion) -> Refusal | None:
    """What is wrong with a loaded version and what helps. None when nothing is.

    More pages help only where something is missing. Two alike, for example, stay two.
    """

    name = version.name.capitalize()
    match version.state:
        case "needs_earlier":
            return Refusal(f"{name} {version.words}. Load that one too.", (_MORE_PAGES,))
        case "not_signed":
            return Refusal(f"{name} is not signed. Load its signed pages.", (_MORE_PAGES,))
        case "two_alike":
            return Refusal(f"There are two different updates {version.index:02}. Take one out.")
        case "not_usable":
            return Refusal(f"{name} can't be used. Take it out.")
        case _:
            return None


def version_name(index: int) -> str:
    return f"update {index:02}" if index else "original"


__all__ = [
    "KEYS",
    "BackupReading",
    "BackupSource",
    "Change",
    "ChangeWords",
    "LackingWords",
    "LeftOut",
    "LoadedVersion",
    "NewestAnswer",
    "NewestQuestion",
    "OpenBackupSnapshot",
    "OpenProblem",
    "OpenTask",
    "Phase",
    "Refusal",
    "Signatures",
    "SourceForm",
    "VersionState",
    "Way",
    "WayKey",
    "count_changes",
    "exports_in",
    "files_to_use",
    "files_with",
    "lacking_words",
    "scans_in",
    "version_name",
]
