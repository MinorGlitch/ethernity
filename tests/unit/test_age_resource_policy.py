from __future__ import annotations

import base64
import re
from pathlib import Path

import pyrage
import pytest

from ethernity.crypto import age_runtime
from ethernity.crypto.age_policy import (
    MAX_RECOVERY_KDF_WORK,
    MAX_RECOVERY_SCRYPT_LOG_N,
    KdfBudget,
    RecoveryResourceLimitError,
    inspect_age_scrypt_stanza,
    preflight_age_scrypt,
    recovery_kdf_budget,
)
from ethernity.crypto.document_identity import doc_id_and_hash_from_ciphertext
from ethernity.encoding.framing import VERSION, Frame, FrameType
from ethernity.security.resource_worker import DisposableWorkerError
from ethernity.workflows.execution import execute_recovery
from ethernity.workflows.shared.requests import RecoveryRequest

_PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _synthetic_age_document(log_n: int) -> bytes:
    salt = base64.b64encode(b"s" * 16).rstrip(b"=")
    body = base64.b64encode(b"b" * 32).rstrip(b"=")
    mac = base64.b64encode(b"m" * 32).rstrip(b"=")
    return b"\n".join(
        (
            b"age-encryption.org/v1",
            b"-> scrypt " + salt + b" " + str(log_n).encode("ascii"),
            body,
            b"--- " + mac,
            b"payload",
        )
    )


def test_public_stanza_preflight_reports_scrypt_cost() -> None:
    profile = inspect_age_scrypt_stanza(_synthetic_age_document(18))

    assert profile.log_n == 18
    assert profile.work == 2**18
    assert profile.memory_bytes == 128 * 8 * (2**18 + 2)


def test_excessive_scrypt_parameters_are_hard_rejected() -> None:
    with pytest.raises(ValueError, match="hard limit 22"):
        inspect_age_scrypt_stanza(_synthetic_age_document(23))


@pytest.mark.parametrize("log_n", (18, 19, 20, 21, MAX_RECOVERY_SCRYPT_LOG_N))
def test_supported_profiles_use_one_automatic_policy(log_n: int) -> None:
    document = _synthetic_age_document(log_n)
    with recovery_kdf_budget() as budget:
        profile = preflight_age_scrypt(document)
    assert budget.consumed_work == profile.work
    assert budget.maximum_work == MAX_RECOVERY_KDF_WORK


def test_cumulative_kdf_budget_is_charged_before_work_starts() -> None:
    document = _synthetic_age_document(18)
    budget = KdfBudget(maximum_work=(2**18) * 2)

    preflight_age_scrypt(document, budget=budget)
    preflight_age_scrypt(document, budget=budget)
    with pytest.raises(RecoveryResourceLimitError, match="cumulative scrypt work"):
        preflight_age_scrypt(document, budget=budget)

    assert budget.consumed_work <= MAX_RECOVERY_KDF_WORK


def test_nested_recovery_phases_share_one_cumulative_budget() -> None:
    document = _synthetic_age_document(18)

    with recovery_kdf_budget() as operation_budget:
        preflight_age_scrypt(document)
        with recovery_kdf_budget() as phase_budget:
            preflight_age_scrypt(document)

    assert phase_budget is operation_budget
    assert operation_budget.consumed_work == 2 * (2**18)


def test_cumulative_limit_rejects_work_without_charging_it() -> None:
    document = _synthetic_age_document(MAX_RECOVERY_SCRYPT_LOG_N)
    with recovery_kdf_budget() as budget:
        for _ in range(8):
            preflight_age_scrypt(document)
        with recovery_kdf_budget() as nested:
            with pytest.raises(RecoveryResourceLimitError, match="cumulative scrypt work"):
                preflight_age_scrypt(document)
        assert nested is budget
        assert budget.consumed_work == MAX_RECOVERY_KDF_WORK

    # A separate operation gets a fresh budget; nested phases cannot reset it.
    with recovery_kdf_budget() as fresh:
        preflight_age_scrypt(document)
        assert fresh.consumed_work == 2**MAX_RECOVERY_SCRYPT_LOG_N


def test_rejected_profile_does_not_consume_budget() -> None:
    with recovery_kdf_budget() as budget:
        with pytest.raises(RecoveryResourceLimitError, match="hard limit"):
            preflight_age_scrypt(_synthetic_age_document(MAX_RECOVERY_SCRYPT_LOG_N + 1))
        assert budget.consumed_work == 0


