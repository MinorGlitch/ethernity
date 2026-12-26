from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal, Protocol, runtime_checkable

from ethernity.crypto.sharding import KEY_TYPE_PASSPHRASE, KEY_TYPE_SIGNING_SEED, ShardPayload
from ethernity.encoding.framing import Frame, FrameType
from ethernity.tasks.file_summary import format_count
from ethernity.workflows.recovery.frame_inputs import frames_from_fallback_text
from ethernity.workflows.recovery.keys import DecodedShard, validate_decoded_shards

__all__ = [
    "CheckedSheet",
    "SheetCount",
    "SheetFault",
    "SheetKind",
    "SheetTarget",
    "SheetsIn",
    "check_sheets",
    "count_sheets",
    "RecoverySourceInputs",
    "UnlockInputs",
    "has_recovery_source",
    "has_unlock_inputs",
    "detected_unlock_summary",
    "ParsedRecoveryText",
]


class RecoverySourceInputs(Protocol):
    @property
    def source_paths(self) -> Sequence[Path]: ...

    @property
    def recovery_text(self) -> str | None: ...

    @property
    def recovery_text_file(self) -> Path | None: ...

    @property
    def payloads_file(self) -> Path | None: ...


class UnlockInputs(Protocol):
    @property
    def passphrase(self) -> str | None: ...

    @property
    def recovery_documents(self) -> Sequence[Path]: ...

    @property
    def recovery_payload_files(self) -> Sequence[Path]: ...


class _DetectedUnlock(Protocol):
    @property
    def unlock_ready(self) -> bool: ...

    @property
    def unlock_summary(self) -> str: ...


@runtime_checkable
class _AssessedUnlockInputs(Protocol):
    def current_source_assessment(self) -> _DetectedUnlock | None: ...


def detected_unlock_summary(inputs: UnlockInputs) -> str | None:
    """Describe validated sheets decoded from the current source collection."""

    if isinstance(inputs, _AssessedUnlockInputs):
        assessment = inputs.current_source_assessment()
        if assessment is not None and assessment.unlock_ready:
            return assessment.unlock_summary
    return None


def has_unlock_inputs(inputs: UnlockInputs) -> bool:
    return bool(
        inputs.passphrase
        or inputs.recovery_documents
        or inputs.recovery_payload_files
        or detected_unlock_summary(inputs)
    )


def has_recovery_source(inputs: RecoverySourceInputs) -> bool:
    return bool(
        inputs.source_paths
        or inputs.recovery_text
        or inputs.recovery_text_file
        or inputs.payloads_file
    )


@dataclass(frozen=True)
class ParsedRecoveryText:
    text: str | None = field(repr=False)
    allow_unsigned: bool
    frames: tuple[Frame, ...] = field(default=(), repr=False)
    error: str | None = None

    @classmethod
    def parse(cls, text: str | None, *, allow_unsigned: bool = False) -> ParsedRecoveryText:
        if not text:
            return cls(text, allow_unsigned)
        try:
            result = frames_from_fallback_text(text, allow_invalid_auth=allow_unsigned)
        except ValueError as exc:
            return cls(text, allow_unsigned, error=str(exc))
        return cls(text, allow_unsigned, frames=tuple(result.frames))

    def require_frames(self) -> tuple[Frame, ...]:
        if self.error is not None:
            raise ValueError(self.error)
        return self.frames


SheetKind = Literal["passphrase", "signing_key"]
_KEY_TYPES: dict[SheetKind, str] = {
    "passphrase": KEY_TYPE_PASSPHRASE,
    "signing_key": KEY_TYPE_SIGNING_SEED,
}
_SHEET_NAMES: dict[SheetKind, str] = {
    "passphrase": "sheet",
    "signing_key": "signing-key sheet",
}
# What the screen of an opened backup calls them, as their papers do.
_SHARD_NAMES: dict[SheetKind, str] = {
    "passphrase": "shard",
    "signing_key": "signing-key shard",
}
# Why a sheet is not used.
SheetFault = Literal[
    "another_backup", "another_set", "not_verified", "not_opened", "no_sheet", "not_read"
]


