"""Which PDFs a backup makes and how many pages each has, before anything is encrypted."""

from __future__ import annotations

import hashlib
import os
import secrets
import stat
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from typing import ClassVar

from ethernity.app.desk.file_rows import format_size
from ethernity.app.desk.printing.backup_estimate import (
    BackupEstimate,
    lay_out_codes,
    packed_size,
)
from ethernity.config import AppConfig, resolve_config_snapshot_path
from ethernity.core.bounds import (
    MAX_CIPHERTEXT_BYTES,
    MAX_DECOMPRESSED_PAYLOAD_BYTES,
    MAX_MANIFEST_FILES,
)
from ethernity.core.execution_control import cancellation_point
from ethernity.crypto import sharding, signing
from ethernity.crypto.passphrases import DEFAULT_PASSPHRASE_WORDS, normalize_valid_bip39_whitespace
from ethernity.encoding.framing import DOC_ID_LEN, VERSION, Frame, FrameType
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.backup.service import settled_backup_request
from ethernity.jobs.shared.backup_facts import SheetQuorum
from ethernity.jobs.shared.documents import DocumentKind
from ethernity.jobs.shared.file_scan import (
    InputMeasure,
    InputProblem,
    absolute_path,
    measure_inputs,
)
from ethernity.jobs.shared.file_summary import format_count
from ethernity.jobs.shared.issues import TaskIssue
from ethernity.jobs.shared.kept_size import KeptSize
from ethernity.qr.capacity import fits_qr_payload
from ethernity.render.backend_dispatch import plan_document_summary
from ethernity.render.doc_types import DOC_TYPE_SHARD, DOC_TYPE_SIGNING_KEY_SHARD
from ethernity.render.fallback_labels import AUTH_FALLBACK_LABEL, MAIN_FALLBACK_LABEL
from ethernity.render.recovery_kit_index import (
    build_recovery_kit_index_inventory_rows,
    resolve_recovery_kit_index_style,
)
from ethernity.render.recovery_meta import build_recovery_meta
from ethernity.render.service import RenderService
from ethernity.render.types import DocumentOrigin, FallbackSection, RenderInputs

# How large the files are that the first setup counts pages for.
EXAMPLE_KB = 10

# Makes a key useless outside this process, so it can't be used to try passphrases.
_KEY_SECRET = secrets.token_bytes(32)

_DOC_ID = bytes(DOC_ID_LEN)
_DOC_HASH = bytes(32)
_SIGNATURE = bytes(64)
_ORIGIN = DocumentOrigin(kind="root_backup")
_NO_FILE = "unused-page-plan.pdf"
_SAMPLE_WORD = "abandon"

_ROW_NAMES: dict[DocumentKind, str] = {
    "backup": "Backup",
    "guide": "Recovery guide",
    "inventory": "Inventory",
    "sheet": "Shards",
    "signing_sheet": "Signing-key shards",
    "kit": "Recovery kit",
}


@dataclass(frozen=True, slots=True, kw_only=True)
class DocumentPages:
    """One PDF. ``pages`` is None until they are counted.

    ``number`` and ``total`` say which one of several sheets it is. ``codes`` is how many codes a
    backup has on all its pages together. It is None until they are counted, and for the other
    documents, where no page depends on it.
    """

    kind: DocumentKind
    pages: int | None
    number: int | None = None
    total: int | None = None
    codes: int | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class PagePlan:
    """The PDFs of one run, in the order they are shown and kept.

    ``exact`` is False while the page counts come from the expected size after encryption.
    """

    documents: tuple[DocumentPages, ...]
    exact: bool

    @property
    def pdfs(self) -> int:
        return len(self.documents)

    @property
    def pages(self) -> int | None:
        """All pages together. None while those of any PDF are not counted yet."""

        counted = [document.pages for document in self.documents if document.pages is not None]
        return sum(counted) if len(counted) == len(self.documents) else None


@dataclass(frozen=True, slots=True, kw_only=True)
class DocumentRow:
    """One line of the pile: a PDF, or several of one kind together.

    ``chip`` is the last word of the name when it has to stand out. ``name`` is then without it.
    ``pages`` is None when there is nothing to show, and also while ``counting``.
    """

    kind: DocumentKind
    name: str
    pages: int | None
    counting: bool = False
    chip: str = ""