def test_browser_and_desktop_readers_accept_the_same_work_factors() -> None:
    kit_source = (_PROJECT_ROOT / "kit" / "lib" / "age_scrypt.js").read_text(encoding="utf-8")
    kit_limit = re.search(r"MAX_BROWSER_AGE_SCRYPT_LOG_N = (\d+);", kit_source)

    assert kit_limit is not None
    assert int(kit_limit.group(1)) == MAX_RECOVERY_SCRYPT_LOG_N


def test_decryption_worker_has_room_for_the_highest_accepted_work_factor() -> None:
    profile = inspect_age_scrypt_stanza(_synthetic_age_document(MAX_RECOVERY_SCRYPT_LOG_N))

    assert (
        profile.memory_bytes + age_runtime.AGE_WORKER_BASE_MEMORY_BYTES
        <= age_runtime.AGE_WORKER_MAX_MEMORY_BYTES
    )


def _choose_work_factors(monkeypatch, *factors: int) -> list[tuple[bytes, str]]:
    """Make age choose each factor in turn, and return the list its calls are recorded in."""
    calls: list[tuple[bytes, str]] = []

    def encrypt(data: bytes, passphrase: str) -> bytes:
        calls.append((data, passphrase))
        return _synthetic_age_document(factors[len(calls) - 1])

    monkeypatch.setattr(age_runtime.pyrage_passphrase, "encrypt", encrypt)
    return calls


@pytest.mark.parametrize(
    "factor",
    (
        age_runtime.AGE_RETRY_BELOW_SCRYPT_LOG_N,
        MAX_RECOVERY_SCRYPT_LOG_N,
        MAX_RECOVERY_SCRYPT_LOG_N + 3,
    ),
)
def test_encryption_keeps_a_high_enough_work_factor_without_a_cap(monkeypatch, factor) -> None:
    calls = _choose_work_factors(monkeypatch, factor)

    ciphertext, _ = age_runtime.encrypt_bytes_with_passphrase(b"data", passphrase="secret")

    assert ciphertext == _synthetic_age_document(factor)
    assert calls == [(b"data", "secret")]


@pytest.mark.parametrize(
    ("factors", "kept"),
    (
        ((15, 19), 19),
        ((17, 13, 18), 18),
        ((13, 16, 14), 16),
        ((16, 15, 13), 16),
    ),
)
def test_encryption_tries_again_after_a_low_work_factor(monkeypatch, factors, kept) -> None:
    calls = _choose_work_factors(monkeypatch, *factors)

    ciphertext, passphrase = age_runtime.encrypt_bytes_with_passphrase(b"data")

    assert ciphertext == _synthetic_age_document(kept)
    assert calls == [(b"data", passphrase)] * len(factors)


def test_encryption_error_is_not_tried_again(monkeypatch) -> None:
    calls = []

    def encrypt(data: bytes, passphrase: str) -> bytes:
        calls.append(data)
        raise ValueError("boom")

    monkeypatch.setattr(age_runtime.pyrage_passphrase, "encrypt", encrypt)

    with pytest.raises(age_runtime.AgeError, match="boom"):
        age_runtime.encrypt_bytes_with_passphrase(b"data", passphrase="secret")

    assert calls == [b"data"]


def test_decryption_enforces_limits_before_starting_a_worker(monkeypatch) -> None:
    calls = []

    def decrypt_worker(data, passphrase, profile):
        calls.append(profile.log_n)
        return b"plaintext"

    monkeypatch.setattr(age_runtime, "_decrypt_with_pyrage_worker", decrypt_worker)
    document = _synthetic_age_document(MAX_RECOVERY_SCRYPT_LOG_N)
    with recovery_kdf_budget():
        for _ in range(8):
            assert age_runtime.decrypt_bytes(document, passphrase="secret") == b"plaintext"
        with pytest.raises(RecoveryResourceLimitError, match="cumulative scrypt work"):
            age_runtime.decrypt_bytes(document, passphrase="secret")

    with pytest.raises(RecoveryResourceLimitError, match="hard limit"):
        age_runtime.decrypt_bytes(
            _synthetic_age_document(MAX_RECOVERY_SCRYPT_LOG_N + 1), passphrase="secret"
        )
    assert calls == [MAX_RECOVERY_SCRYPT_LOG_N] * 8