@dataclass(frozen=True, slots=True)
class SheetsIn:
    """The codes read from one file with recovery sheets. ``file`` is None for the backup itself."""

    frames: tuple[Frame, ...] = field(repr=False)
    file: Path | None = None


@dataclass(frozen=True, slots=True)
class SheetTarget:
    """A document that sheets can belong to. ``signer`` is None when its signature is not good."""

    doc_hash: bytes
    signer: bytes | None


@dataclass(frozen=True, slots=True, kw_only=True)
class CheckedSheet:
    """One recovery sheet, and whether it belongs to the opened backup.

    - ``file`` is where it came from. None when it was among the pages of the backup.
    - ``kind``, ``number`` and ``total`` are None when it can't be read.
    - ``words`` name it, and say what is wrong when it does not fit: "Shard 1 of another backup".
    - ``fault`` says the same for code that asks. None when it fits.
    - ``belongs_to`` is the fingerprint of the document it was made for, when that one is loaded.
    - ``backup_id`` is the id that its code gives for that document, loaded or not.
    """

    file: Path | None
    kind: SheetKind | None = None
    number: int | None = None
    needed: int | None = None
    total: int | None = None
    fits: bool = False
    words: str
    belongs_to: str | None = None
    fault: SheetFault | None = None
    backup_id: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class SheetCount:
    """How many different sheets of one kind there are, and how many it takes.

    ``belongs_to`` is the fingerprint of the document they were made for.
    """

    kind: SheetKind
    loaded: tuple[int, ...]
    needed: int
    total: int
    belongs_to: str

    @property
    def missing(self) -> int:
        return max(0, self.needed - len(self.loaded))

    @property
    def complete(self) -> bool:
        return self.missing == 0

    @property
    def others(self) -> tuple[int, ...]:
        """The numbers of the sheets that are not loaded."""

        return tuple(number for number in range(1, self.total + 1) if number not in self.loaded)

    @property
    def words(self) -> str:
        return self._words_with(_SHEET_NAMES[self.kind])

    @property
    def shard_words(self) -> str:
        """The same for the screen of an opened backup."""

        return self._words_with(_SHARD_NAMES[self.kind])

    def _words_with(self, name: str) -> str:
        if self.complete:
            return f"{len(self.loaded)} of {format_count(self.needed, name)} needed"
        *first, last = map(str, self.others)
        joined = "and" if self.missing == len(self.others) else "or"
        numbers = f"{', '.join(first)} {joined} {last}" if first else last
        return f"{self.missing} more {name if self.missing == 1 else name + 's'} needed: {numbers}"


def check_sheets(
    files: Sequence[SheetsIn], targets: Sequence[SheetTarget]
) -> tuple[CheckedSheet, ...]:
    """Check every sheet on its own, and then those of one document together.

    The core stops at the first wrong sheet and refuses all of them. This names the wrong one, so
    the others can still be used. Of sheets from different sets, those of the fullest set fit.
    """

    read = [_read_sheet(frame, item.file, targets) for item in files for frame in item.frames]
    sheets = [sheet for sheet in read if sheet is not None]
    empty = [
        CheckedSheet(file=item.file, words="No shard in it", fault="no_sheet")
        for item in files
        if item.file is not None and not any(map(_is_sheet, item.frames))
    ]
    apart = _outside_the_fullest_set(sheets)
    return (
        *(
            _of_another_set(checked) if place in apart else checked
            for place, (checked, _) in enumerate(sheets)
        ),
        *empty,
    )


def _of_another_set(sheet: CheckedSheet) -> CheckedSheet:
    words = f"{_sheet_name(sheet)} of another set"
    return replace(sheet, fits=False, words=words, fault="another_set")


