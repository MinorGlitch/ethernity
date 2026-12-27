"""Encrypt as age does with a passphrase, but with a key that is quick to compute.

age makes the key of a real backup slow to compute on purpose: more than a second to encrypt, and
the same again for each time it is opened. A test that is about something else need not pay that.
What this makes has the format and the length of a real one, and the real reader opens it. Only the
cost in its header is lower. See https://age-encryption.org/v1.

Tests about the encryption itself, and the whole trips from files to paper and back, use the
encryption of the product.
"""

from __future__ import annotations

import hashlib
import hmac
import os
from base64 import b64encode

from Crypto.Cipher import ChaCha20_Poly1305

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
