"""Reading an opened backup: its pages, its signatures, its sheets, and every version of it."""

from __future__ import annotations

from collections.abc import Container, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path

from ethernity.app.desk.opening.backup_snapshot import (
    BackupReading,
    BackupSource,
    Change,
    LoadedVersion,
    OpenBackupSnapshot,
    OpenProblem,
    OpenStep,
    Signatures,
    Unlocks,
    VersionState,
    Way,
    exports_in,
    files_to_use,
    scans_in,
    version_name,
)
from ethernity.app.desk.opening.page_layouts import printed_layouts
from ethernity.app.desk.opening.read_files import Began, Expected, FileCodes, PagesRead, codes_in
from ethernity.crypto.age_policy import RecoveryResourceLimitError, recovery_kdf_budget
from ethernity.encoding.framing import Frame, FrameType
from ethernity.extensions.recovery import ImportedRecoveryDocument
from ethernity.formats.document_codec import decode_document
from ethernity.formats.extension_document import ExtensionDocument
from ethernity.formats.extension_mode import UpdateMode
from ethernity.formats.manifest import ManifestFile
from ethernity.jobs.shared import issue_codes
from ethernity.jobs.shared.recovery import frame_inputs
from ethernity.jobs.shared.recovery.keys import AuthValidationError, resolve_auth_payload
from ethernity.jobs.shared.recovery.planning import RecoveryPlan, build_recovery_plan
from ethernity.jobs.shared.recovery.recovery_inputs import (
    CheckedSheet,
    ParsedRecoveryText,
    SheetFault,
    SheetsIn,
    SheetTarget,
    check_sheets,
)
from ethernity.jobs.shared.recovery.session import RecoverySession
from ethernity.jobs.shared.recovery.source_assessment import require_access
from ethernity.jobs.shared.recovery.source_state import LoadedRecoverySource
from ethernity.jobs.shared.requests import RecoveryRequest
from ethernity.jobs.shared.source_files import source_files_version

_WORD_COUNTS = (12, 15, 18, 21, 24)
_FEWEST_WORDS = 10  # With fewer, the passphrase was hardly made by Ethernity.

_CHOOSE_ANOTHER = Way("choose_another", "Choose something else")
_ADD_SCAN = Way("add_files", "Add a better scan")
_ADD_PAGES = Way("add_files", "Add the missing pages")
_TYPE_TEXT = Way("type_text", "Type its text")
_ALLOW_UNSIGNED = Way("allow_unsigned", "Allow unsigned pages")
_CHANGE_PASSPHRASE = Way("change_passphrase", "Change the passphrase")

_NOT_ALLOWED = OpenProblem(
    "SOURCE_NOT_ALLOWED",
    "Ethernity isn't allowed to read this",
    "Allow it in your system, or copy the pages to another folder.",
    (_CHOOSE_ANOTHER,),
)
_GONE = OpenProblem(
    "SOURCE_GONE", "This isn't there any more", "It was moved or deleted.", (_CHOOSE_ANOTHER,)
)
_UNREADABLE = OpenProblem(
    "SOURCE_UNREADABLE",
    "These pages can't be read",
    "The files may be damaged, or not be scans at all.",
    (_CHOOSE_ANOTHER,),  # Whatever is added, the bad file stays among the pages.
)
_NO_CODES = OpenProblem(
    "SOURCE_WITHOUT_CODES",
    "No backup in here",
    "A recovery guide has no codes to scan. Load the pages with codes, or type the guide's text.",
    (_CHOOSE_ANOTHER, _TYPE_TEXT),
)
_ONLY_SHEETS = OpenProblem(
    "SOURCE_ONLY_SHEETS",
    "These are only shards",
    "Load the pages of the backup first, then the shards.",
    (_ADD_PAGES, _CHOOSE_ANOTHER),
)
_TOO_BIG = OpenProblem(
    "SOURCE_TOO_BIG",
    "This is too much to open at once",
    "Unlocking it takes more work than Ethernity allows. "
    "If these are pages of several backups, load only one.",
    (_CHOOSE_ANOTHER,),
)
_TEXT_INVALID = OpenProblem(
    "SOURCE_TEXT_INVALID",
    "This text can't be read",
    "A line is missing or has a typing mistake.",
    (_TYPE_TEXT,),
)
_NOT_SIGNED = OpenProblem(
    "SOURCE_NOT_SIGNED",
    "These pages are not signed",
    "Nobody can tell if they were changed. Allow them only if you trust them.",
    (_ALLOW_UNSIGNED, _ADD_PAGES),
)
_SIGNATURE_WRONG = OpenProblem(
    "SOURCE_SIGNATURE_WRONG",
    "The signature does not belong to these pages",
    "They were changed, or the signature is from another backup.",
    (_ADD_SCAN, _ALLOW_UNSIGNED),
)
_STRAY_SHEET = OpenProblem(
    "SHEET_AMONG_PAGES_WRONG",
    "A shard among these pages doesn't fit",
    "Move it out of the folder, or type the passphrase.",
    (_CHANGE_PASSPHRASE,),
)
_SHEETS_DID_NOT_OPEN = OpenProblem(
    "SHEETS_DID_NOT_OPEN",
    "The shards didn't open the backup",
    "The original backup may be missing from what you loaded.",
    (_ADD_PAGES, _CHANGE_PASSPHRASE),
)