@dataclass(frozen=True, slots=True, kw_only=True)
class BackupCount:
    """What was found out about one version of a backup.

    - ``key`` tells whether this still belongs to the backup on screen: compare it with
      ``backup_count_key``. It depends on the passphrase, so keep it out of logs and names.
    - ``problem`` is why there are no pages. Nothing is wrong when it is None and nothing marked.
    - ``problem_paths`` are the files to leave out to solve it.
    - ``packed_bytes`` is how large it is after packing, even if it is too large.
    """

    key: str = field(repr=False)
    measure: InputMeasure | None = None
    packed_bytes: int | None = None
    plan: PagePlan | None = None
    problem: TaskIssue | None = None
    problem_paths: tuple[Path, ...] = ()
    limit_bytes: ClassVar[int] = MAX_CIPHERTEXT_BYTES

    @property
    def over_by(self) -> int | None:
        if self.packed_bytes is None or self.packed_bytes <= self.limit_bytes:
            return None
        return self.packed_bytes - self.limit_bytes


class PagesDoNotFit(ValueError):
    """A document has more on a page than fits. Never carries what was to be printed."""

    def __init__(self, kind: DocumentKind) -> None:
        super().__init__("This document does not fit on its pages.")
        self.kind: DocumentKind = kind


def backup_count_key(state: BackupRequest) -> str:
    """Name the version of a backup that decides its pages. Reads nothing from the disk."""

    facts = state.facts()
    parts = (
        state.estimate_request(),
        facts.recovery,
        facts.signing_recovery,
        state.words_to_make,
        state.passphrase,
    )
    return hashlib.blake2b(repr(parts).encode(), key=_KEY_SECRET, digest_size=16).hexdigest()


def documents_to_make(state: BackupRequest) -> PagePlan:
    """Name the PDFs without counting their pages, which takes no time."""

    facts = state.facts()
    return PagePlan(
        documents=(
            *uncounted_documents(facts.include_inventory),
            *sheet_documents(facts.recovery, facts.signing_recovery),
        ),
        exact=False,
    )


def uncounted_documents(inventory: bool) -> tuple[DocumentPages, ...]:
    """The backup and guide, with the inventory when the design supports it."""

    documents = [DocumentPages(kind="backup", pages=None), DocumentPages(kind="guide", pages=None)]
    if inventory:
        documents.append(DocumentPages(kind="inventory", pages=None))
    return tuple(documents)


def count_backup(
    state: BackupRequest, *, measured: InputMeasure | None = None, kept: KeptSize | None = None
) -> BackupCount:
    """Read the marked files and count the pages of the backup.

    Call from a worker with a copy of the state and any early measurement of that same copy.
    Reuse ``kept`` across counts to avoid rereading files that are still the same.
    """

    key = backup_count_key(state)
    request = state.estimate_request()
    if request is None:
        return BackupCount(key=key)
    try:
        config, document_plan = settled_backup_request(request)
    except (OSError, RuntimeError, ValueError):
        return BackupCount(key=key, problem=_SETTINGS_PROBLEM)
    measure = measured if measured is not None else measure_inputs(state.marked)
    problem = _input_problem(state, measure) or _base_dir_problem(state)
    if problem is not None:
        return BackupCount(
            key=key, measure=measure, problem=problem, problem_paths=measure.problem_paths
        )
    try:
        size = packed_size(request, config, document_plan, kept=kept)
        if size > MAX_CIPHERTEXT_BYTES:
            return BackupCount(
                key=key,
                measure=measure,
                packed_bytes=size,
                problem=_too_large(size),
            )
        estimate = lay_out_codes(size, config, _ORIGIN)
    except (OSError, RuntimeError, ValueError):
        return BackupCount(key=key, measure=measure, problem=_FILES_PROBLEM)
    facts = state.facts()
    plan = None
    try:
        plan = PageSamples(
            config,
            recovery=facts.recovery,
            signing_recovery=facts.signing_recovery,
            passphrase_words=state.words_to_make,
            own_passphrase=state.passphrase,
        ).backup(estimate)
    except PagesDoNotFit as error:
        problem = _PASSPHRASE_PROBLEM if error.kind == "sheet" else _LAYOUT_PROBLEM
    except UnicodeEncodeError:
        # The passphrase is the only text here that the user typed. The error holds it: drop it.
        problem = _WORDS_PROBLEM
    except (OSError, RuntimeError, ValueError):
        problem = _COUNT_PROBLEM
    return BackupCount(
        key=key, measure=measure, packed_bytes=estimate.encrypted_bytes, plan=plan, problem=problem
    )


