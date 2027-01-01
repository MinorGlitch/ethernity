# Copyright (C) 2026 Alex Stoyanov
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License along with this program.
# If not, see <https://www.gnu.org/licenses/>.

import hashlib
from dataclasses import replace

import pytest

import ethernity.extensions as extension_api
from ethernity.core.bounds import MAX_MANIFEST_FILES
from ethernity.crypto.signing import (
    AuthPayload,
    derive_public_key,
    generate_signing_keypair,
    sign_auth,
)
from ethernity.extensions import (
    AuthenticatedExtensionChainLink,
    ExtensionReplayError,
    replay_authenticated_chain,
)
from ethernity.extensions.chain import (
    _replay_extension_candidate,
)
from ethernity.formats.document_codec import build_manifest_and_payload
from ethernity.formats.extension_constants import CHUNK_CODEC_RAW
from ethernity.formats.extension_document import (
    ExtensionChunkRecord,
    ExtensionChunkRef,
    ExtensionDocument,
    ExtensionFile,
    build_extension_header,
)
from ethernity.formats.manifest import BackupFile, BackupManifest, ManifestFile
from tests.support.backups import CHUNKING

ROOT_DOC_HASH = b"\x10" * 32
EXT1_DOC_HASH = b"\x20" * 32
EXT2_DOC_HASH = b"\x30" * 32
SIGNING_SEED = b"\x40" * 32


def _auth_payload(doc_hash: bytes, *, signing_seed: bytes = SIGNING_SEED) -> AuthPayload:
    sign_pub = derive_public_key(signing_seed)
    return AuthPayload(
        version=1,
        doc_hash=doc_hash,
        sign_pub=sign_pub,
        signature=sign_auth(doc_hash, sign_pub=sign_pub, sign_priv=signing_seed),
    )


def _file(path: str, *parts: bytes, mtime: int | None = None) -> ExtensionFile:
    """The recipe references all parts, even when some came from earlier documents."""
    data = b"".join(parts)
    return ExtensionFile(
        path=path,
        size=len(data),
        sha256=hashlib.sha256(data).digest(),
        mtime=mtime,
        chunk_refs=tuple(
            ExtensionChunkRef(hashlib.sha256(part).digest(), len(part)) for part in parts
        ),
    )


def _update(
    *files: ExtensionFile, inline: tuple[bytes, ...] = (), index: int = 1
) -> ExtensionDocument:
    chunks = [
        ExtensionChunkRecord(
            chunk_id=hashlib.sha256(data).digest(),
            codec=CHUNK_CODEC_RAW,
            raw_len=len(data),
            data=data,
        )
        for data in inline
    ]
    header = build_extension_header(
        index=index,
        parent_doc_hash=ROOT_DOC_HASH if index == 1 else EXT1_DOC_HASH,
        root_doc_hash=ROOT_DOC_HASH,
        chunking=CHUNKING,
        created_at=index + 1,
    )
    return ExtensionDocument(header, files, tuple(sorted(chunks, key=lambda item: item.chunk_id)))


def _replay(root: tuple[BackupManifest, bytes], *updates: ExtensionDocument):
    """Sign both links independently of their parent and index claims."""
    public = derive_public_key(SIGNING_SEED)
    links = tuple(
        AuthenticatedExtensionChainLink(
            doc_hash=digest,
            document=update,
            auth_payload=_auth_payload(digest),
            expected_sign_pub=public,
        )
        for update, digest in zip(
            updates, (EXT1_DOC_HASH, EXT2_DOC_HASH)[: len(updates)], strict=True
        )
    )
    return replay_authenticated_chain(
        *root,
        root_doc_hash=ROOT_DOC_HASH,
        root_auth_payload=_auth_payload(ROOT_DOC_HASH),
        expected_sign_pub=public,
        extensions=links,
        root_chunking=CHUNKING,
    )


@pytest.fixture
def root():
    return build_manifest_and_payload(
        (BackupFile("alpha.txt", b"alpha", 1),),
        signing_seed=SIGNING_SEED,
        created_at=1.0,
    )


def _directory(*files: BackupFile):
    return build_manifest_and_payload(
        files,
        signing_seed=SIGNING_SEED,
        created_at=1.0,
        input_origin="directory",
        input_roots=("docs",),
    )