class _Stop(Exception):
    """Ends the reading with a problem for the user."""

    def __init__(self, problem: OpenProblem) -> None:
        super().__init__(problem.code)
        self.problem = problem


@dataclass(frozen=True, slots=True)
class _Pages:
    """The documents of the source, and what is known about each signature."""

    source: LoadedRecoverySource = field(repr=False)
    signatures: dict[bytes, tuple[Signatures, bytes | None]]

    @property
    def worst_signature(self) -> Signatures:
        states = {state for state, _ in self.signatures.values()}
        if "wrong" in states:
            return "wrong"
        return "missing" if "missing" in states else "verified"

    @property
    def any_verified(self) -> bool:
        return any(state == "verified" for state, _ in self.signatures.values())


def read_backup(reading: BackupReading) -> OpenBackupSnapshot:
    """Read the pages, check the sheets and open the backup. Slow, so call it from a worker."""

    form = reading.source.form
    try:
        with recovery_kdf_budget():
            source = reading.source
            with _file_problems():
                require_access(*source.paths, source.signature_text, source.signature_codes)
            pages = _read_pages(reading)
            return _unlock(reading, pages)
    except _Stop as stop:
        return OpenBackupSnapshot(phase="failed", form=form, problem=stop.problem)


@contextmanager
def _file_problems() -> Iterator[None]:
    """Turn what the system says about a file into a problem for the user."""

    try:
        yield
    except PermissionError as error:
        raise _Stop(_NOT_ALLOWED) from error
    except FileNotFoundError as error:
        raise _Stop(_GONE) from error
    except OSError as error:
        raise _Stop(_UNREADABLE) from error


def _read_pages(reading: BackupReading) -> _Pages:
    frames = _scan_pages(reading) if reading.source.takes_files else None
    try:
        loaded = _load_source(reading, frames, allow_unsigned=False)
    except _Stop as stop:
        if frames is not None and not _signature_may_be_wrong(reading.source, stop.problem):
            raise
        # In text, a signature that can't be read stops the reading. The pages may still be good.
        loaded = _load_source(reading, frames, allow_unsigned=True)
        hashes = (document.doc_hash for document in loaded.documents)
        return _Pages(loaded, dict.fromkeys(hashes, ("wrong", None)))
    signatures = {
        document.doc_hash: _signature_of(loaded, document) for document in loaded.documents
    }
    return _Pages(loaded, signatures)


def _signature_may_be_wrong(source: BackupSource, problem: OpenProblem) -> bool:
    """Whether scanned pages that don't open can still be good without their signature."""

    return source.signature_text is not None and problem == _UNREADABLE


def _tell(reading: BackupReading, step: OpenStep) -> None:
    if reading.tell is not None:
        reading.tell(step)


@dataclass(slots=True)
class _PageListener:
    """Hears of each scanned page from the core, and tells the screen what was in it.

    ``unreadable`` is the file that could not be scanned, and ``no_page`` the one that has no codes
    of a backup, or others too.
    """

    reading: BackupReading
    unreadable: Path | None = None
    no_page: Path | None = None

    def started(self, path: Path) -> None:
        _tell(self.reading, Began(path))

    def scanned(self, path: Path, frames: tuple[Frame, ...]) -> None:
        _tell(self.reading, codes_in(path, frames))

    def failed(self, path: Path) -> None:
        self.unreadable = path
        _tell(self.reading, FileCodes(path, fault="not_read"))

    def refused(self, path: Path) -> None:
        self.no_page = path


