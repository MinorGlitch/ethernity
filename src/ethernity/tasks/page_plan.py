"""Which PDFs a backup makes and how many pages each has, before anything is encrypted."""

from __future__ import annotations

import hashlib
import os
import secrets
import stat
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory

from ethernity.config import (
    AppConfig,
    apply_render_style,
    load_app_config,
    resolve_config_snapshot_path,
)
from ethernity.core.bounds import (
    MAX_CIPHERTEXT_BYTES,
    MAX_DECOMPRESSED_PAYLOAD_BYTES,
    MAX_MANIFEST_FILES,
)
from ethernity.core.execution_control import cancellation_point
from ethernity.crypto import sharding, signing
from ethernity.crypto.passphrases import DEFAULT_PASSPHRASE_WORDS, normalize_valid_bip39_whitespace
from ethernity.encoding.framing import DOC_ID_LEN, VERSION, Frame, FrameType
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
from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.backup_estimate import BackupEstimate, BackupTooLarge, estimate_backup
from ethernity.tasks.backup_facts import SheetQuorum
from ethernity.tasks.file_scan import (
    InputMeasure,
    InputProblem,
    absolute_path,
    format_size,
    measure_inputs,
)
from ethernity.tasks.file_summary import format_count
from ethernity.tasks.kept_size import KeptSize
from ethernity.tasks.models import DocumentKind, TaskIssue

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
    "sheet": "Recovery sheets",
    "signing_sheet": "Signing-key sheets",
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
class PagePlanRequest:
    """Everything that decides how many pages a backup has.

    ``own_passphrase`` is None for one that is made for the user, with ``passphrase_words`` words.
    """

    estimate: BackupEstimate
    recovery: SheetQuorum | None
    signing_recovery: SheetQuorum | None
    design: str
    paper_size: str
    config_path: Path | None
    passphrase_words: int = DEFAULT_PASSPHRASE_WORDS
    own_passphrase: str | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True, kw_only=True)
class BackupCount:
    """What was found out about one version of a backup.

    - ``key`` tells whether this still belongs to the backup on screen: compare it with
      ``backup_count_key``. It depends on the passphrase, so keep it out of logs and names.
    - ``problem`` is why there are no pages. Nothing is wrong when it is None and nothing marked.
    - ``problem_paths`` are the files to leave out to solve it.
    - ``over_by`` is how many bytes there are too many after packing.
    """

    key: str = field(repr=False)
    measure: InputMeasure | None = None
    estimate: BackupEstimate | None = None
    plan: PagePlan | None = None
    problem: TaskIssue | None = None
    problem_paths: tuple[Path, ...] = ()
    over_by: int | None = None

    @property
    def packed_bytes(self) -> int | None:
        """How large the backup is after packing, also when that is too much. None until known."""

        if self.over_by is not None:
            return self.limit_bytes + self.over_by
        return self.estimate.encrypted_bytes if self.estimate is not None else None

    @property
    def limit_bytes(self) -> int:
        """The most that one backup holds after packing."""

        return MAX_CIPHERTEXT_BYTES


class PagesDoNotFit(ValueError):
    """A document has more on a page than fits. Never carries what was to be printed."""

    def __init__(self, kind: DocumentKind) -> None:
        super().__init__("This document does not fit on its pages.")
        self.kind: DocumentKind = kind


def backup_count_key(state: BackupTaskState) -> str:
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


def documents_to_make(state: BackupTaskState) -> PagePlan:
    """Name the PDFs without counting their pages, which takes no time."""

    facts = state.facts()
    return PagePlan(
        documents=tuple(
            _documents(
                backup=None,
                codes=None,
                guide=None,
                inventory=(None,) if facts.include_inventory else (),
                sheets=facts.recovery,
                signing_sheets=facts.signing_recovery,
                sheet_pages=None,
            )
        ),
        exact=False,
    )


