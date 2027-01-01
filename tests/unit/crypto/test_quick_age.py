"""The quick encryption of the tests has to be the format of a real backup."""

from __future__ import annotations

import pytest

from ethernity.crypto import decrypt_bytes, encrypt_bytes_with_passphrase
from ethernity.crypto.age_policy import inspect_age_scrypt_stanza
from tests.support.backups import QUICK_LOG_N, encrypt_quickly

PASSPHRASE = "zulu marmalade 4471"
CHUNK = 64 * 1024


@pytest.mark.parametrize("size", [0, 500, CHUNK - 1, CHUNK, CHUNK + 1, 3 * CHUNK])
def test_the_real_reader_opens_it(size: int) -> None:
    data = bytes(number % 251 for number in range(size))
    assert decrypt_bytes(encrypt_quickly(data, PASSPHRASE), passphrase=PASSPHRASE) == data


@pytest.mark.slow
def test_only_the_cost_differs_from_a_real_one() -> None:
    data = b"To my sister" * 100
    real, _ = encrypt_bytes_with_passphrase(data, passphrase=PASSPHRASE)
    quick = encrypt_quickly(data, PASSPHRASE)

    assert inspect_age_scrypt_stanza(quick).log_n == QUICK_LOG_N
    assert inspect_age_scrypt_stanza(real).log_n > QUICK_LOG_N
    assert len(quick) == len(real)


def test_another_passphrase_does_not_open_it() -> None:
    with pytest.raises(ValueError, match="decryption failed"):
        decrypt_bytes(encrypt_quickly(b"data", PASSPHRASE), passphrase="zulu marmalade 4472")


def test_changed_data_does_not_open() -> None:
    made = bytearray(encrypt_quickly(b"data", PASSPHRASE))
    made[-1] ^= 1
    with pytest.raises(ValueError, match="decryption failed"):
        decrypt_bytes(bytes(made), passphrase=PASSPHRASE)
