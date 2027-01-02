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

from unittest import mock

import pytest

from ethernity.crypto import AgeError, age_runtime, decrypt_bytes, encrypt_bytes_with_passphrase
from tests.support.backups import encrypt_quickly

_SPACED = "  " + "  ".join(["abandon"] * 11 + ["about"]) + "  "
_CUSTOM = "  " + "  ".join(["abandon"] * 11 + ["above"]) + "  "


@pytest.mark.slow
@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        pytest.param(_SPACED, " ".join(["abandon"] * 11 + ["about"]), id="valid-bip39"),
        pytest.param(_CUSTOM, _CUSTOM, id="invalid-checksum-stays-exact"),
    ],
)
def test_passphrase_round_trip(typed: str, expected: str) -> None:
    ciphertext, passphrase = encrypt_bytes_with_passphrase(b"payload", passphrase=typed)

    assert passphrase == expected
    assert decrypt_bytes(ciphertext, passphrase=typed) == b"payload"


@pytest.mark.slow
def test_recovery_tries_exact_legacy_secret_before_normalized_fallback() -> None:
    ciphertext = age_runtime._encrypt_with_pyrage(b"legacy", _SPACED)
    with mock.patch.object(
        age_runtime, "_decrypt_with_pyrage", wraps=age_runtime._decrypt_with_pyrage
    ) as decrypt:
        assert decrypt_bytes(ciphertext, passphrase=_SPACED) == b"legacy"
    decrypt.assert_called_once_with(ciphertext, _SPACED)


def test_recovery_does_not_retry_malformed_ciphertext(encrypted_with_secret: bytes) -> None:
    truncated = encrypted_with_secret[:-1]
    with (
        mock.patch.object(
            age_runtime,
            "_decrypt_with_pyrage_worker",
            side_effect=OSError("failed to fill whole buffer"),
        ) as decrypt,
        pytest.raises(ValueError, match="^decryption failed$"),
    ):
        decrypt_bytes(truncated, passphrase=_SPACED)
    decrypt.assert_called_once_with(truncated, _SPACED, mock.ANY)


def test_decrypt_preserves_resource_policy_rejection() -> None:
    reason = "cumulative scrypt work exceeds the recovery KDF budget"
    with (
        mock.patch.object(age_runtime, "preflight_age_scrypt", side_effect=ValueError(reason)),
        pytest.raises(ValueError, match=reason),
    ):
        decrypt_bytes(b"age document", passphrase="secret")


@pytest.fixture(scope="module")
def encrypted_with_secret() -> bytes:
    return encrypt_quickly(b"payload", "secret")


@pytest.mark.parametrize(("debug", "error"), [(False, ValueError), (True, AgeError)])
def test_wrong_passphrase(
    encrypted_with_secret: bytes, debug: bool, error: type[Exception]
) -> None:
    with pytest.raises(error):
        decrypt_bytes(encrypted_with_secret, passphrase="other", debug=debug)


@pytest.mark.parametrize(
    ("debug", "error", "reason"),
    [(False, ValueError, "decryption failed"), (True, AgeError, "boom")],
)
def test_worker_failure_details_require_debug(
    encrypted_with_secret: bytes, debug: bool, error: type[Exception], reason: str
) -> None:
    with (
        mock.patch.object(
            age_runtime,
            "run_disposable_worker",
            side_effect=age_runtime.DisposableWorkerError("boom"),
        ) as worker,
        pytest.raises(error, match=reason) as caught,
    ):
        decrypt_bytes(encrypted_with_secret, passphrase="secret", debug=debug)
    worker.assert_called_once()
    if not debug:
        assert "boom" not in str(caught.value)
