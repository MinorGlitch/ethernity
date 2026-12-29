"""Real backups for tests, made with the core: signed or not, sealed or not, with updates.

They are made once and shared, and nothing changes them. Only their key is quicker to compute than
that of a real one, so that opening one takes no time.

age makes the key of a real backup slow to compute on purpose: more than a second to encrypt, and
the same again for each time it is opened. A test that is about something else need not pay that.
What ``encrypt_quickly`` makes has the format and the length of a real one, and the real reader
opens it. Only the cost in its header is lower. See https://age-encryption.org/v1. Tests about the
encryption itself, and the whole trips from files to paper and back, use the encryption of the
product.

pytest loads this module as a plugin, for its fixture ``remember_decryption``: each frozen backup is
decrypted for real once in a process, however many tests open it.
"""

from __future__ import annotations

import hashlib
import hmac
import os
from base64 import b64encode
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from functools import cache, partial
from pathlib import Path
from typing import Any

import pytest
from Crypto.Cipher import ChaCha20_Poly1305

from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.crypto import age_runtime
from ethernity.crypto.age_policy import AgeScryptProfile
from ethernity.crypto.document_identity import (
    doc_hash_from_ciphertext,
    doc_id_and_hash_from_ciphertext,
    doc_id_from_doc_hash,
)
from ethernity.crypto.sharding import (
    LEGACY_SHARD_VERSION,
    ShardPayload,
    decode_shard_payload,
    encode_shard_payload,
    split_passphrase,
    split_signing_seed,
)
from ethernity.crypto.signing import (
    AuthPayload,
    derive_public_key,
    encode_auth_payload,
    sign_auth,
    sign_shard,
)
from ethernity.encoding.chunking import chunk_payload
from ethernity.encoding.framing import VERSION, Frame, FrameType, encode_frame
from ethernity.encoding.qr_payloads import encode_qr_payload
from ethernity.encoding.zbase32 import encode_zbase32
from ethernity.extensions.build import build_extension
from ethernity.extensions.chain import AuthenticatedExtensionChainLink, replay_authenticated_chain
from ethernity.formats.document_codec import (
    build_manifest_and_payload,
    encode_backup_document,
    encode_extension_document,
)
from ethernity.formats.extension_constants import CHUNK_ALGORITHM_FASTCDC
from ethernity.formats.extension_document import ExtensionChunkingProfile
from ethernity.formats.extension_mode import UpdateMode
from ethernity.formats.manifest import BackupFile, BackupManifest
from ethernity.qr.codec import qr_bytes
from ethernity.workflows.recovery.models import RecoveryUnlockStatus
from ethernity.workflows.recovery.planning import RecoveryPlan
from ethernity.workflows.recovery.source_state import LoadedRecoverySource, recovery_source_fields
from ethernity.workflows.shared.input_scope import SelectedInputScope
from ethernity.workflows.shared.operation_types import InputFile

QUICK_LOG_N = 10
_CHUNK = 64 * 1024


def encrypt_quickly(data: bytes, passphrase: str) -> bytes:
    """Return ``data`` as an age file that opens with ``passphrase``."""

    file_key, salt, nonce = os.urandom(16), os.urandom(16), os.urandom(16)
    wrap_key = hashlib.scrypt(
        passphrase.encode("utf-8"),
        salt=b"age-encryption.org/v1/scrypt" + salt,
        n=2**QUICK_LOG_N,
        r=8,
        p=1,
        dklen=32,
    )
    stanza = b"-> scrypt %s %d" % (_base64(salt), QUICK_LOG_N)
    body = _base64(_seal(wrap_key, bytes(12), file_key))
    header = b"\n".join((b"age-encryption.org/v1", stanza, body, b"---"))
    mac = hmac.digest(_derive(file_key, b"", b"header"), header, "sha256")
    return b"%s %s\n%s%s" % (header, _base64(mac), nonce, _payload(file_key, nonce, data))


