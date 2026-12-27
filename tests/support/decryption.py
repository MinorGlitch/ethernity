"""Decrypt each frozen backup for real once in a process, however many tests open it."""

from collections.abc import Iterator

import pytest

from ethernity.crypto import age_runtime
from ethernity.crypto.age_policy import AgeScryptProfile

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