def count_example_backup(state: BackupRequest) -> int | None:
    """Count all the pages that ``EXAMPLE_KB`` of files take, with everything else as in ``state``.

    The files don't get smaller when they are packed, as photos and most documents don't. None when
    the pages can't be counted. Call it from a worker. It only reads the settings: a user who has
    no settings file yet gets none from this.
    """

    try:
        config_path = resolve_config_snapshot_path(state.config_path)
        with TemporaryDirectory() as folder:
            example = Path(folder).resolve() / "example"
            example.write_bytes(Random(EXAMPLE_KB).randbytes(EXAMPLE_KB * 1000))
            files = {"input_paths": [example], "input_dirs": [], "base_dir": None}
            backup = state.model_copy(update={**files, "config_path": config_path})
            plan = count_backup(backup).plan
    except OSError:
        return None
    return None if plan is None else plan.pages


def document_rows(plan: PagePlan, *, counting: bool = False) -> tuple[DocumentRow, ...]:
    """List the documents of a run, with one row for all sheets of the same kind.

    ``counting`` tells whether the pages that are still unknown are being counted.
    """

    pages: dict[DocumentKind, list[int | None]] = {}
    for document in plan.documents:
        pages.setdefault(document.kind, []).append(document.pages)
    rows = []
    for kind, all_pages in pages.items():
        counted = [number for number in all_pages if number is not None]
        known = len(counted) == len(all_pages)
        rows.append(
            DocumentRow(
                kind=kind,
                name=_ROW_NAMES[kind],
                pages=sum(counted) if known else None,
                counting=counting and not known,
            )
        )
    return tuple(rows)


def sheet_documents(
    sheets: SheetQuorum | None,
    signing_sheets: SheetQuorum | None = None,
    *,
    pages: int | None = None,
) -> Iterator[DocumentPages]:
    """List each printed sheet in order, before or after counting its pages."""

    kinds: tuple[tuple[DocumentKind, SheetQuorum | None], ...] = (
        ("sheet", sheets),
        ("signing_sheet", signing_sheets),
    )
    for kind, quorum in kinds:
        total = quorum.total if quorum is not None else 0
        for number in range(1, total + 1):
            yield DocumentPages(kind=kind, pages=pages, number=number, total=total)