def count_backup(state: BackupTaskState, *, kept: KeptSize | None = None) -> BackupCount:
    """Read the marked files and count the pages of the backup.

    This takes seconds for larger backups: call it from a worker, with a copy of the state. Give
    every count of a screen the same ``kept``, and files that are still the same are read once.
    """

    key = backup_count_key(state)
    request = state.estimate_request()
    if request is None:
        return BackupCount(key=key)
    try:
        config = load_app_config(state.config_path, paper_size=state.paper_size)
    except (OSError, RuntimeError, ValueError):
        return BackupCount(key=key, problem=_SETTINGS_PROBLEM)
    measure = measure_inputs(state.marked)
    problem = _input_problem(state, measure) or _base_dir_problem(state)
    if problem is not None:
        return BackupCount(
            key=key, measure=measure, problem=problem, problem_paths=measure.problem_paths
        )
    try:
        estimate = estimate_backup(request, kept)
    except BackupTooLarge as error:
        over_by = error.size - error.limit
        return BackupCount(
            key=key, measure=measure, problem=_too_large(over_by, error.limit), over_by=over_by
        )
    except (OSError, RuntimeError, ValueError):
        return BackupCount(key=key, measure=measure, problem=_FILES_PROBLEM)
    facts = state.facts()
    try:
        plan = _plan_pages(
            config,
            PagePlanRequest(
                estimate=estimate,
                recovery=facts.recovery,
                signing_recovery=facts.signing_recovery,
                design=state.design,
                paper_size=state.paper_size,
                config_path=state.config_path,
                passphrase_words=state.words_to_make,
                own_passphrase=state.passphrase,
            ),
        )
    except PagesDoNotFit as error:
        problem = _PASSPHRASE_PROBLEM if error.kind == "sheet" else _LAYOUT_PROBLEM
        return BackupCount(key=key, measure=measure, estimate=estimate, problem=problem)
    except UnicodeEncodeError:
        # The passphrase is the only text here that the user typed. The error holds it: drop it.
        return BackupCount(key=key, measure=measure, estimate=estimate, problem=_WORDS_PROBLEM)
    except (OSError, RuntimeError, ValueError):
        return BackupCount(key=key, measure=measure, estimate=estimate, problem=_COUNT_PROBLEM)
    return BackupCount(key=key, measure=measure, estimate=estimate, plan=plan)


def count_example_backup(state: BackupTaskState) -> int | None:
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


def plan_backup_pages(request: PagePlanRequest) -> PagePlan:
    """Lay out sample documents of the right size and count their pages."""

    return _plan_pages(load_app_config(request.config_path, paper_size=request.paper_size), request)


def _plan_pages(config: AppConfig, request: PagePlanRequest) -> PagePlan:
    samples = _Samples(apply_render_style(config, request.design), request)
    sheet_pages = [
        samples.sheet_pages(kind, quorum)
        for kind, quorum in (
            ("sheet", request.recovery),
            ("signing_sheet", request.signing_recovery),
        )
        if quorum is not None
    ]
    guide = samples.guide_pages()
    return PagePlan(
        documents=tuple(
            _documents(
                backup=request.estimate.backup_pages,
                codes=request.estimate.qr_count,
                guide=guide,
                inventory=samples.inventory_pages(),
                sheets=request.recovery,
                signing_sheets=request.signing_recovery,
                sheet_pages=max(sheet_pages, default=None),
            )
        ),
        exact=False,
    )


def _documents(
    *,
    backup: int | None,
    codes: int | None,
    guide: int | None,
    inventory: tuple[int | None, ...],
    sheets: SheetQuorum | None,
    signing_sheets: SheetQuorum | None,
    sheet_pages: int | None,
) -> Iterator[DocumentPages]:
    """Put the PDFs in order. A sheet always has the same number of pages as the next one."""

    yield DocumentPages(kind="backup", pages=backup, codes=codes)
    yield DocumentPages(kind="guide", pages=guide)
    for pages in inventory:
        yield DocumentPages(kind="inventory", pages=pages)
    kinds: tuple[tuple[DocumentKind, SheetQuorum | None], ...] = (
        ("sheet", sheets),
        ("signing_sheet", signing_sheets),
    )
    for kind, quorum in kinds:
        total = quorum.total if quorum is not None else 0
        for number in range(1, total + 1):
            yield DocumentPages(kind=kind, pages=sheet_pages, number=number, total=total)