class _FakeAge:
    """Stand in for pyrage's decrypt, raising or returning each outcome in turn."""

    def __init__(self, *outcomes: bytes | Exception) -> None:
        self._outcomes = list(outcomes)
        self.calls = 0

    def decrypt(self, data: bytes, passphrase: str) -> bytes:
        self.calls += 1
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _work_refusal() -> Exception:
    return pyrage.DecryptError(
        "Excessive work parameter for passphrase.\nDecryption would take around 32 seconds."
    )


@pytest.fixture
def in_process_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run the decryption worker here, where pyrage can be replaced, and without real waits."""

    def run(operation, target, args, *, limits):
        try:
            return target(*args)
        except RuntimeError as exc:
            raise DisposableWorkerError(f"{operation} worker failed: {exc}") from exc

    monkeypatch.setattr(age_runtime, "run_disposable_worker", run)
    monkeypatch.setattr(age_runtime, "AGE_SPEED_CHECK_RETRY_SECONDS", 0)


def test_age_library_still_reports_refused_work_as_expected() -> None:
    # logN 63 is above any limit the library can choose, so it refuses without running scrypt.
    document = _synthetic_age_document(63) + b"p" * 32

    with pytest.raises(pyrage.DecryptError) as refused:
        age_runtime.pyrage_passphrase.decrypt(document, "secret")

    assert str(refused.value).casefold().startswith(age_runtime._AGE_WORK_REFUSAL)


@pytest.mark.usefixtures("in_process_worker")
def test_decryption_measures_again_after_a_brief_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    refusals = [_work_refusal() for _ in range(age_runtime.AGE_SPEED_CHECK_ATTEMPTS - 1)]
    fake_age = _FakeAge(*refusals, b"plaintext")
    monkeypatch.setattr(age_runtime, "pyrage_passphrase", fake_age)

    with recovery_kdf_budget() as budget:
        plaintext = age_runtime.decrypt_bytes(_synthetic_age_document(20), passphrase="secret")

    assert plaintext == b"plaintext"
    assert fake_age.calls == age_runtime.AGE_SPEED_CHECK_ATTEMPTS
    assert budget.consumed_work == 2**20


@pytest.mark.usefixtures("in_process_worker")
@pytest.mark.parametrize("debug", (False, True))
def test_decryption_explains_when_the_computer_is_too_slow(
    monkeypatch: pytest.MonkeyPatch, debug: bool
) -> None:
    fake_age = _FakeAge(*(_work_refusal() for _ in range(age_runtime.AGE_SPEED_CHECK_ATTEMPTS)))
    monkeypatch.setattr(age_runtime, "pyrage_passphrase", fake_age)

    with pytest.raises(RecoveryResourceLimitError, match="too slow.*logN=20") as refused:
        age_runtime.decrypt_bytes(_synthetic_age_document(20), passphrase="secret", debug=debug)

    assert fake_age.calls == age_runtime.AGE_SPEED_CHECK_ATTEMPTS
    assert "secret" not in str(refused.value)


@pytest.mark.usefixtures("in_process_worker")
@pytest.mark.parametrize("detail", ("Decryption failed", "failed to fill whole buffer"))
def test_other_decryption_failures_are_not_retried(
    monkeypatch: pytest.MonkeyPatch, detail: str
) -> None:
    fake_age = _FakeAge(pyrage.DecryptError(detail))
    monkeypatch.setattr(age_runtime, "pyrage_passphrase", fake_age)

    with pytest.raises(ValueError, match="^decryption failed$"):
        age_runtime.decrypt_bytes(_synthetic_age_document(20), passphrase="secret")

    assert fake_age.calls == 1


@pytest.mark.parametrize("document_count", (1, 2))
def test_restore_preserves_resource_failure_and_writes_nothing(
    tmp_path: Path, document_count: int
) -> None:
    frames = []
    for index in range(document_count):
        ciphertext = _synthetic_age_document(MAX_RECOVERY_SCRYPT_LOG_N + 1) + bytes([index])
        doc_id, _doc_hash = doc_id_and_hash_from_ciphertext(ciphertext)
        frames.append(Frame(VERSION, FrameType.MAIN_DOCUMENT, doc_id, 0, 1, ciphertext))
    destination = tmp_path / "restored"
    with pytest.raises(RecoveryResourceLimitError, match="hard limit"):
        execute_recovery(
            RecoveryRequest(
                frames=tuple(frames),
                passphrase="test passphrase",
                allow_unsigned=True,
                extension_index=0,
                output_path=destination,
            )
        )
    assert not destination.exists()