def _scan_pages(reading: BackupReading) -> tuple[Frame, ...]:
    """Scan the files with the pages, and tell of each. The session keeps what was read."""

    files = tuple(path for path in reading.source.paths if not path.is_dir())
    _tell(reading, Expected(files))
    listener = _PageListener(reading)
    try:
        with _file_problems(), frame_inputs.scan_listener(listener):
            frames = reading.session.source_frames(_request(reading, allow_unsigned=False))
    except frame_inputs.NoQrFramesError:
        among_others = reading.source.paths != (listener.no_page,)
        raise _Stop(_without_codes(listener.no_page if among_others else None)) from None
    except (ValueError, RuntimeError):
        raise _Stop(_unreadable(listener)) from None
    if reading.tell is not None:
        reading.tell(PagesRead(printed_layouts()))
    return frames


def _without_codes(file: Path | None) -> OpenProblem:
    """Say which file it is, when it is one among others."""

    if file is None:
        return _NO_CODES
    return replace(
        _NO_CODES,
        words="One of these files has no codes",
        detail=f"No codes were found in {file.name}. "
        "Open the pages without it, or with a sharper photo of it.",
        ways=(_CHOOSE_ANOTHER,),
    )


def _unreadable(listener: _PageListener) -> OpenProblem:
    """Say which file it is, when it is one that stopped the reading."""

    if listener.unreadable is not None:
        name = listener.unreadable.name
        detail = f"{name} can't be read. It may be damaged, or not be a scan at all."
    elif listener.no_page is not None:
        name = listener.no_page.name
        detail = f"{name} has a code that is not from a backup. Open the pages without it."
    else:
        return _UNREADABLE
    return replace(_UNREADABLE, detail=detail)


def _load_source(
    reading: BackupReading, frames: tuple[Frame, ...] | None, *, allow_unsigned: bool
) -> LoadedRecoverySource:
    """Assemble the documents. ``frames`` are those that were scanned, or None for text."""

    session = reading.unsigned_session if allow_unsigned else reading.session
    try:
        with _file_problems():
            loaded = session.load_source(_request(reading, allow_unsigned=allow_unsigned))
    except RecoveryResourceLimitError:
        raise _Stop(_TOO_BIG) from None
    except (ValueError, RuntimeError):
        problem = (
            _problem_with_text(reading.source) if frames is None else _problem_with_frames(frames)
        )
        raise _Stop(problem) from None
    if not loaded.documents:
        raise _Stop(_problem_with_frames(loaded.frames))
    return loaded


def _signature_of(
    loaded: LoadedRecoverySource, document: ImportedRecoveryDocument
) -> tuple[Signatures, bytes | None]:
    """Check one signature, and return the key that made it."""

    try:
        payload, _ = resolve_auth_payload(
            list(loaded.assembled_root(document.doc_id).source.auth_frames),
            doc_id=document.doc_id,
            doc_hash=document.doc_hash,
            allow_unsigned=False,
            require_auth=True,
        )
    except AuthValidationError as error:
        return ("missing" if error.code == issue_codes.AUTH_PAYLOAD_MISSING else "wrong"), None
    return "verified", payload.sign_pub if payload is not None else None


def _problem_with_text(source: BackupSource) -> OpenProblem:
    """Read the text again, on its own, to say what is wrong when it doesn't open."""

    try:
        with _file_problems():
            frames = _frames_in_text(source)
    except _Stop as stop:
        return stop.problem
    except (ValueError, RuntimeError):
        return _TEXT_INVALID
    return _problem_with_frames(frames)


def _frames_in_text(source: BackupSource) -> Sequence[Frame]:
    if source.form == "text":
        return ParsedRecoveryText.parse(source.text, allow_unsigned=True).require_frames()
    path = str(source.paths[0])
    if source.form == "text_file":
        return frame_inputs.frames_from_fallback(path, allow_invalid_auth=True).frames
    return frame_inputs.frames_from_payloads(path)


def _problem_with_frames(frames: Sequence[Frame]) -> OpenProblem:
    kinds = {frame.frame_type for frame in frames}
    if FrameType.MAIN_DOCUMENT not in kinds:
        return _ONLY_SHEETS if FrameType.KEY_DOCUMENT in kinds else _pages_missing()
    missing = _codes_missing(frames)
    if missing is not None:
        return missing
    found = {frame.doc_id for frame in frames if frame.frame_type == FrameType.MAIN_DOCUMENT}
    signed = {frame.doc_id for frame in frames if frame.frame_type == FrameType.AUTH}
    return _pages_missing() if signed - found else _UNREADABLE