def _payload(file_key: bytes, nonce: bytes, data: bytes) -> bytes:
    key = _derive(file_key, nonce, b"payload")
    chunks = [data[start : start + _CHUNK] for start in range(0, len(data), _CHUNK)] or [b""]
    last = len(chunks) - 1
    return b"".join(
        _seal(key, number.to_bytes(11, "big") + bytes([number == last]), chunk)
        for number, chunk in enumerate(chunks)
    )


def _seal(key: bytes, nonce: bytes, data: bytes) -> bytes:
    sealed, tag = ChaCha20_Poly1305.new(key=key, nonce=nonce).encrypt_and_digest(data)
    return sealed + tag


def _derive(key: bytes, salt: bytes, info: bytes) -> bytes:
    """HKDF-SHA-256 for one block, which is all that age asks for."""
    extracted = hmac.digest(salt or bytes(32), key, "sha256")
    return hmac.digest(extracted, info + b"\x01", "sha256")


def _base64(data: bytes) -> bytes:
    return b64encode(data).rstrip(b"=")


_opened: dict[tuple[bytes, str], bytes] = {}


@pytest.fixture
def remember_decryption(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Give back what a backup held when the same passphrase opened it before.

    Everything around the decryption stays real. A passphrase that opens nothing is not
    remembered, so each refusal is a real one. Not for tests about decryption itself.
    """

    decrypt = age_runtime._decrypt_with_pyrage_worker

    def remembered(data: bytes, passphrase: str, profile: AgeScryptProfile) -> bytes | None:
        plaintext = _opened.get((data, passphrase))
        if plaintext is None:
            plaintext = decrypt(data, passphrase, profile)
            if plaintext is not None:
                _opened[data, passphrase] = plaintext
        return plaintext

    monkeypatch.setattr(age_runtime, "_decrypt_with_pyrage_worker", remembered)
    yield


# Written out: the places where data is cut must not move when the default of the app does.
CHUNKING = ExtensionChunkingProfile(
    algorithm_id=CHUNK_ALGORITHM_FASTCDC,
    target_size=16 * 1024,
    min_size=4 * 1024,
    max_size=64 * 1024,
)

PASSPHRASE = "zulu marmalade 4471"
SIGNING_SEED = b"s" * 32
SETTINGS = DEFAULT_CONFIG_PATH
FILES = {"legal/will.txt": b"To my sister", "legal/deed.txt": b"A house", "notes.txt": b"Notes"}
UPDATES = ({"photos/a.jpg": b"one"}, {"photos/b.jpg": b"two two"}, {"keys.txt": b"three"})
# Updates that also put another file in the place of one, once of the same size, or the same again.
CHANGES = (
    {"notes.txt": b"Nodes", "photos/a.jpg": b"one"},
    {"legal/deed.txt": b"A house", "photos/a.jpg": b"one more"},
    {"legal/will.txt": b"To my brother", "legal/old/will.txt": b"To nobody"},
    {"notes.txt": b"Notes"},
)
# The file of the last of ``updates_on_another``.
LATER = "letters/later.txt"
_CHUNKING = ExtensionChunkingProfile(1, 16384, 4096, 65536)
_ONE_CODE = 200


@dataclass(frozen=True)
class SmallDocument:
    """The original or one update, as it is printed: its codes and its signature."""

    pages: tuple[Frame, ...]
    signature: Frame
    ciphertext: bytes
    doc_hash: bytes
    signer: bytes

    @property
    def fingerprint(self) -> str:
        return self.doc_hash.hex()

    @property
    def signed(self) -> tuple[Frame, ...]:
        return (*self.pages, self.signature)

    @property
    def text(self) -> str:
        """The recovery text of the guide."""

        parts = (("MAIN FRAME", frame(self.ciphertext)), ("AUTH FRAME", self.signature))
        return "\n".join(
            f"=== {title} ===\n{encode_zbase32(encode_frame(code))}" for title, code in parts
        )


@dataclass(frozen=True)
class SmallBackup:
    original: SmallDocument
    updates: tuple[SmallDocument, ...]
    seed: bytes

    @property
    def documents(self) -> tuple[SmallDocument, ...]:
        return (self.original, *self.updates)

    @property
    def signed(self) -> tuple[Frame, ...]:
        return tuple(frame for document in self.documents for frame in document.signed)

    def sheets(
        self, *, needed: int = 2, total: int = 3, of: int = 0, legacy: bool = False
    ) -> tuple[Frame, ...]:
        """Recovery sheets for the passphrase. Each call makes another set.

        With ``legacy`` they have version 1, which does not name the set that a shard is from.
        """

        document = self.documents[of]
        shards = split_passphrase(
            PASSPHRASE,
            threshold=needed,
            shares=total,
            doc_hash=document.doc_hash,
            sign_priv=self.seed,
            sign_pub=derive_public_key(self.seed),
        )
        if legacy:
            shards = [_legacy_shard(shard, self.seed) for shard in shards]
        return tuple(shard_frame(shard) for shard in shards)

    def changed_sheet(self) -> Frame:
        """Sheet 1, with something else on it than what was signed."""

        frame = self.sheets()[0]
        sheet = decode_shard_payload(frame.data)
        share = bytes(byte ^ 1 for byte in sheet.share)
        return replace(frame, data=encode_shard_payload(replace(sheet, share=share)))

    def signing_sheets(self, *, needed: int = 2, total: int = 2) -> tuple[Frame, ...]:
        shards = split_signing_seed(
            self.seed,
            threshold=needed,
            shares=total,
            doc_hash=self.original.doc_hash,
            sign_priv=self.seed,
            sign_pub=derive_public_key(self.seed),
        )
        return tuple(shard_frame(shard) for shard in shards)


@cache
def small_backup(
    *,
    updates: int = 0,
    mode: UpdateMode = UpdateMode.CUMULATIVE,
    sealed: bool = False,
    seed: bytes = SIGNING_SEED,
    twice: bool = False,
    changing: bool = False,
) -> SmallBackup:
    """Make an original with three files, and up to three updates that add one file each.

    ``twice`` makes the last update a second time with another file, so two have the same number.
    With ``changing`` there are up to four updates, with the files in ``CHANGES``.
    """

    _, _, original = _original(sealed, seed)
    make = partial(_update, mode=mode, sealed=sealed, seed=seed, changing=changing)
    made = [make(number, number) for number in range(1, updates + 1)]
    if twice:
        made.append(make(updates, updates + 1))
    return SmallBackup(original, tuple(document for document, _ in made), seed)


def backup_with_update(
    added: Mapping[str, bytes], *, one_code: int, seed: bytes = SIGNING_SEED
) -> SmallBackup:
    """Make the usual original, and one update that adds these files in codes of this size.

    It is made anew at every call and remembered nowhere. So it is what was asked for whatever
    other tests made before, and those get the usual backups after it.
    """

    _, _, original = _original(False, seed)
    update, _ = _made_on(
        (), added, mode=UpdateMode.CUMULATIVE, sealed=False, seed=seed, one_code=one_code
    )
    return SmallBackup(original, (update,), seed)


@cache
def _original(sealed: bool, seed: bytes) -> tuple[BackupManifest, bytes, SmallDocument]:
    manifest, payload = build_manifest_and_payload(
        tuple(BackupFile(path, data, 1) for path, data in FILES.items()),
        sealed=sealed,
        signing_seed=None if sealed else seed,
        input_origin="directory",
        input_roots=("papers",),
    )
    return manifest, payload, _document(encode_backup_document(payload, manifest), seed)


@cache
def _update(
    number: int, files: int, *, mode: UpdateMode, sealed: bool, seed: bytes, changing: bool
) -> tuple[SmallDocument, AuthenticatedExtensionChainLink]:
    """Make update ``number`` on the ones before it, with the files that come at ``files``."""

    before = partial(_update, mode=mode, sealed=sealed, seed=seed, changing=changing)
    links = tuple(before(each, each)[1] for each in range(1, number))
    added = (CHANGES if changing else UPDATES)[files - 1]
    return _made_on(links, added, mode=mode, sealed=sealed, seed=seed)


@cache
def updates_on_another(*, seed: bytes = SIGNING_SEED) -> tuple[SmallDocument, SmallDocument]:
    """Updates 02 and 03, cumulative, made on an update 01 that is not the one of ``small_backup``.

    Whoever made them did not know that 01, so they lack the file ``photos/a.jpg`` that it added.
    They have ``photos/b.jpg`` of the other 01. Update 02 adds ``keys.txt``, and update 03, which
    was made on it, adds ``LATER``.
    """

    made_on = partial(_made_on, mode=UpdateMode.CUMULATIVE, sealed=False, seed=seed)
    _, other = _update(1, 2, mode=UpdateMode.CUMULATIVE, sealed=False, seed=seed, changing=False)
    second, link = made_on((other,), UPDATES[2])
    third, _ = made_on((other, link), {LATER: b"later"})
    return second, third


def _made_on(
    links: tuple[AuthenticatedExtensionChainLink, ...],
    added: Mapping[str, bytes],
    *,
    mode: UpdateMode,
    sealed: bool,
    seed: bytes,
    one_code: int = _ONE_CODE,
) -> tuple[SmallDocument, AuthenticatedExtensionChainLink]:
    """Make the update that comes after ``links``, with the files ``added``."""

    manifest, payload, original = _original(sealed, seed)
    chain = replay_authenticated_chain(
        manifest,
        payload,
        root_doc_hash=original.doc_hash,
        root_auth_payload=_auth(original.doc_hash, seed),
        expected_sign_pub=derive_public_key(seed),
        extensions=links,
        root_chunking=_CHUNKING,
    )
    plain = build_extension(chain, _scope(added), update_mode=mode).document
    document = _document(encode_extension_document(plain), seed, one_code)
    link = AuthenticatedExtensionChainLink(
        document.doc_hash, plain, _auth(document.doc_hash, seed), derive_public_key(seed)
    )
    return document, link


def frame(
    data: bytes = b"payload",
    *,
    frame_type: FrameType = FrameType.MAIN_DOCUMENT,
    doc_id: bytes | None = None,
    index: int = 0,
    total: int = 1,
) -> Frame:
    """What one code holds: by default a whole document, with the identifier that ``data`` gives."""

    if doc_id is None:
        doc_id, _ = doc_id_and_hash_from_ciphertext(data)
    return Frame(VERSION, frame_type, doc_id, index, total, data)


def auth_frame(
    doc_hash: bytes | None = None,
    *,
    signing_seed: bytes = SIGNING_SEED,
    doc_id: bytes | None = None,
) -> Frame:
    """The signature of the document with this hash, by default of the one in ``frame()``.

    ``doc_id`` puts it beside another document than the one it signs.
    """
    if doc_hash is None:
        doc_hash = doc_hash_from_ciphertext(frame().data)
    auth = _auth(doc_hash, signing_seed)
    return frame(
        encode_auth_payload(auth.doc_hash, sign_pub=auth.sign_pub, signature=auth.signature),
        frame_type=FrameType.AUTH,
        doc_id=doc_id_from_doc_hash(doc_hash) if doc_id is None else doc_id,
    )


def shard_frame(shard: ShardPayload, *, doc_id: bytes | None = None) -> Frame:
    """What the code of a shard holds, by default for the document that the shard names."""

    return frame(
        encode_shard_payload(shard),
        frame_type=FrameType.KEY_DOCUMENT,
        doc_id=doc_id_from_doc_hash(shard.doc_hash) if doc_id is None else doc_id,
    )


def recovery_plan(
    ciphertext: bytes | None = None,
    *,
    passphrase: str = PASSPHRASE,
    signing_seed: bytes = SIGNING_SEED,
    **changes: Any,
) -> RecoveryPlan:
    """A plan that is ready to open this original with its passphrase, by default a small backup.

    The original is signed with ``signing_seed``. ``changes`` are other values for the fields of
    the plan.
    """
    if ciphertext is None:
        ciphertext = small_backup(seed=signing_seed).original.ciphertext
    doc_id, doc_hash = doc_id_and_hash_from_ciphertext(ciphertext)
    plan = RecoveryPlan(
        loaded_source=LoadedRecoverySource((), (), (), None, None),
        source=recovery_source_fields("Backup PDF or images", "loose scans", (), ()),
        ciphertext=ciphertext,
        doc_id=doc_id,
        doc_hash=doc_hash,
        auth_payload=_auth(doc_hash, signing_seed),
        auth_status="verified",
        allow_unsigned=False,
        unlock=RecoveryUnlockStatus(
            mode="passphrase",
            passphrase_provided=True,
            validated_shard_count=0,
            required_shard_threshold=None,
            satisfied=True,
            resolved_passphrase=passphrase,
        ),
        blocking_issues=(),
    )
    return replace(plan, **changes)


def write_codes(path: Path, frames: Iterable[Frame]) -> Path:
    """Write what the codes hold as text, as an export does."""

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(_code_text(frame) for frame in frames) + "\n", encoding="utf-8")
    return path


def write_scans(folder: Path, **pages: Iterable[Frame]) -> Path:
    """Write a picture for every code, in a folder: ``will=frames`` makes will-1.png and so on."""

    folder.mkdir(parents=True, exist_ok=True)
    for name, frames in pages.items():
        for number, frame in enumerate(frames, start=1):
            (folder / f"{name}-{number}.png").write_bytes(qr_bytes(_code_text(frame), scale=4))
    return folder


def _code_text(frame: Frame) -> str:
    text = encode_qr_payload(encode_frame(frame))
    return text if isinstance(text, str) else text.decode("ascii")


def _document(plain: bytes, seed: bytes, one_code: int = _ONE_CODE) -> SmallDocument:
    ciphertext = encrypt_quickly(plain, PASSPHRASE)
    doc_id, doc_hash = doc_id_and_hash_from_ciphertext(ciphertext)
    pages = chunk_payload(
        ciphertext, doc_id=doc_id, frame_type=FrameType.MAIN_DOCUMENT, chunk_size=one_code
    )
    signature = auth_frame(doc_hash, signing_seed=seed)
    return SmallDocument(tuple(pages), signature, ciphertext, doc_hash, derive_public_key(seed))


def _auth(doc_hash: bytes, seed: bytes) -> AuthPayload:
    public = derive_public_key(seed)
    return AuthPayload(1, doc_hash, public, sign_auth(doc_hash, sign_pub=public, sign_priv=seed))


def _legacy_shard(shard: ShardPayload, seed: bytes) -> ShardPayload:
    signature = sign_shard(
        shard.doc_hash,
        shard_version=LEGACY_SHARD_VERSION,
        key_type=shard.key_type,
        threshold=shard.threshold,
        share_count=shard.share_count,
        share_index=shard.share_index,
        secret_len=shard.secret_len,
        share=shard.share,
        sign_pub=shard.sign_pub,
        sign_priv=seed,
    )
    return replace(shard, version=LEGACY_SHARD_VERSION, shard_set_id=None, signature=signature)


def _scope(files: Mapping[str, bytes]) -> SelectedInputScope:
    return SelectedInputScope(
        base_dir_arg=None,
        input_files=tuple(InputFile(None, path, data, 1) for path, data in files.items()),
        input_origin="file",
        input_roots=(),
        exact_paths=tuple(files),
        directory_prefixes=(),
    )


__all__ = [
    "CHANGES",
    "CHUNKING",
    "FILES",
    "LATER",
    "PASSPHRASE",
    "QUICK_LOG_N",
    "SETTINGS",
    "SIGNING_SEED",
    "SmallBackup",
    "SmallDocument",
    "UPDATES",
    "auth_frame",
    "backup_with_update",
    "encrypt_quickly",
    "frame",
    "recovery_plan",
    "shard_frame",
    "small_backup",
    "updates_on_another",
    "write_codes",
    "write_scans",
]
