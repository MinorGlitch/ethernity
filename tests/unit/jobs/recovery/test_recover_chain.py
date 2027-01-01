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

"""Selecting and authenticating the recoverable part of an imported chain."""

from dataclasses import replace
from unittest import mock

import pytest

from ethernity.crypto import AgeError, age_runtime
from ethernity.crypto.document_identity import doc_id_and_hash_from_ciphertext
from ethernity.crypto.signing import derive_public_key
from ethernity.extensions import recovery
from ethernity.extensions.errors import ExtensionRecoveryError, OrphanAuthFramesError
from ethernity.extensions.recovery import (
    ImportedRecoveryDocument,
    imported_documents_from_recovery_frames,
    recover_chain_entries,
)
from ethernity.jobs.shared import issue_codes
from ethernity.jobs.shared.recovery.planning import RecoveryPlan
from ethernity.jobs.shared.recovery.source_state import LoadedRecoverySource
from tests.support import backups
from tests.unit.jobs.recovery import documents

OTHER_SEED = b"\x77" * 32
UNKNOWN_HASH = "aa" * 32


def imported(
    data: bytes, *, signer: bytes | None = None, label: str = "scan"
) -> ImportedRecoveryDocument:
    auth = (documents.signature(data, signer),) if signer else ()
    doc_id, doc_hash = doc_id_and_hash_from_ciphertext(data)
    return ImportedRecoveryDocument(doc_id, doc_hash, data, auth, label)


def plan(
    root: ImportedRecoveryDocument, *updates: ImportedRecoveryDocument, **options
) -> RecoveryPlan:
    source = LoadedRecoverySource((), (), (root, *updates), None, None)
    return backups.recovery_plan(
        root.ciphertext,
        signing_seed=documents.SEED,
        passphrase="secret",
        loaded_source=source,
        **options,
    )


@pytest.fixture(scope="module")
def root() -> ImportedRecoveryDocument:
    return imported(documents.root(), label="scan0001.pdf")


@pytest.fixture(scope="module")
def first(root) -> ImportedRecoveryDocument:
    return imported(documents.update(root.doc_hash), signer=documents.SEED, label="renamed.pdf")


@pytest.fixture
def decrypt(monkeypatch):
    """Only unwrap the outer envelope. Parsing, signatures and replay use the real code."""
    unwrap = mock.Mock(side_effect=lambda data, **kwargs: data)
    monkeypatch.setattr(recovery, "decrypt_bytes", unwrap)
    return unwrap


def untrusted(request: RecoveryPlan, reason: str) -> dict:
    with pytest.raises(ExtensionRecoveryError) as caught:
        recover_chain_entries(request)
    error = caught.value
    assert error.code == issue_codes.RECOVERY_HEAD_UNTRUSTED
    assert reason in error.message
    return error.details


def test_rejects_more_than_128_documents_before_reassembly() -> None:
    frames = [backups.frame(doc_id=i.to_bytes(8, "big")) for i in range(1, 130)]
    with pytest.raises(ValueError, match="MAX_RECOVERY_DOCUMENTS"):
        imported_documents_from_recovery_frames(frames)


def test_replays_renamed_documents_without_a_directory_layout(root, first, decrypt) -> None:
    result = recover_chain_entries(plan(root, first))
    assert result.selected_extension_index == 1
    assert result.selected_extension_doc_hash == first.doc_hash.hex()
    assert [(entry.path, data) for entry, data in result.extracted] == [("a.txt", b"root!")]
    assert result.manifest.input_origin == "directory"
    assert result.manifest.input_roots == ("reconstructed-state",)


EXACT = "  " + "  ".join(["abandon"] * 11 + ["about"]) + "  "
NORMALIZED = " ".join(EXACT.split())


@pytest.mark.parametrize(
    "original_phrase,update_phrase",
    [(EXACT, EXACT), (NORMALIZED, NORMALIZED), (EXACT, NORMALIZED)],
    ids=["exact", "retry-both", "inconsistent"],
)
def test_whole_chain_uses_one_passphrase_candidate(original_phrase, update_phrase) -> None:
    root = imported(b"locked root")
    update = imported(b"locked update", signer=documents.SEED)
    request = plan(root, update)
    request = replace(request, unlock=replace(request.unlock, resolved_passphrase=EXACT))
    valid = {
        (root.ciphertext, original_phrase): documents.root(),
        (update.ciphertext, update_phrase): documents.update(root.doc_hash),
    }

    def unlock(ciphertext, phrase):
        if (ciphertext, phrase) not in valid:
            raise AgeError(backend="pyrage", detail="Decryption failed")
        return valid[ciphertext, phrase]

    with mock.patch.object(age_runtime, "_decrypt_with_pyrage", side_effect=unlock) as unwrap:
        if original_phrase != update_phrase:
            with pytest.raises(ValueError, match="one consistent passphrase candidate"):
                recover_chain_entries(request)
        else:
            result = recover_chain_entries(request)
            assert result.selected_extension_doc_hash == update.doc_hash.hex()

    candidates = [EXACT] if update_phrase == EXACT else [EXACT, NORMALIZED]
    assert [call.args[:2] for call in unwrap.call_args_list] == [
        (doc.ciphertext, phrase) for phrase in candidates for doc in (root, update)
    ]