def _codes_missing(frames: Sequence[Frame]) -> OpenProblem | None:
    """The problem when a document has fewer codes than it says. None when all are there."""

    found: dict[bytes, set[int]] = {}
    totals: dict[bytes, int] = {}
    for frame in frames:
        if frame.frame_type == FrameType.MAIN_DOCUMENT:
            found.setdefault(frame.doc_id, set()).add(frame.index)
            totals[frame.doc_id] = frame.total
    have, total = sum(map(len, found.values())), sum(totals.values())
    return _pages_missing(f"{have} of {total} codes found. ") if have < total else None


def _pages_missing(found: str = "") -> OpenProblem:
    return OpenProblem(
        "SOURCE_PAGES_MISSING",
        "Some pages are missing",
        f"{found}The backup needs every page.",
        (_ADD_SCAN, _TYPE_TEXT),
    )


def _request(
    reading: BackupReading, *, allow_unsigned: bool, sheet_files: Sequence[Path] = ()
) -> RecoveryRequest:
    """The same request as the tasks make from the fields that ``OpenBackup.fill`` sets.

    So the session can use for a task what it did for this reading.
    """

    source = reading.source
    text = ParsedRecoveryText.parse(source.text, allow_unsigned=allow_unsigned)
    return RecoveryRequest(
        frames=text.require_frames(),
        recovery_text_file=source.paths[0] if source.form == "text_file" else None,
        payloads_file=source.paths[0] if source.form == "export" else None,
        scan_paths=source.paths if source.takes_files else (),
        auth_text_file=source.signature_text,
        auth_payloads_file=source.signature_codes,
        passphrase=reading.passphrase,
        shard_scan_paths=scans_in(sheet_files),
        shard_payload_files=exports_in(sheet_files),
        allow_unsigned=allow_unsigned,
    )


_UNUSABLE: dict[SheetFault, str] = {
    "not_opened": "This file can't be opened",
    "no_sheet": "No shard in it",
    "not_read": "This shard can't be read",
}


def _read_sheets(reading: BackupReading, pages: _Pages) -> tuple[CheckedSheet, ...]:
    """Check the sheets among the pages and those in files of their own."""

    readable = [SheetsIn(pages.source.sheet_frames)]
    problems = []
    _tell(reading, Expected(reading.sheet_files, as_shards=True))
    for path in reading.sheet_files:
        found = _read_before(reading, path)
        if found is None:
            _tell(reading, Began(path))
            with frame_inputs.scan_store(reading.session.scans):
                found = _sheet_file(path)
            _tell(reading, found)
        if found.fault is None:
            readable.append(SheetsIn(found.frames, path))
        else:
            problems.append(
                CheckedSheet(file=path, words=_UNUSABLE[found.fault], fault=found.fault)
            )
    targets = [SheetTarget(key, signer) for key, (_, signer) in pages.signatures.items()]
    return (*check_sheets(readable, targets), *problems)


def _read_before(reading: BackupReading, path: Path) -> FileCodes | None:
    """What was read of an export, when that went well and the file is still the same.

    A file that could not be read has no version, so it is always tried again. The session keeps
    what was scanned, so a scanned file is asked for each time.
    """

    found = reading.read_before.found_in(path) if exports_in((path,)) else None
    if found is None or found.version != source_files_version((path,)):
        return None
    return found


def _sheet_file(path: Path) -> FileCodes:
    """Read one file that was loaded as a sheet."""

    version = source_files_version((path,))
    try:
        with _file_problems():
            require_access(path)
        frames = (
            frame_inputs.frames_from_payloads(str(path))
            if exports_in((path,))
            else frame_inputs.frames_from_scan([str(path)])
        )
    except _Stop:
        return FileCodes(path, fault="not_opened")
    except frame_inputs.NoQrFramesError:
        return FileCodes(path, fault="no_sheet")
    except (ValueError, RuntimeError):
        return FileCodes(path, fault="not_read")
    return codes_in(path, frames, version=version)


