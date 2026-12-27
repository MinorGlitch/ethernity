"""How large an update is once it is made, and how many pages it takes. Nothing is written."""

from __future__ import annotations

from collections.abc import Hashable
from dataclasses import dataclass, field, replace
from pathlib import Path

from ethernity.config import AppConfig, apply_render_style, load_app_config
from ethernity.core.execution_control import cancellation_point
from ethernity.crypto import signing
from ethernity.encoding.chunking import chunk_payload
from ethernity.encoding.framing import DOC_ID_LEN, VERSION, Frame, FrameType
from ethernity.extensions.chain import ValidatedChainState
from ethernity.formats.extension_mode import UpdateMode, resolve_update_mode
from ethernity.qr.capacity import choose_frame_chunk_size
from ethernity.render.backend_dispatch import plan_document_summary
from ethernity.render.fallback_labels import AUTH_FALLBACK_LABEL, MAIN_FALLBACK_LABEL
from ethernity.render.recovery_meta import build_recovery_meta
from ethernity.render.service import RenderService
from ethernity.render.types import DocumentOrigin, FallbackSection
from ethernity.tasks.kept_size import KeptSize
from ethernity.workflows.add_files.capacity import require_rebuildable_result
from ethernity.workflows.add_files.errors import AddFilesWorkflowError
from ethernity.workflows.add_files.output_settings import resolve_qr_chunk_size
from ethernity.workflows.add_files.planning import resolve_add_files_state
from ethernity.workflows.add_files.prepare import (
    encrypt_prepared_extension_document,
    prepare_add_files_run,
)
from ethernity.workflows.add_files.request import AddFilesRequest
from ethernity.workflows.recovery.session import RecoverySession
from ethernity.workflows.shared.source_files import source_files_version

_NO_FILE = "unused-update-estimate.pdf"
_NO_ID, _NO_HASH, _NO_SIGNATURE = bytes(DOC_ID_LEN), bytes(32), bytes(64)


@dataclass(frozen=True, slots=True, kw_only=True)
class MadeUpdate:
    """What decides the pages of an update that can be made. It has nothing of its files.

    ``passphrase`` is the one that opens the backup now. New sheets are made from it.
    """

    encrypted_bytes: int
    index: int
    root_doc_hash: bytes
    update_mode: UpdateMode
    passphrase: str = field(repr=False)


@dataclass(frozen=True, slots=True, kw_only=True)
class UpdatePages:
    """The pages of the update and of its guide, and how many codes the update has."""

    update: int
    guide: int
    codes: int


def make_update(
    request: AddFilesRequest, session: RecoverySession, kept: KeptSize | None = None
) -> MadeUpdate:
    """Make the update in memory and tell what came out. Raises what the run would raise.

    With ``kept`` the new files are not read and encrypted again while they, the backup and what
    is asked for are the same. The backup is unlocked with ``session`` each time.
    """

    if kept is None:
        return _make(request, session, None, None)
    files = _version_of_files(request)
    return _made_before(request, session, kept, files) or _make(request, session, kept, files)


def _make(
    request: AddFilesRequest, session: RecoverySession, kept: KeptSize | None, files: Hashable
) -> MadeUpdate:
    prepared = prepare_add_files_run(request, session=session)
    cancellation_point()
    encrypted = encrypt_prepared_extension_document(prepared)
    require_rebuildable_result(prepared, encrypted.built)
    size = len(encrypted.ciphertext)
    chain = prepared.validated_chain
    # Of files that have changed meanwhile, nobody knows which ones were read.
    if kept is not None and _version_of_files(request) == files:
        documents = prepared.chain_document_count, prepared.chain_ciphertext_bytes
        kept.keep(_name_of_update(request, files, chain, documents), size)
    return _made(request, chain, size, prepared.encryption_passphrase)


def _made_before(
    request: AddFilesRequest, session: RecoverySession, kept: KeptSize, files: Hashable
) -> MadeUpdate | None:
    """The same update with the size that was kept. None when it has to be made to tell.

    What can be wrong with the backup, its passphrase or the answer about the newest version is
    looked for as always. Whatever it is, making the update tells it in the right words.
    """

    if kept.is_empty:
        return None
    try:
        found = resolve_add_files_state(
            replace(request, input_paths=(), input_directories=()), session=session
        )
    except (AddFilesWorkflowError, OSError, RuntimeError, ValueError):
        return None
    chain, passphrase = found.validated_chain, found.resolved_passphrase
    if found.blocking_issues or chain is None or not passphrase:
        return None
    documents = found.chain_document_count, found.chain_ciphertext_bytes
    size = kept.size_of(_name_of_update(request, files, chain, documents))
    return None if size is None else _made(request, chain, size, passphrase)