class PageSamples:
    """Lay out samples of the right size for a whole backup or just its sheets."""

    def __init__(
        self,
        config: AppConfig,
        *,
        recovery: SheetQuorum | None,
        signing_recovery: SheetQuorum | None = None,
        passphrase_words: int = DEFAULT_PASSPHRASE_WORDS,
        own_passphrase: str | None = None,
    ) -> None:
        self._service = RenderService(config)
        self._signing_pub = signing.derive_public_key(bytes(32))
        self._passphrase = (
            " ".join([_SAMPLE_WORD] * passphrase_words)
            if own_passphrase is None
            else normalize_valid_bip39_whitespace(own_passphrase)
        )
        self._recovery = recovery
        self._signing_recovery = signing_recovery
        self._sheet = self._sample_sheet("sheet", recovery)
        self._signing_sheet = self._sample_sheet("signing_sheet", signing_recovery)

    def backup(self, estimate: BackupEstimate, *, include_sheets: bool = True) -> PagePlan:
        """Check sheet fit even for Rebuild, whose plan omits sheets until the run."""

        pages = self.sheet_pages()
        documents = [
            DocumentPages(kind="backup", pages=estimate.backup_pages, codes=estimate.qr_count),
            DocumentPages(kind="guide", pages=self._guide_pages(estimate.encrypted_bytes)),
        ]
        if (inventory := self._inventory_pages(estimate)) is not None:
            documents.append(DocumentPages(kind="inventory", pages=inventory))
        if include_sheets:
            documents.extend(sheet_documents(self._recovery, self._signing_recovery, pages=pages))
        return PagePlan(documents=tuple(documents), exact=False)

    def sheet_pages(self) -> int | None:
        """Check the last sheet of each kind, which has the longest numbers on it."""

        pages = []
        if self._sheet:
            pages.append(self._sheet_pages("sheet", self._sheet))
        if self._signing_sheet:
            pages.append(self._sheet_pages("signing_sheet", self._signing_sheet))
        return max(pages, default=None)

    def _guide_pages(self, size: int) -> int:
        main = _frame(FrameType.MAIN_DOCUMENT, b"\xff" * size)
        auth = signing.encode_auth_payload(
            _DOC_HASH, sign_pub=self._signing_pub, signature=_SIGNATURE
        )
        recovery = self._recovery
        inputs = self._service.recovery_inputs(
            [main],
            _NO_FILE,
            recovery_meta=build_recovery_meta(
                passphrase=self._passphrase if recovery is None else None,
                quorum_threshold=recovery.required if recovery else None,
                quorum_shares=recovery.total if recovery else None,
                signing_pub=self._signing_pub,
            ),
            fallback_sections=[
                FallbackSection(label=AUTH_FALLBACK_LABEL, frame=_frame(FrameType.AUTH, auth)),
                FallbackSection(label=MAIN_FALLBACK_LABEL, frame=main),
            ],
            origin=_ORIGIN,
        )
        return _pages("guide", inputs)

    def _inventory_pages(self, estimate: BackupEstimate) -> int | None:
        """Only the inventory needs an entry for every printed sheet."""

        design = resolve_recovery_kit_index_style(self._service.config)
        if design is None:
            return None
        rows = build_recovery_kit_index_inventory_rows(
            shard_payloads=_inventory_sheets(self._sheet),
            signing_key_shard_payloads=_inventory_sheets(self._signing_sheet),
            recovery_document_has_passphrase=self._recovery is None,
        )
        inputs = self._service.kit_index_inputs(
            _NO_FILE,
            context={"doc_id": _DOC_ID.hex(), "inventory_rows": rows},
            design_name=design,
            qr_page_count=estimate.backup_pages,
            qr_chunk_count=estimate.qr_count,
            origin=_ORIGIN,
        )
        return _pages("inventory", inputs)

    def _sheet_pages(self, kind: DocumentKind, sheet: sharding.ShardPayload) -> int:
        try:
            frame = _frame(FrameType.KEY_DOCUMENT, sharding.encode_shard_payload(sheet))
            payloads = self._service.build_qr_payloads(
                [frame], codec=self._service.config.cli_defaults.backup.qr_payload_codec
            )
        except ValueError:
            raise PagesDoNotFit(kind) from None
        if not all(
            fits_qr_payload(payload, self._service.config.qr_config) for payload in payloads
        ):
            raise PagesDoNotFit(kind)
        inputs = self._service.shard_inputs(
            frame,
            _NO_FILE,
            shard_index=sheet.share_index,
            shard_total=sheet.share_count,
            shard_threshold=sheet.threshold,
            qr_payloads=payloads,
            doc_type=DOC_TYPE_SHARD if kind == "sheet" else DOC_TYPE_SIGNING_KEY_SHARD,
            origin=_ORIGIN,
        )
        return _pages(kind, inputs)

    def _sample_sheet(
        self, kind: DocumentKind, quorum: SheetQuorum | None
    ) -> sharding.ShardPayload | None:
        if quorum is None:
            return None
        signing_key = kind == "signing_sheet"
        size = signing.ED25519_SEED_LEN if signing_key else len(self._passphrase.encode("utf-8"))
        blocks = -(-size // sharding.BLOCK_SIZE)
        share = b"\xff" * (blocks * sharding.BLOCK_SIZE)
        return sharding.ShardPayload(
            share_index=quorum.total,
            threshold=quorum.required,
            share_count=quorum.total,
            key_type=(
                sharding.KEY_TYPE_SIGNING_SEED if signing_key else sharding.KEY_TYPE_PASSPHRASE
            ),
            share=share,
            secret_len=size,
            doc_hash=_DOC_HASH,
            sign_pub=self._signing_pub,
            signature=_SIGNATURE,
            shard_set_id=bytes(sharding.SHARD_SET_ID_LEN),
        )


def _inventory_sheets(last: sharding.ShardPayload | None) -> list[sharding.ShardPayload]:
    if last is None:
        return []
    return [replace(last, share_index=i) for i in range(1, last.share_count + 1)]


def _frame(frame_type: FrameType, data: bytes) -> Frame:
    return Frame(
        version=VERSION, frame_type=frame_type, doc_id=_DOC_ID, index=0, total=1, data=data
    )


def _pages(kind: DocumentKind, inputs: RenderInputs) -> int:
    cancellation_point()
    try:
        return plan_document_summary(inputs).page_count
    except ValueError:
        pass
    # Raised out here so that it doesn't hold on to an error with the printed text in it.
    raise PagesDoNotFit(kind)


_SETTINGS_PROBLEM = TaskIssue(
    code="SETTINGS_FILE_UNUSABLE", message="Your settings file can't be used", section="settings"
)
_FILES_PROBLEM = TaskIssue(
    code="BACKUP_FILES_UNREADABLE",
    message="These files can't be read for a backup",
    section="files",
)
_PASSPHRASE_PROBLEM = TaskIssue(
    code="BACKUP_PASSPHRASE_TOO_LONG",
    message="Your passphrase is too long for a shard",
    section="recovery",
)
_WORDS_PROBLEM = TaskIssue(
    code="BACKUP_PASSPHRASE_UNUSABLE",
    message="Your passphrase has a character that can't be used",
    section="recovery",
)
_COUNT_PROBLEM = TaskIssue(
    code="BACKUP_PAGES_NOT_COUNTED",
    message="The pages of this backup can't be counted",
    section="print",
)
_LAYOUT_PROBLEM = TaskIssue(
    code="BACKUP_PAGES_DO_NOT_FIT",
    message="This doesn't fit on the pages of this design",
    section="print",
)


def _too_large(size: int) -> TaskIssue:
    over_by = size - MAX_CIPHERTEXT_BYTES
    return TaskIssue(
        code="BACKUP_TOO_LARGE",
        message=f"{format_size(over_by)} too much. "
        f"One backup holds {format_size(MAX_CIPHERTEXT_BYTES)} after packing.",
        section="files",
    )


def _input_problem(state: BackupRequest, measure: InputMeasure) -> TaskIssue | None:
    if measure.problem is None:
        return None
    code, message = _INPUT_PROBLEMS[measure.problem]
    count = len(measure.problem_paths)
    words = message.format(
        what=format_count(count, _kind_of_paths(state, measure.problem_paths)),
        be="is" if count == 1 else "are",
        links=format_count(count, "link"),
    )
    return TaskIssue(code=code, message=words, section="files")


_INPUT_PROBLEMS: dict[InputProblem, tuple[str, str]] = {
    "too_large": (
        "BACKUP_TOO_MANY_BYTES",
        f"The marked files are over {format_size(MAX_DECOMPRESSED_PAYLOAD_BYTES)}, "
        "the most that one backup takes.",
    ),
    "too_many_files": (
        "BACKUP_TOO_MANY_FILES",
        f"More than {MAX_MANIFEST_FILES:,} files are marked, the most that one backup takes.",
    ),
    "missing": ("BACKUP_FILES_GONE", "{what} {be} gone"),
    "link": ("BACKUP_FILES_LINKED", "{links} can't be backed up"),
    "unreadable": ("BACKUP_FILES_LOCKED", "{what} can't be opened"),
    "empty": ("BACKUP_FILES_EMPTY", "There are no files in what you marked"),
}


def _kind_of_paths(state: BackupRequest, paths: tuple[Path, ...]) -> str:
    marked_folders = frozenset(state.input_dirs)
    folders = [path for path in paths if path in marked_folders or os.path.isdir(path)]
    if not folders:
        return "file"
    return "folder" if len(folders) == len(paths) else "marked item"


def _base_dir_problem(state: BackupRequest) -> TaskIssue | None:
    """Check that every marked file has a path below the folder to keep paths from."""

    if state.base_dir is None:
        return None
    base_dir = absolute_path(state.base_dir)
    try:
        mode = os.lstat(base_dir).st_mode
    except (FileNotFoundError, NotADirectoryError):
        return _base_dir_issue("GONE", "is gone")
    except (OSError, ValueError):
        return _base_dir_issue("LOCKED", "can't be opened")
    if stat.S_ISLNK(mode):
        return _base_dir_issue("LINKED", "is a link. Choose the real folder.")
    if not stat.S_ISDIR(mode):
        return _base_dir_issue("GONE", "is gone")
    folder = base_dir.resolve()
    if all(path.expanduser().resolve().is_relative_to(folder) for path in state.marked):
        return None
    return TaskIssue(
        code="BACKUP_OUTSIDE_BASE_DIR",
        message="Some files are outside the folder to keep paths from",
        section="advanced",
    )


def _base_dir_issue(reason: str, words: str) -> TaskIssue:
    return TaskIssue(
        code=f"BACKUP_BASE_DIR_{reason}",
        message=f"The folder to keep paths from {words}",
        section="advanced",
    )


__all__ = [
    "EXAMPLE_KB",
    "BackupCount",
    "DocumentPages",
    "DocumentRow",
    "PagePlan",
    "PageSamples",
    "PagesDoNotFit",
    "backup_count_key",
    "count_backup",
    "count_example_backup",
    "document_rows",
    "documents_to_make",
    "sheet_documents",
    "uncounted_documents",
]