def _unlock(reading: BackupReading, pages: _Pages) -> OpenBackupSnapshot:
    documents = pages.source.documents
    locked = OpenBackupSnapshot(
        phase="locked",
        form=reading.source.form,
        documents=len(documents),
        backup_id=documents[0].doc_id.hex() if len(documents) == 1 else None,
        signatures=pages.worst_signature,
        sheets=_read_sheets(reading, pages),
        by_passphrase=reading.passphrase is not None,
    )
    signature_problem = _SIGNATURE_WRONG if locked.signatures == "wrong" else _NOT_SIGNED
    if not pages.any_verified and not reading.allow_unsigned:
        return replace(locked, problem=signature_problem)
    if reading.passphrase is None:
        if _stray_sheets(locked):
            return replace(locked, problem=_STRAY_SHEET)
        count = locked.sheet_count("passphrase")
        if count is None or not count.complete:
            return locked

    _tell(reading, Unlocks(reading, locked))
    ways = [False] if pages.any_verified else []
    ways += [True] if reading.allow_unsigned else []
    for unsigned in ways:
        try:
            return _open(reading, pages, locked, unsigned=unsigned)
        except AuthValidationError:
            continue  # The original is one of the documents without a good signature.
        except RecoveryResourceLimitError:
            return replace(locked, problem=_TOO_BIG)
        except (ValueError, RuntimeError):
            return replace(locked, problem=_unlock_problem(reading.passphrase))
    return replace(locked, problem=signature_problem)


def _stray_sheets(snapshot: OpenBackupSnapshot) -> bool:
    """Whether a sheet among the pages stops the core.

    With updates, the core passes over sheets of other backups. Without, it does not.
    """

    return any(
        sheet.file is None
        and not sheet.fits
        and sheet.kind != "signing_key"
        and (snapshot.documents == 1 or sheet.kind is None or sheet.belongs_to is not None)
        for sheet in snapshot.sheets
    )


def _unlock_problem(passphrase: str | None) -> OpenProblem:
    if passphrase is None:
        return _SHEETS_DID_NOT_OPEN
    words = len(passphrase.split())
    counted = ""
    if words >= _FEWEST_WORDS and words not in _WORD_COUNTS:
        counts = ", ".join(map(str, _WORD_COUNTS[:-1]))
        counted = f"You typed {words} words. Ethernity makes {counts} or {_WORD_COUNTS[-1]}. "
    return OpenProblem(
        "PASSPHRASE_DID_NOT_OPEN",
        "This didn't open the backup",
        f"{counted}Check the passphrase for a typo or a missing word. "
        "If it is right, the original backup may be missing from what you loaded.",
        (_CHANGE_PASSPHRASE, _ADD_PAGES),
    )


@dataclass(frozen=True, slots=True)
class _Update:
    """What an update says about itself. Only reading a version proves that it is true."""

    index: int
    doc_hash: bytes
    mode: UpdateMode


def _open(
    reading: BackupReading, pages: _Pages, locked: OpenBackupSnapshot, *, unsigned: bool
) -> OpenBackupSnapshot:
    """Decrypt the backup and read every version of it once.

    Reading is what proves that a version can be used. After the first, each takes a moment.
    """

    files, _ = files_to_use(reading.sheet_files, locked.sheets, by_passphrase=locked.by_passphrase)
    session = reading.unsigned_session if unsigned else reading.session
    with _file_problems():
        request = _request(reading, allow_unsigned=unsigned, sheet_files=files)
        plan = build_recovery_plan(session.load(request), request, session=session)

    several = locked.documents > 1
    original = session.recover_chain(replace(plan, extension_index=0 if several else None)).manifest
    updates, foreign = _updates_in(plan)
    # Keep only verified file metadata. The session owns the latest recovered contents.
    read = {0: original.files}
    if not unsigned:
        for index in sorted({update.index for update in updates}):
            result = _read_version(session, plan, index)
            if result is not None:
                read[index] = result
    # The newest comes last, so that the session still has it when a task runs.
    newest_works = not several or _read_version(session, plan, None) is not None
    return replace(
        locked,
        phase="open",
        backup_id=plan.doc_id.hex(),
        unsigned=unsigned,
        sealed=original.sealed,
        update_mode=updates[0].mode if updates else None,
        versions=_versions(plan.doc_hash, updates, read, pages),
        foreign_documents=foreign,
        newest_works=newest_works,
    )


def _read_version(
    session: RecoverySession, plan: RecoveryPlan, index: int | None
) -> tuple[ManifestFile, ...] | None:
    """Return a verified file list, or None when this version can't be used."""

    try:
        return session.recover_chain(replace(plan, extension_index=index)).manifest.files
    except RecoveryResourceLimitError:
        raise
    except ValueError:
        return None