def _made(
    request: AddFilesRequest, chain: ValidatedChainState, size: int, passphrase: str
) -> MadeUpdate:
    return MadeUpdate(
        encrypted_bytes=size,
        index=chain.head_index + 1,
        root_doc_hash=chain.root_doc_hash,
        update_mode=resolve_update_mode(chain.update_mode, request.update_mode),
        passphrase=passphrase,
    )


def _version_of_files(request: AddFilesRequest) -> Hashable:
    """Tell whether the new files are still the same. Looks at each, but reads none."""

    marked = (*request.input_paths, *request.input_directories)
    places = (*marked, *(() if request.base_directory is None else (request.base_directory,)))
    # The names inside the update come from where these lead to.
    return tuple(Path(place).expanduser().resolve() for place in places), source_files_version(
        marked
    )


def _name_of_update(
    request: AddFilesRequest,
    files: Hashable,
    chain: ValidatedChainState,
    documents: tuple[int, int],
) -> Hashable:
    """Everything that decides the size, and whether the update can be made. Nothing secret."""

    return (
        files,
        request.input_paths,
        request.input_directories,
        request.base_directory,
        request.update_mode,
        request.expected_head_doc_hash,
        request.allow_stale_head,
        chain.root_doc_hash,
        chain.head_doc_hash,
        chain.head_index,
        chain.update_mode,
        chain.chunking,
        chain.decoded_chunk_bytes,
        documents,
    )


def update_settings(request: AddFilesRequest) -> AppConfig:
    """The settings that the update is printed with."""

    config = load_app_config(request.config_path, paper_size=request.paper_size)
    config = apply_render_style(config, request.design)
    return replace(
        config, qr_chunk_size=resolve_qr_chunk_size(request.qr_chunk_size, config.qr_chunk_size)
    )


def lay_out_update(made: MadeUpdate, config: AppConfig) -> UpdatePages:
    """Count the pages with samples as long as the real documents."""

    data = b"\xff" * made.encrypted_bytes
    chunk_size = choose_frame_chunk_size(
        made.encrypted_bytes,
        preferred_chunk_size=config.qr_chunk_size,
        doc_id=_NO_ID,
        frame_type=FrameType.MAIN_DOCUMENT,
        qr_config=config.qr_config,
        payload_codec=config.cli_defaults.add_files.qr_payload_codec,
    )
    main = chunk_payload(
        data, doc_id=_NO_ID, frame_type=FrameType.MAIN_DOCUMENT, chunk_size=chunk_size
    )
    sign_pub = signing.derive_public_key(bytes(signing.ED25519_SEED_LEN))
    auth = _frame(
        FrameType.AUTH,
        signing.encode_auth_payload(_NO_HASH, sign_pub=sign_pub, signature=_NO_SIGNATURE),
    )
    origin = DocumentOrigin(
        kind="extension",
        extension_index=made.index,
        update_mode=made.update_mode,
        root_doc_id=made.root_doc_hash[:DOC_ID_LEN].hex(),
    )
    service = RenderService(config)
    codes = [*main, auth]
    # The pages depend on how many codes there are, not on what is in them.
    update = service.qr_inputs(codes, _NO_FILE, qr_payloads=("code",) * len(codes), origin=origin)
    guide = service.recovery_inputs(
        main,
        _NO_FILE,
        recovery_meta=build_recovery_meta(
            passphrase=None,
            quorum_threshold=None,
            quorum_shares=None,
            signing_pub=sign_pub,
            quorum_label="Root Backup Recovery",
        ),
        fallback_sections=[
            FallbackSection(label=AUTH_FALLBACK_LABEL, frame=auth),
            FallbackSection(label=MAIN_FALLBACK_LABEL, frame=_frame(FrameType.MAIN_DOCUMENT, data)),
        ],
        origin=origin,
    )
    cancellation_point()
    return UpdatePages(
        update=plan_document_summary(update).page_count,
        guide=plan_document_summary(guide).page_count,
        codes=len(codes),
    )


def _frame(frame_type: FrameType, data: bytes) -> Frame:
    return Frame(version=VERSION, frame_type=frame_type, doc_id=_NO_ID, index=0, total=1, data=data)


__all__ = ["MadeUpdate", "UpdatePages", "lay_out_update", "make_update", "update_settings"]