def test_root_replay_rejects_file_ancestor_paths_without_encoding(root) -> None:
    manifest, payload = root
    child = ManifestFile("alpha.txt/b", 0, hashlib.sha256(b"").digest(), 1)
    invalid = replace(manifest, files=(*manifest.files, child))
    with pytest.raises(ValueError, match="ancestor of file"):
        _replay((invalid, payload))


def test_replay_rejects_ancestor_conflicts_with_retained_paths(subtests) -> None:
    for root_path, new_path in (
        ("a", "a/b"),
        ("a/b", "a"),
        ("caf\u00e9", "cafe\u0301/file"),
    ):
        with subtests.test(root_path=root_path, new_path=new_path):
            root = build_manifest_and_payload(
                (BackupFile(root_path, b"root", 1),),
                signing_seed=SIGNING_SEED,
            )
            extension = _update(_file(new_path, b"new", mtime=2), inline=(b"new",))
            validated = _replay(root)

            with pytest.raises(ValueError, match="ancestor of file"):
                _replay_extension_candidate(validated, extension)
            with pytest.raises(ExtensionReplayError, match="ancestor of file") as caught:
                _replay(root, extension)
            error = caught.value
            assert error.failure_phase == "files"
            assert error.failing_index == 1
            assert error.last_validated_head_index == 0
            assert error.last_validated_head_hash == ROOT_DOC_HASH


def test_public_api_requires_authenticated_chain_links() -> None:
    exports = set(extension_api.__all__)
    assert {"AuthenticatedExtensionChainLink", "replay_authenticated_chain"} <= exports
    assert extension_api.AuthenticatedExtensionChainLink is AuthenticatedExtensionChainLink
    private = {"ExtensionChainLink", "build_chain_available_chunks"}
    assert not any(hasattr(extension_api, name) for name in private)
    assert exports.isdisjoint(
        private
        | {
            "reconstruct_authenticated_latest_files",
            "validate_authenticated_extension_chain",
        }
    )


def test_authenticated_chain_link_verifies_root_signing_key(root) -> None:
    private, public = generate_signing_keypair()
    data = b"extension payload"
    document = _update(_file("new.txt", data, mtime=3), inline=(data,))
    auth = _auth_payload(EXT1_DOC_HASH, signing_seed=private)
    link = AuthenticatedExtensionChainLink(
        doc_hash=EXT1_DOC_HASH, document=document, auth_payload=auth, expected_sign_pub=public
    )

    validated = replay_authenticated_chain(
        *root,
        root_doc_hash=ROOT_DOC_HASH,
        root_auth_payload=_auth_payload(ROOT_DOC_HASH, signing_seed=private),
        expected_sign_pub=public,
        extensions=(link,),
        root_chunking=CHUNKING,
    )
    assert {item.path: item.data for item in validated.files}["new.txt"] == data

    with pytest.raises(ValueError, match="signing key"):
        replace(link, expected_sign_pub=b"\xff" * 32)
    with pytest.raises(ValueError, match="signature"):
        replace(link, auth_payload=replace(auth, signature=b"\x00" * 64))


def test_replay_retains_old_chunks_when_a_file_is_replaced(root) -> None:
    changed = b"ALPHA-CHANGED"
    first = _update(_file("alpha.txt", changed, mtime=2), inline=(changed,))
    validated = _replay(root, first)
    assert dict(validated.available_chunks) == {
        hashlib.sha256(b"alpha").digest(): b"alpha",
        hashlib.sha256(changed).digest(): changed,
    }
    # The replaced content may be referenced, but it may not be introduced again.
    duplicate = _update(_file("root-copy.txt", b"alpha", mtime=3), inline=(b"alpha",), index=2)
    with pytest.raises(ExtensionReplayError, match="newly introduced") as caught:
        _replay(root, first, duplicate)
    error = caught.value
    assert error.failure_phase == "chunks"
    assert (error.failing_index, error.failing_hash) == (2, EXT2_DOC_HASH)
    assert (error.last_validated_head_index, error.last_validated_head_hash) == (1, EXT1_DOC_HASH)