def test_reuses_root_selection_decrypt_session(root, first, decrypt) -> None:
    session = recovery.select_root_import_session((root, first), passphrase="secret", debug=False)
    result = recover_chain_entries(plan(root, first, decoded_import_session=session))
    assert result.selected_extension_index == 1
    assert [call.args[0] for call in decrypt.call_args_list] == [root.ciphertext, first.ciphertext]


def test_reverifies_root_auth_signature_at_replay_boundary(root, first, decrypt) -> None:
    request = plan(root, first)
    forged = replace(request.auth_payload, signature=b"\x99" * 64)
    with pytest.raises(ExtensionRecoveryError) as caught:
        recover_chain_entries(replace(request, auth_payload=forged))
    assert caught.value.code == issue_codes.AUTH_SIGNATURE_INVALID


def test_rejects_unexpected_default_head(root, first, decrypt) -> None:
    request = plan(root, first, expected_head_doc_hash=UNKNOWN_HASH)
    details = untrusted(request, "does not match expected head")
    assert details["expected_head_doc_hash"] == UNKNOWN_HASH
    assert details["validated_head_doc_hash"] == first.doc_hash.hex()
    assert details["freshness_scope"] == "supplied_carriers_only"


def test_rejects_identity_not_derived_from_ciphertext(root, first) -> None:
    forged = backups.auth_frame(first.doc_hash, signing_seed=documents.SEED, doc_id=root.doc_id)
    with pytest.raises(ValueError, match="doc_id does not match ciphertext"):
        replace(first, doc_id=root.doc_id, auth_frames=(forged,))
    with pytest.raises(ValueError, match="doc_hash does not match ciphertext"):
        replace(first, doc_hash=b"\xff" * 32, auth_frames=())


def test_rejects_conflicting_main_frames(root, first) -> None:
    frames = [backups.frame(doc.ciphertext, doc_id=root.doc_id) for doc in (root, first)]
    with pytest.raises(ValueError, match="conflicting duplicate frames"):
        imported_documents_from_recovery_frames(frames)


def test_rejects_orphan_auth_frame(root) -> None:
    auth = backups.auth_frame(root.doc_hash, doc_id=b"\xaa" * 8)
    with pytest.raises(OrphanAuthFramesError) as raised:
        imported_documents_from_recovery_frames([auth])
    assert raised.value.doc_ids == (auth.doc_id,)
    assert raised.value.source_label == "content import"


def test_rejects_duplicate_authenticated_index(root, first, decrypt) -> None:
    other = imported(documents.update(root.doc_hash, data=b"other"), signer=documents.SEED)
    details = untrusted(plan(root, first, other), "multiple authenticated extensions for index 1")
    assert details["stage"] == "selection"
    assert details["extension_index"] == 1


@pytest.mark.parametrize("failure_index", [1, 2], ids=["first-update", "middle-update"])
def test_lineage_error_identifies_first_failure_and_last_trusted_head(
    root, first, decrypt, failure_index
):
    broken = imported(
        documents.update(root.doc_hash, index=failure_index, parent=b"\x88" * 32),
        signer=documents.SEED,
    )
    if failure_index == 1:
        chain = (root, broken)
    else:
        latest = imported(
            documents.update(root.doc_hash, index=3, parent=broken.doc_hash, data=b"three"),
            signer=documents.SEED,
        )
        chain = (root, first, broken, latest)

    details = untrusted(plan(*chain), "recovery head could not be trusted")
    assert details["stage"] == "replay"
    assert details["failure_stage"] == "lineage"
    assert (
        details["failure_message"] == "extension parent_doc_hash does not match previous document"
    )
    assert details["failure_head_index"] == failure_index
    assert details["failure_head_doc_hash"] == broken.doc_hash.hex()
    assert details["latest_head_index"] == len(chain) - 1
    assert details["latest_head_doc_hash"] == chain[-1].doc_hash.hex()
    assert details["validated_head_index"] == failure_index - 1
    assert details["validated_head_doc_hash"] == chain[failure_index - 1].doc_hash.hex()
    assert not details["explicit_selection"]


@pytest.mark.parametrize("allow_unsigned", [False, True])
def test_root_only_ignores_broken_later_update(root, first, decrypt, allow_unsigned) -> None:
    bad = imported(first.ciphertext, signer=OTHER_SEED)
    result = recover_chain_entries(
        plan(root, bad, extension_index=0, allow_unsigned=allow_unsigned)
    )
    assert result.selected_extension_index is None
    assert result.selected_extension_doc_hash is None
    assert result.manifest.input_origin == "file"
    assert result.manifest.input_roots == ()
    assert [(entry.path, data) for entry, data in result.extracted] == [("a.txt", b"root")]


