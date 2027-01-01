"""One-file backup and updates for tests that supply the decrypted bytes themselves."""

from ethernity.crypto.document_identity import doc_hash_from_ciphertext
from ethernity.encoding.framing import Frame
from ethernity.extensions.build import _build_extension_document
from ethernity.formats.document_codec import (
    build_manifest_and_payload,
    encode_backup_document,
    encode_extension_document,
)
from ethernity.formats.extension_constants import CHUNK_ALGORITHM_FASTCDC
from ethernity.formats.extension_document import ExtensionChunkingProfile
from ethernity.formats.manifest import BackupFile
from ethernity.jobs.shared.file_inputs import InputFile
from tests.support import backups

SEED = b"\x33" * 32


def signature(data: bytes, seed: bytes = SEED) -> Frame:
    return backups.auth_frame(doc_hash_from_ciphertext(data), signing_seed=seed)


def root(data: bytes = b"root") -> bytes:
    manifest, payload = build_manifest_and_payload(
        (BackupFile(path="a.txt", data=data, mtime=1),),
        sealed=False,
        signing_seed=SEED,
        input_origin="file",
        input_roots=(),
    )
    return encode_backup_document(payload, manifest)


def update(
    root_hash: bytes, *, index: int = 1, parent: bytes | None = None, data: bytes = b"root!"
) -> bytes:
    built = _build_extension_document(
        index=index,
        parent_doc_hash=parent or root_hash,
        root_doc_hash=root_hash,
        chunking=ExtensionChunkingProfile(CHUNK_ALGORITHM_FASTCDC, 16384, 4096, 65536),
        input_files=(InputFile(source_path=None, relative_path="a.txt", data=data, mtime=2),),
        existing_file_sizes={},
    )
    return encode_extension_document(built.document)