def count_sheets(
    sheets: Sequence[CheckedSheet], kind: SheetKind, *, belonging_to: str | None = None
) -> SheetCount | None:
    """Count the sheets that fit. None when there are none.

    An original and its updates can each have sheets. Without ``belonging_to`` this counts those of
    the document that has most of what it needs.
    """

    counts = []
    for document in dict.fromkeys(sheet.belongs_to for sheet in sheets):
        if document is None or belonging_to not in (None, document):
            continue
        fitting = [
            sheet
            for sheet in sheets
            if sheet.fits and sheet.kind == kind and sheet.belongs_to == document
        ]
        if not fitting:
            continue
        numbers = {sheet.number for sheet in fitting if sheet.number is not None}
        first = fitting[0]
        counts.append(
            SheetCount(
                kind=kind,
                loaded=tuple(sorted(numbers)),
                needed=first.needed or 0,
                total=first.total or 0,
                belongs_to=document,
            )
        )
    return min(counts, key=lambda count: count.missing, default=None)


_Decoded = tuple[CheckedSheet, DecodedShard | None]


def _is_sheet(frame: Frame) -> bool:
    return frame.frame_type == FrameType.KEY_DOCUMENT


def _read_sheet(frame: Frame, file: Path | None, targets: Sequence[SheetTarget]) -> _Decoded | None:
    if not _is_sheet(frame):
        return None
    backup_id = frame.doc_id.hex()
    try:
        decoded = DecodedShard.decode(frame)
    except ValueError:
        words = "This shard can't be read"
        return CheckedSheet(file=file, words=words, fault="not_read", backup_id=backup_id), None

    payload = decoded.payload
    sheet = CheckedSheet(
        file=file,
        kind=_kind_of(payload),
        number=payload.share_index,
        needed=payload.threshold,
        total=payload.share_count,
        words="",
        backup_id=backup_id,
    )
    name = _sheet_name(sheet)
    target = next((item for item in targets if item.doc_hash == payload.doc_hash), None)
    if target is None:
        return replace(sheet, words=f"{name} of another backup", fault="another_backup"), None
    sheet = replace(sheet, belongs_to=target.doc_hash.hex())
    if not _go_together((decoded,), target):
        return replace(sheet, words=f"{name} can't be verified", fault="not_verified"), None
    return replace(sheet, fits=True, words=f"{name} of {payload.share_count}"), decoded


def _outside_the_fullest_set(sheets: Sequence[_Decoded]) -> set[int]:
    """The places of the sheets that belong to the backup, but not to the set that is used."""

    groups: dict[tuple[bytes, str], list[list[tuple[int, DecodedShard]]]] = {}
    for place, (_, decoded) in enumerate(sheets):
        if decoded is None:
            continue
        payload = decoded.payload
        target = SheetTarget(payload.doc_hash, payload.sign_pub)
        sets = groups.setdefault((payload.doc_hash, payload.key_type), [])
        for known in sets:
            if _go_together((*(item for _, item in known), decoded), target):
                known.append((place, decoded))
                break
        else:
            sets.append([(place, decoded)])

    apart: set[int] = set()
    for sets in groups.values():
        fullest = max(sets, key=_fullness)
        apart.update(place for known in sets if known is not fullest for place, _ in known)
    return apart


def _fullness(sheets: Sequence[tuple[int, DecodedShard]]) -> tuple[bool, int]:
    numbers = {decoded.payload.share_index for _, decoded in sheets}
    return len(numbers) >= sheets[0][1].payload.threshold, len(numbers)


def _go_together(sheets: Sequence[DecodedShard], target: SheetTarget) -> bool:
    kind = _kind_of(sheets[0].payload)
    try:
        validate_decoded_shards(
            sheets,
            expected_doc_id=sheets[0].frame.doc_id,
            expected_doc_hash=target.doc_hash,
            expected_sign_pub=target.signer,
            key_type=_KEY_TYPES[kind],
            secret_label=_SHEET_NAMES[kind],
            require_quorum=False,
        )
    except ValueError:
        return False
    return True


def _kind_of(payload: ShardPayload) -> SheetKind:
    return "signing_key" if payload.key_type == KEY_TYPE_SIGNING_SEED else "passphrase"


def _sheet_name(sheet: CheckedSheet) -> str:
    name = _SHARD_NAMES[sheet.kind or "passphrase"]
    return f"{name[0].upper()}{name[1:]} {sheet.number}"