def _updates_in(plan: RecoveryPlan) -> tuple[tuple[_Update, ...], int]:
    """List the updates of this backup, and count the documents that are not part of it."""

    updates, foreign = [], 0
    decoded = plan.decoded_import_session
    for document in plan.import_documents:
        if decoded is None or document.doc_hash == plan.doc_hash:
            continue
        try:
            _, content = decode_document(decoded.plaintext_for(document))
        except ValueError:
            foreign += 1
            continue
        if isinstance(content, ExtensionDocument) and content.header.root_doc_hash == plan.doc_hash:
            header = content.header
            updates.append(_Update(header.index, document.doc_hash, header.update_mode))
        else:
            foreign += 1
    return tuple(sorted(updates, key=lambda update: update.index)), foreign


def _versions(
    original: bytes,
    updates: Sequence[_Update],
    read: dict[int, tuple[ManifestFile, ...]],
    pages: _Pages,
) -> tuple[LoadedVersion, ...]:
    newest = max(read)
    newest_words = (
        "newest that can be used"
        if any(update.index > newest for update in updates)
        else "newest you loaded"
    )
    versions = [_usable_version(0, original, read[0], newest_words if newest == 0 else None)]
    missing: int | None = None
    previous = usable = 0
    # The paths of all usable versions so far. A dict keeps them in the order they came.
    before = _contents(read[0])
    earlier = dict.fromkeys(before)
    for update in updates:
        if update.index > previous + 1:
            versions.append(_gap(previous + 1, update.index - 1))
            missing = missing or previous + 1
        if update.index in read:
            words = newest_words if update.index == newest else None
            after = _contents(read[update.index])
            version = replace(
                _usable_version(update.index, update.doc_hash, read[update.index], words),
                changes=changes_between(before, after),
                compared_with=usable if usable < update.index - 1 else None,
                lacking=lacking_between(earlier, after),
            )
            usable = update.index
            before = after
            earlier |= dict.fromkeys(after)
        else:
            alike = sum(other.index == update.index for other in updates) > 1
            signature, _ = pages.signatures[update.doc_hash]
            version = _unusable_version(update, signature, missing, alike=alike)
            if update.mode is UpdateMode.INCREMENTAL:
                missing = missing or update.index
        versions.append(version)
        previous = update.index
    return tuple(versions)


def _usable_version(
    index: int, doc_hash: bytes, files: Sequence[ManifestFile], newest_words: str | None
) -> LoadedVersion:
    """``newest_words`` are for the newest one that can be used. None for the others."""

    return LoadedVersion(
        index=index,
        name=version_name(index),
        state="usable",
        words=newest_words or "",
        fingerprint=doc_hash.hex(),
        is_newest=newest_words is not None,
        files=tuple((entry.path, entry.size) for entry in files),
    )


def _contents(files: Sequence[ManifestFile]) -> dict[str, bytes]:
    """The SHA-256 of each file by its path, as the pages have it. Nothing is hashed for it."""

    return {entry.path: entry.sha256 for entry in files}


def changes_between(
    before: Mapping[str, bytes], after: Mapping[str, bytes]
) -> tuple[tuple[str, Change], ...]:
    """What is new or changed ``after``. Both have the SHA-256 of each file by its path.

    A file that is only in ``before`` is no change: ``lacking_between`` tells those.
    """

    return tuple(
        (path, "changed" if path in before else "new")
        for path, content in after.items()
        if before.get(path) != content
    )


def lacking_between(earlier: Iterable[str], after: Container[str]) -> tuple[str, ...]:
    """The paths of the versions ``earlier`` that are not among those ``after``.

    Updates must not take a file away. A cumulative one that was made without knowing an update
    before it lacks the files of that all the same, and so do the updates that were made on it.
    Restoring one of them leaves those files out.
    """

    return tuple(path for path in earlier if path not in after)


def _unusable_version(
    update: _Update, signature: Signatures, missing: int | None, *, alike: bool
) -> LoadedVersion:
    state: VersionState = "not_usable"
    words = "can't be used"
    if alike:
        state, words = "two_alike", "two different ones"
    elif signature != "verified":
        state, words = "not_signed", "needs signatures"
    elif update.mode is UpdateMode.INCREMENTAL and missing is not None:
        state, words = "needs_earlier", f"can't be used without {missing:02}"
    return LoadedVersion(
        index=update.index,
        name=version_name(update.index),
        state=state,
        words=words,
        fingerprint=update.doc_hash.hex(),
    )


def _gap(first: int, last: int) -> LoadedVersion:
    name = version_name(first) if first == last else f"updates {first:02} to {last:02}"
    return LoadedVersion(index=first, name=name, state="not_loaded", words="not loaded")


__all__ = ["changes_between", "lacking_between", "read_backup"]
