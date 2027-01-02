"""Recovery input snapshots owned by one editing or execution session."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from ethernity.core.execution_control import cancellation_point
from ethernity.crypto.signing import AuthPayload
from ethernity.encoding.framing import Frame, FrameType
from ethernity.extensions import recovery as chain_recovery
from ethernity.jobs.shared.recovery import frame_inputs, inputs, root_selection
from ethernity.jobs.shared.recovery.models import RecoveryInspection
from ethernity.jobs.shared.recovery.source_state import LoadedRecoveryInputs, LoadedRecoverySource
from ethernity.jobs.shared.source_files import source_files_version
from ethernity.qr.scan import ScanStore


@dataclass(frozen=True)
class _SourceSelection:
    recovery_text: str | None = field(repr=False)
    files: tuple[Path | None, ...]
    allow_unsigned: bool
    files_version: str

    @classmethod
    def capture(cls, request: inputs.RecoveryInputs, allow_unsigned: bool) -> _SourceSelection:
        files = tuple(
            path.expanduser() if path is not None else None for path in request.source_files_by_role
        )
        return cls(request.recovery_text, files, allow_unsigned, source_files_version(files))


@dataclass(frozen=True)
class _ReadFrames:
    """The frames of a source as they were read, before any document is assembled."""

    selection: _SourceSelection
    frames: tuple[Frame, ...]
    label: str | None
    detail: str | None


@dataclass(frozen=True)
class _LoadedSource:
    selection: _SourceSelection
    source: LoadedRecoverySource


@dataclass(frozen=True)
class _ShardSelection:
    payload_files: tuple[Path, ...]
    scans: tuple[Path, ...]
    files_version: str

    @classmethod
    def capture(cls, request: inputs.RecoveryInputs) -> _ShardSelection:
        payloads = tuple(p.expanduser() for p in request.recovery_payload_files)
        scans = tuple(p.expanduser() for p in request.recovery_documents)
        return cls(payloads, scans, source_files_version((*payloads, *scans)))


@dataclass(frozen=True)
class _PreparedInputs:
    loaded: LoadedRecoveryInputs
    passphrase: str | None = field(repr=False)
    inspection: RecoveryInspection


@dataclass(frozen=True)
class _ChainSelection:
    ciphertext: bytes
    doc_id: bytes
    doc_hash: bytes
    passphrase: str = field(repr=False)
    auth_payload: AuthPayload | None
    auth_status: str
    allow_unsigned: bool
    documents: tuple[chain_recovery.ImportedRecoveryDocument, ...]
    extension_index: int | None
    extension_doc_hash: str | None
    expected_head_doc_hash: str | None

    @classmethod
    def capture(cls, plan: chain_recovery.ChainRecoveryInputs) -> _ChainSelection:
        return cls(
            plan.ciphertext,
            plan.doc_id,
            plan.doc_hash,
            plan.passphrase,
            plan.auth_payload,
            plan.auth_status,
            plan.allow_unsigned,
            plan.import_documents,
            plan.extension_index,
            plan.extension_doc_hash,
            plan.expected_head_doc_hash,
        )


@dataclass
class RecoverySession:
    """Retain input work across compatible tasks without a process-wide cache.

    Source changes replace the snapshot. Output settings and credentials do not
    change carrier decoding; their own checks run after loading this snapshot.

    ``scans`` keeps what was scanned of single files, for whoever reads some of them again with
    others. Without one, the default, every file is scanned each time that a snapshot is loaded.
    """

    scans: ScanStore | None = field(default=None, repr=False, compare=False, kw_only=True)

    _frames: _ReadFrames | None = field(default=None, repr=False)
    _loaded: _LoadedSource | None = field(default=None, repr=False)
    _shards: tuple[_ShardSelection, LoadedRecoveryInputs] | None = field(default=None, repr=False)
    _prepared: _PreparedInputs | None = field(default=None, repr=False)
    _recovered: tuple[_ChainSelection, chain_recovery.ChainRecoveryResult] | None = field(
        default=None, repr=False
    )

    def source_frames(
        self, request: inputs.RecoveryInputs, *, allow_unsigned: bool = False
    ) -> tuple[Frame, ...]:
        """Read the frames of the source once, sheets included.

        ``load_source`` assembles the documents from the same frames. They stay here when it
        can't, so nobody has to read the source again to find out why.
        """
        cancellation_point()
        return self._read_frames(request, _SourceSelection.capture(request, allow_unsigned)).frames

    def _read_frames(
        self, request: inputs.RecoveryInputs, selection: _SourceSelection
    ) -> _ReadFrames:
        previous = self._frames
        if previous is not None and previous.selection == selection:
            return previous
        with frame_inputs.scan_store(self.scans):
            frames, label, detail = inputs.load_recovery_frames(
                request,
                allow_unsigned=selection.allow_unsigned,
                include_recovery_sheets=True,
            )
        cancellation_point()
        self._frames = _ReadFrames(selection, tuple(frames), label, detail)
        return self._frames

    def load_source(
        self, request: inputs.RecoveryInputs, *, allow_unsigned: bool = False
    ) -> LoadedRecoverySource:
        cancellation_point()
        if request.auth_text_file is not None and request.auth_payloads_file is not None:
            raise ValueError("use either --auth-fallback-file or --auth-payloads-file, not both")
        selection = _SourceSelection.capture(request, allow_unsigned)
        previous = self._loaded
        if previous is not None and previous.selection == selection:
            return previous.source
        self._prepared = None
        self._recovered = None
        read = self._read_frames(request, selection)
        auth = inputs.load_extra_auth_frames(request, allow_unsigned=allow_unsigned)
        recovery_frames = [
            frame for frame in read.frames if frame.frame_type != FrameType.KEY_DOCUMENT
        ]
        documents = root_selection.import_recovery_documents(
            recovery_frames, auth, source_label=read.detail or read.label or "content import"
        )
        cancellation_point()
        if _SourceSelection.capture(request, allow_unsigned) != selection:
            raise ValueError("Backup sources changed while they were being read. Load them again.")
        source = LoadedRecoverySource(read.frames, tuple(auth), documents, read.label, read.detail)
        self._loaded = _LoadedSource(selection, source)
        self._shards = None
        self._prepared = None
        self._recovered = None
        return source

    def load(
        self, request: inputs.RecoveryInputs, *, allow_unsigned: bool = False
    ) -> LoadedRecoveryInputs:
        source = self.load_source(request, allow_unsigned=allow_unsigned)
        selection = _ShardSelection.capture(request)
        previous = self._shards
        if previous is not None and previous[0] == selection and previous[1].source == source:
            return previous[1]
        with frame_inputs.scan_store(self.scans):
            shards = inputs.load_shard_frames(selection.payload_files, selection.scans)
        cancellation_point()
        if _ShardSelection.capture(request) != selection:
            raise ValueError("Shards changed while they were being read. Load them again.")
        loaded = LoadedRecoveryInputs(source, tuple(shards))
        self._shards = (selection, loaded)
        return loaded

    def prepared(
        self,
        loaded: LoadedRecoveryInputs,
        request: inputs.RecoveryInputs,
        *,
        strict: bool,
        allow_unsigned: bool,
    ) -> RecoveryInspection | None:
        cancellation_point()
        previous = self._prepared
        if previous is None or (
            previous.loaded != loaded
            or previous.passphrase != request.passphrase
            or previous.inspection.allow_unsigned != allow_unsigned
        ):
            self._recovered = None
            return None
        result = previous.inspection
        # Failed best-effort inspections are not substitutes for strict validation.
        if strict and (result.blocking_issues or not result.unlock.satisfied):
            return None
        return result

    def remember_preparation(
        self,
        loaded: LoadedRecoveryInputs,
        request: inputs.RecoveryInputs,
        result: RecoveryInspection,
    ) -> None:
        cancellation_point()
        self._prepared = _PreparedInputs(loaded, request.passphrase, result)

    def authenticated_document(
        self, source: LoadedRecoverySource, doc_hash: bytes, *, allow_unsigned: bool
    ) -> RecoveryInspection | None:
        previous = self._prepared
        if (
            previous is not None
            and previous.loaded.source == source
            and previous.inspection.allow_unsigned == allow_unsigned
            and previous.inspection.doc_hash == doc_hash
            and previous.inspection.auth_status == "verified"
            and previous.inspection.auth_payload is not None
        ):
            return previous.inspection
        return None

    def recover_chain(
        self, plan: chain_recovery.ChainRecoveryInputs, *, debug: bool = False
    ) -> chain_recovery.ChainRecoveryResult:
        """Reuse a completed replay only for the same verified inputs and selected head."""
        cancellation_point()
        selection = _ChainSelection.capture(plan)
        previous = self._recovered
        if not debug and previous is not None and previous[0] == selection:
            return previous[1]
        self._recovered = None
        result = chain_recovery.recover_chain_entries(plan, debug=debug)
        cancellation_point()
        self._recovered = (selection, result)
        return result