def test_replay_can_reuse_chunks_from_the_root_and_another_update() -> None:
    original = _directory(BackupFile("alpha.txt", b"alpha", 1), BackupFile("beta.txt", b"beta", 2))
    changed = b"ALPHA-CHANGED"
    first = _update(
        _file("alpha.txt", changed, mtime=3),
        _file("copied-root.txt", b"alpha", mtime=4),
        inline=(changed,),
    )
    second = _update(
        _file("copy-of-alpha.txt", changed, mtime=5),
        _file("late-root-copy.txt", b"alpha", mtime=6),
        index=2,
    )

    latest = _replay(original, first, second).files
    assert [(item.path, item.data) for item in latest] == [
        ("alpha.txt", changed),
        ("beta.txt", b"beta"),
        ("copied-root.txt", b"alpha"),
        ("copy-of-alpha.txt", changed),
        ("late-root-copy.txt", b"alpha"),
    ]


def test_replay_rejects_reintroduction_of_a_prior_extension_chunk(root) -> None:
    first = _update(_file("first.txt", b"first", mtime=2), inline=(b"first",))
    second = _update(
        _file("first-copy.txt", b"first", mtime=3),
        _file("second.txt", b"second", mtime=3),
        inline=(b"first", b"second"),
        index=2,
    )
    with pytest.raises(ValueError, match="newly introduced"):
        _replay(root, first, second)


def test_validate_chain_rejects_parent_doc_hash_mismatch(root) -> None:
    update = _update(_file("x.bin", b"x"), inline=(b"x",))
    wrong_parent = replace(update.header, parent_doc_hash=b"\x99" * 32)
    with pytest.raises(ValueError, match="parent_doc_hash"):
        _replay(root, replace(update, header=wrong_parent))


def test_reconstruct_rejects_unresolved_chunk_references(root) -> None:
    update = _update(_file("missing.bin", b"missing"))
    with pytest.raises(ValueError, match="unresolved chunk_id"):
        _replay(root, update)


def test_reconstruct_rejects_mismatched_chunk_recipe(root) -> None:
    parts = (b"a", b"bcdefgh")
    update = _update(_file("bad.txt", *parts), inline=parts)
    with pytest.raises(ValueError, match="locked chunking profile"):
        _replay(root, update)


def test_reconstruct_rejects_refs_exceeding_declared_size_before_concatenation(root) -> None:
    file = _file("bad-size.txt", b"ab")
    # Simulate a malformed file that bypassed the constructor's length check.
    object.__setattr__(file, "size", 1)
    update = _update(file, inline=(b"ab",))
    with pytest.raises(ValueError, match="exceed declared file size"):
        _replay(root, update)


def test_file_limit_allows_replacement_but_not_addition() -> None:
    root = _directory(
        *(BackupFile(f"existing-{i:04d}.txt", b"x", i) for i in range(MAX_MANIFEST_FILES))
    )
    addition = _update(_file("new-file.txt", b"new", mtime=2), inline=(b"new",))
    with pytest.raises(
        ValueError,
        match=(
            rf"latest file set exceeds MAX_MANIFEST_FILES \({MAX_MANIFEST_FILES}\): "
            f"{MAX_MANIFEST_FILES + 1} entries"
        ),
    ):
        _replay(root, addition)

    replacement = _update(
        _file("existing-0042.txt", b"replacement", mtime=2), inline=(b"replacement",)
    )
    latest = _replay(root, replacement).files
    assert len(latest) == MAX_MANIFEST_FILES
    assert {item.path: item.data for item in latest}["existing-0042.txt"] == b"replacement"


def test_reconstruct_latest_state_checks_final_latest_state_size(monkeypatch) -> None:
    root = _directory(BackupFile("a.bin", b"a" * 5, 1), BackupFile("z.bin", b"z" * 20, 1))
    update = _update(
        _file("a.bin", b"a" * 20, mtime=2),
        _file("z.bin", b"z" * 5, mtime=2),
        inline=(b"a" * 20, b"z" * 5),
    )
    monkeypatch.setattr("ethernity.extensions.chain.MAX_DECOMPRESSED_PAYLOAD_BYTES", 25)
    latest = _replay(root, update).files
    assert {item.path: item.size for item in latest} == {"a.bin": 20, "z.bin": 5}