def test_rejects_root_index_and_extension_hash_together(root) -> None:
    with pytest.raises(ValueError, match="use either --extension-index or --extension-doc-hash"):
        recover_chain_entries(plan(root, extension_index=0, extension_doc_hash="11" * 32))


def test_unsigned_recovery_cannot_replay_updates(root, first, decrypt) -> None:
    details = untrusted(
        plan(root, first, allow_unsigned=True),
        "unsigned recovery is not supported for extension replay",
    )
    assert details["unsigned_recovery"] is True


@pytest.mark.parametrize("status", ["missing", "skipped"])
def test_updates_require_verified_root_auth(root, first, decrypt, status) -> None:
    request = plan(root, first, auth_status=status)
    if status == "missing":
        request = replace(request, auth_payload=None)
    details = untrusted(request, "requires verified root AUTH")
    assert details["stage"] == "auth"
    assert details["root_auth_status"] == status


def test_earlier_update_is_recoverable_despite_bad_later_signature(root, first, decrypt) -> None:
    later = imported(
        documents.update(root.doc_hash, index=2, parent=first.doc_hash, data=b"root!!"),
        signer=OTHER_SEED,
    )
    result = recover_chain_entries(plan(root, first, later, extension_index=1))
    assert result.selected_extension_index == 1
    assert result.selected_extension_doc_hash == first.doc_hash.hex()
    assert [(entry.path, data) for entry, data in result.extracted] == [("a.txt", b"root!")]


@pytest.mark.parametrize(
    "has_update,index,digest",
    [(True, 2, None), (True, None, UNKNOWN_HASH), (False, 1, None)],
    ids=["index", "hash", "only-root"],
)
def test_missing_selection_names_requested_and_available_heads(
    root, first, decrypt, has_update, index, digest
) -> None:
    updates = (first,) if has_update else ()
    request = plan(root, *updates, extension_index=index, extension_doc_hash=digest)
    name = f"index {index}" if index is not None else f"doc_hash {digest}"
    details = untrusted(request, f"extension {name} was not found")
    assert details["stage"] == "selection"
    assert details["latest_head_index"] == (1 if has_update else None)
    assert details["latest_head_doc_hash"] == (first.doc_hash.hex() if has_update else None)
    assert details["requested_head_index"] == index
    assert details["requested_head_doc_hash"] == digest
    assert details["validated_head_index"] == 0
    assert details["validated_head_doc_hash"] == root.doc_hash.hex()
    assert details["explicit_selection"]


def test_malformed_selected_update_is_not_reported_missing(root, decrypt) -> None:
    bad = imported(b"not an extension document", signer=documents.SEED)
    request = plan(root, bad, extension_doc_hash=bad.doc_hash.hex())
    with pytest.raises(ExtensionRecoveryError) as caught:
        recover_chain_entries(request)
    error = caught.value
    assert error.code == issue_codes.RECOVERY_HEAD_UNTRUSTED
    assert "could not be decoded" in error.message
    assert "was not found" not in error.message
    assert error.details["stage"] == "decode"
    assert error.details["extension_doc_hash"] == bad.doc_hash.hex()
    assert error.details["explicit_selection"]


@pytest.mark.parametrize("fault", ["wrong signer", "selected wrong signer", "malformed"])
def test_authentication_precedes_decryption(root, first, decrypt, fault) -> None:
    bad = imported(first.ciphertext, signer=OTHER_SEED)
    reason = "signing key does not match"
    if fault == "malformed":
        bad = replace(first, auth_frames=(replace(first.auth_frames[0], data=b"\xff"),))
        reason = "imported extension AUTH could not be verified"
    selected = bad.doc_hash.hex() if fault == "selected wrong signer" else None
    details = untrusted(plan(root, bad, extension_doc_hash=selected), reason)
    assert details["stage"] == "auth"
    if selected:
        assert details["extension_doc_hash"] == selected
        assert details["explicit_selection"]
    assert all(call.args[0] != bad.ciphertext for call in decrypt.call_args_list)


def test_direct_decode_checks_auth_before_decryption(first, decrypt) -> None:
    bad = imported(first.ciphertext, signer=OTHER_SEED)
    with pytest.raises(ValueError, match="signing key does not match"):
        recovery.decode_imported_extension_link(
            bad,
            passphrase="secret",
            expected_sign_pub=derive_public_key(documents.SEED),
            debug=False,
        )
    decrypt.assert_not_called()


def test_rejects_another_signed_root_as_an_update(root, decrypt) -> None:
    other = imported(documents.root(b"other"), signer=documents.SEED)
    untrusted(plan(root, other), "did not decode as an extension document")


def test_root_selection_requires_exactly_one_decryptable_root(root, first, decrypt) -> None:
    with pytest.raises(ValueError, match="did not contain a decryptable root backup"):
        recovery.select_root_import_document((first,), passphrase="secret", debug=False)
    with pytest.raises(ValueError, match="contains multiple root backups"):
        recovery.select_root_import_document(
            (root, imported(documents.root(b"other"))), passphrase="secret", debug=False
        )