class _Samples:
    """Documents as long as the real ones, with nothing in them that could open a backup."""

    def __init__(self, config: AppConfig, request: PagePlanRequest) -> None:
        self._config = config
        self._request = request
        self._service = RenderService(config)
        self._signing_pub = signing.derive_public_key(bytes(32))
        self._passphrase = (
            " ".join([_SAMPLE_WORD] * request.passphrase_words)
            if request.own_passphrase is None
            else normalize_valid_bip39_whitespace(request.own_passphrase)
        )

    def guide_pages(self) -> int:
        size = self._request.estimate.encrypted_bytes
        if size is None:
            raise ValueError("the estimate has no size after encryption")
        main = _frame(FrameType.MAIN_DOCUMENT, b"\xff" * size)
        auth = signing.encode_auth_payload(
            _DOC_HASH, sign_pub=self._signing_pub, signature=_SIGNATURE
        )
        recovery = self._request.recovery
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

    def inventory_pages(self) -> tuple[int, ...]:
        """Count the pages of the inventory. Empty when the design makes none."""

        design = resolve_recovery_kit_index_style(self._config)
        if design is None:
            return ()
        rows = build_recovery_kit_index_inventory_rows(
            shard_payloads=self._sheets("sheet", self._request.recovery),
            signing_key_shard_payloads=self._sheets(
                "signing_sheet", self._request.signing_recovery
            ),
            recovery_document_has_passphrase=self._request.recovery is None,
        )
        inputs = self._service.kit_index_inputs(
            _NO_FILE,
            context={"doc_id": _DOC_ID.hex(), "inventory_rows": rows},
            design_name=design,
            qr_page_count=self._request.estimate.backup_pages,
            qr_chunk_count=self._request.estimate.qr_count,
            origin=_ORIGIN,
        )
        return (_pages("inventory", inputs),)

    def sheet_pages(self, kind: DocumentKind, quorum: SheetQuorum) -> int:
        """Lay out the last sheet, which has the longest numbers on it."""

        sheet = self._sheets(kind, quorum)[-1]
        payloads: list[bytes | str] = []
        try:
            frame = _frame(FrameType.KEY_DOCUMENT, sharding.encode_shard_payload(sheet))
            payloads = self._service.build_qr_payloads(
                [frame], codec=self._config.cli_defaults.backup.qr_payload_codec
            )
        except ValueError:
            raise PagesDoNotFit(kind) from None
        if not all(fits_qr_payload(payload, self._config.qr_config) for payload in payloads):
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

    def _sheets(
        self, kind: DocumentKind, quorum: SheetQuorum | None
    ) -> list[sharding.ShardPayload]:
        if quorum is None:
            return []
        signing_key = kind == "signing_sheet"
        size = signing.ED25519_SEED_LEN if signing_key else len(self._passphrase.encode("utf-8"))
        blocks = -(-size // sharding.BLOCK_SIZE)
        return [
            sharding.ShardPayload(
                share_index=number,
                threshold=quorum.required,
                share_count=quorum.total,
                key_type=(
                    sharding.KEY_TYPE_SIGNING_SEED if signing_key else sharding.KEY_TYPE_PASSPHRASE
                ),
                share=b"\xff" * (blocks * sharding.BLOCK_SIZE),
                secret_len=size,
                doc_hash=_DOC_HASH,
                sign_pub=self._signing_pub,
                signature=_SIGNATURE,
                shard_set_id=bytes(sharding.SHARD_SET_ID_LEN),
            )
            for number in range(1, quorum.total + 1)
        ]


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
    message="Your passphrase is too long for a recovery sheet",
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


def _too_large(over_by: int, limit: int) -> TaskIssue:
    return TaskIssue(
        code="BACKUP_TOO_LARGE",
        message=f"{format_size(over_by)} too much. "
        f"One backup holds {format_size(limit)} after packing.",
        section="files",
    )


def _input_problem(state: BackupTaskState, measure: InputMeasure) -> TaskIssue | None:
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


def _kind_of_paths(state: BackupTaskState, paths: tuple[Path, ...]) -> str:
    marked_folders = frozenset(state.input_dirs)
    folders = [path for path in paths if path in marked_folders or os.path.isdir(path)]
    if not folders:
        return "file"
    return "folder" if len(folders) == len(paths) else "marked item"


def _base_dir_problem(state: BackupTaskState) -> TaskIssue | None:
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
    "PagePlanRequest",
    "PagesDoNotFit",
    "backup_count_key",
    "count_backup",
    "count_example_backup",
    "document_rows",
    "documents_to_make",
    "plan_backup_pages",
]
