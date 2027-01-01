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

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from unittest import mock

import pytest

from ethernity.crypto.age_policy import RecoveryResourceLimitError
from ethernity.crypto.document_identity import (
    doc_id_and_hash_from_ciphertext,
)
from ethernity.crypto.sharding import split_passphrase
from ethernity.crypto.signing import derive_public_key
from ethernity.encoding.framing import DOC_ID_LEN, Frame, FrameType
from ethernity.extensions import recovery as chain_module
from ethernity.extensions.recovery import recover_chain_entries
from ethernity.jobs.add_files.planning import open_update_source
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.replace import service as replacement_service
from ethernity.jobs.replace.request import ReplacementRecoveryRequest
from ethernity.jobs.shared.events import Event, Phase, event_session
from ethernity.jobs.shared.recovery import inputs, inspection, root_selection
from ethernity.jobs.shared.recovery.inputs import RecoveryInputs, load_shard_frames
from ethernity.jobs.shared.recovery.models import RecoveryInspection
from ethernity.jobs.shared.recovery.planning import (
    RecoveryPlan,
    inspect_from_request,
    plan_from_request,
)
from ethernity.jobs.shared.recovery.session import RecoverySession
from tests import PROJECT_ROOT
from tests.support import backups
from tests.support.backups import small_backup, write_codes
from tests.unit.jobs.recovery import documents

V1_FIXTURE_ROOT = (
    PROJECT_ROOT / "tests" / "fixtures" / "v1_0" / "golden" / "base64" / "file_no_shard"
)
V1_1_SHARDED_EMBEDDED_FIXTURE_ROOT = (
    PROJECT_ROOT / "tests" / "fixtures" / "v1_1" / "golden" / "base64" / "sharded_embedded"
)


def _passphrase_shard_frames(
    *,
    doc_id: bytes,
    doc_hash: bytes,
    passphrase: str = "secret",
) -> list[Frame]:
    sign_pub = derive_public_key(documents.SEED)
    shards = split_passphrase(
        passphrase,
        threshold=2,
        shares=3,
        doc_hash=doc_hash,
        sign_priv=documents.SEED,
        sign_pub=sign_pub,
    )
    return [backups.shard_frame(shard, doc_id=doc_id) for shard in shards[:2]]


def test_direct_custom_passphrase_stays_exact_until_decrypt(tmp_path: Path) -> None:
    exact = "  " + "  ".join(["abandon"] * 11 + ["above"]) + "  "
    document = documents.root()
    pages = write_codes(
        tmp_path / "signed.txt", [backups.frame(document), documents.signature(document)]
    )
    plan = plan_from_request(RecoveryInputs(payloads_file=pages, passphrase=exact))
    assert plan.passphrase == exact


def test_a_second_auth_input_blocks_inspection_and_execution(tmp_path: Path) -> None:
    auth_path = tmp_path / "auth-only.txt"
    lines = (V1_FIXTURE_ROOT / "main_payloads.txt").read_text(encoding="utf-8").splitlines()
    auth_path.write_text([line for line in lines if line.strip()][-1] + "\n", encoding="utf-8")
    root = V1_1_SHARDED_EMBEDDED_FIXTURE_ROOT
    request = RecoveryInputs(
        payloads_file=root / "main_payloads.txt",
        recovery_payload_files=[root / "shard_payloads_threshold.txt"],
        auth_payloads_file=auth_path,
    )

    result = inspect_from_request(request)
    assert not result.unlock.satisfied
    assert result.unlock.resolved_passphrase is None
    assert "AUTH_PAYLOAD_MULTIPLE" in {issue.code for issue in result.blocking_issues}
    with pytest.raises(ValueError, match="multiple auth payloads provided"):
        plan_from_request(request)


def test_extension_sheets_unlock_the_root_and_replay_the_imported_chain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = documents.root()
    root_id, root_hash = doc_id_and_hash_from_ciphertext(root)
    extension = documents.update(root_hash)
    extension_id, extension_hash = doc_id_and_hash_from_ciphertext(extension)
    pages = [
        backups.frame(root),
        documents.signature(root),
        backups.frame(extension),
        documents.signature(extension),
    ]
    sheets = _passphrase_shard_frames(doc_id=extension_id, doc_hash=extension_hash)
    request = RecoveryInputs(
        payloads_file=write_codes(tmp_path / "pages.txt", pages),
        recovery_payload_files=[write_codes(tmp_path / "sheets.txt", sheets)],
    )
    monkeypatch.setattr(chain_module, "decrypt_bytes", lambda data, **kwargs: data)

    checked = inspect_from_request(request)
    assert (checked.doc_id, checked.doc_hash) == (root_id, root_hash)
    assert checked.auth_status == "verified"
    assert checked.shard_frames == tuple(sheets)
    assert checked.unlock.mode == "shards"
    assert checked.unlock.satisfied
    assert checked.unlock.resolved_passphrase == "secret"
    assert checked.unlock.validated_shard_count == 2
    assert checked.unlock.required_shard_threshold == 2
    assert checked.unlock.shard_share_count == 3

    plan = plan_from_request(request)
    assert (plan.doc_id, plan.doc_hash) == (root_id, root_hash)
    assert plan.passphrase == "secret"
    assert plan.shard_frames == tuple(sheets)
    assert len(plan.import_documents) == 2
    result = recover_chain_entries(plan)
    assert result.selected_extension_index == 1
    assert result.selected_extension_doc_hash == extension_hash.hex()
    assert [(entry.path, data) for entry, data in result.extracted] == [("a.txt", b"root!")]


def test_both_shard_file_readers_report_invalid_qr_payloads(tmp_path: Path) -> None:
    path = tmp_path / "invalid-shard-payloads.txt"
    path.write_text("not-a-valid-shard-payload\n", encoding="utf-8")
    with pytest.raises(ValueError, match="QR payload"):
        load_shard_frames([path], [])
    with pytest.raises(ValueError, match="QR payload"):
        replacement_service._signing_key_shard_frames_from_args(
            ReplacementRecoveryRequest(signing_key_recovery_payload_files=[path]),
        )


def test_build_recovery_plan_requires_auth_even_with_shards_in_strict_mode(tmp_path: Path) -> None:
    main = backups.frame(b"ciphertext")
    shard = backups.frame(b"shard", frame_type=FrameType.KEY_DOCUMENT, doc_id=b"\x11" * DOC_ID_LEN)
    request = RecoveryInputs(
        payloads_file=write_codes(tmp_path / "pages.txt", [main]),
        recovery_payload_files=[write_codes(tmp_path / "sheets.txt", [shard])],
    )
    with pytest.raises(ValueError, match="missing auth"):
        plan_from_request(request)


def test_inspection_requires_auth_even_with_shards(tmp_path: Path) -> None:
    main = backups.frame(b"ciphertext")
    shard = backups.frame(b"invalid shard", frame_type=FrameType.KEY_DOCUMENT, doc_id=main.doc_id)
    result = inspect_from_request(
        RecoveryInputs(
            payloads_file=write_codes(tmp_path / "pages.txt", [main]),
            recovery_payload_files=[write_codes(tmp_path / "sheets.txt", [shard])],
        )
    )
    assert "AUTH_PAYLOAD_MISSING" in [issue.code for issue in result.blocking_issues]
    assert not result.unlock.satisfied
    assert result.unlock.resolved_passphrase is None


@dataclass
class ImportedChainInputs:
    frames: list[Frame]
    auth_frames: list[Frame]
    shard_frames: list[Frame]
    decrypt: mock.Mock


@pytest.fixture
def imported_chain(monkeypatch: pytest.MonkeyPatch) -> ImportedChainInputs:
    root = documents.root()
    _, root_hash = doc_id_and_hash_from_ciphertext(root)
    extension = documents.update(root_hash)
    chain = ImportedChainInputs(
        frames=[backups.frame(extension), backups.frame(root)],
        auth_frames=[documents.signature(extension), documents.signature(root)],
        shard_frames=[],
        decrypt=mock.Mock(side_effect=lambda data, *, passphrase, debug=False: data),
    )
    monkeypatch.setattr(
        "ethernity.jobs.shared.recovery.inputs.load_recovery_frames",
        lambda *args, **kwargs: (chain.frames, "Recovery input", "inline"),
    )
    monkeypatch.setattr(
        "ethernity.jobs.shared.recovery.inputs.load_extra_auth_frames",
        lambda *args, **kwargs: chain.auth_frames,
    )
    monkeypatch.setattr(
        "ethernity.jobs.shared.recovery.inputs.load_shard_frames",
        lambda *args, **kwargs: chain.shard_frames,
    )
    monkeypatch.setattr("ethernity.extensions.recovery.decrypt_bytes", chain.decrypt)
    return chain


def _add_extension_shards(chain: ImportedChainInputs) -> None:
    extension = chain.frames[0]
    _, doc_hash = doc_id_and_hash_from_ciphertext(extension.data)
    chain.shard_frames.extend(_passphrase_shard_frames(doc_id=extension.doc_id, doc_hash=doc_hash))


@pytest.mark.parametrize("inspect_only", [False, True], ids=["execution", "inspection"])
@pytest.mark.parametrize("use_shards", [False, True], ids=["passphrase", "extension-shards"])
def test_root_selection_preserves_sources_and_decoded_session(
    imported_chain: ImportedChainInputs, inspect_only: bool, use_shards: bool
) -> None:
    if use_shards:
        _add_extension_shards(imported_chain)
    request = RecoveryInputs(passphrase=None if use_shards else "secret")
    result = inspect_from_request(request) if inspect_only else plan_from_request(request)
    root = imported_chain.frames[1]
    assert (result.doc_id, result.doc_hash) == doc_id_and_hash_from_ciphertext(root.data)
    assert result.auth_status == "verified"
    assert result.main_frames == (root,)
    assert result.auth_frames == (imported_chain.auth_frames[1],)
    assert result.shard_frames == tuple(imported_chain.shard_frames)
    session = result.decoded_import_session
    assert session is not None
    assert session.root_document.doc_id == root.doc_id
    assert imported_chain.decrypt.call_count == 2
    if isinstance(result, RecoveryPlan):
        recovered = recover_chain_entries(result)
        assert [(entry.path, data) for entry, data in recovered.extracted] == [("a.txt", b"root!")]
        assert result.passphrase == "secret"
        assert {document.doc_id for document in result.import_documents} == {
            frame.doc_id for frame in imported_chain.frames
        }
    else:
        assert isinstance(result, RecoveryInspection)
        assert result.loaded_source.recovery_frames == tuple(imported_chain.frames)
        assert result.loaded_source.extra_auth_frames == tuple(imported_chain.auth_frames)
        assert result.unlock.satisfied
        assert result.unlock.mode == ("shards" if use_shards else "passphrase")
        assert result.unlock.resolved_passphrase == "secret"
    assert imported_chain.decrypt.call_count == 2


@pytest.mark.parametrize(
    ("failure", "code"),
    [
        ("missing", "PASSPHRASE_REQUIRED"),
        ("passphrase", "UNLOCK_FAILED"),
        ("shards", "PASSPHRASE_SHARDS_INVALID"),
        ("ambiguous", "UNLOCK_FAILED"),
    ],
)
def test_selection_failures_are_inspection_blockers_and_execution_errors(
    imported_chain: ImportedChainInputs, failure: str, code: str
) -> None:
    passphrase = None
    if failure == "passphrase":
        passphrase = "wrong"
        imported_chain.decrypt.side_effect = ValueError("decryption failed")
    elif failure == "shards":
        _add_extension_shards(imported_chain)
        imported_chain.shard_frames[:] = [replace(imported_chain.shard_frames[0], data=b"invalid")]
    elif failure == "ambiguous":
        passphrase = "secret"
        second_root = documents.root(b"other backup")
        imported_chain.frames[0] = backups.frame(second_root)
        imported_chain.auth_frames[0] = documents.signature(second_root)
    request = RecoveryInputs(passphrase=passphrase)
    inspection = inspect_from_request(request)
    assert not inspection.unlock.satisfied
    assert inspection.unlock.resolved_passphrase is None
    assert inspection.decoded_import_session is None
    assert inspection.loaded_source.recovery_frames == tuple(imported_chain.frames)
    assert inspection.loaded_source.extra_auth_frames == tuple(imported_chain.auth_frames)
    assert inspection.shard_frames == tuple(imported_chain.shard_frames)
    issue = next(issue for issue in inspection.blocking_issues if issue.code == code)
    assert issue.details == {
        "stage": "root_selection",
        "main_document_count": 2,
        "candidate_doc_ids": sorted(frame.doc_id.hex() for frame in imported_chain.frames),
    }
    with pytest.raises(ValueError):
        plan_from_request(request)


@pytest.mark.parametrize("inspect_only", [False, True], ids=["execution", "inspection"])
@pytest.mark.parametrize("use_shards", [False, True], ids=["passphrase", "extension-shards"])
def test_root_selection_never_swallows_resource_limits(
    imported_chain: ImportedChainInputs, inspect_only: bool, use_shards: bool
) -> None:
    if use_shards:
        _add_extension_shards(imported_chain)
    error = RecoveryResourceLimitError("recovery budget exceeded")
    imported_chain.decrypt.side_effect = error
    request = RecoveryInputs(passphrase=None if use_shards else "secret")
    recover = inspect_from_request if inspect_only else plan_from_request
    with pytest.raises(RecoveryResourceLimitError) as raised:
        recover(request)
    assert raised.value is error


def test_shared_session_reuses_import_authentication_and_replay(
    imported_chain, monkeypatch
) -> None:

    load = mock.Mock(wraps=inputs.load_recovery_frames)
    import_docs = mock.Mock(wraps=root_selection.import_recovery_documents)
    authenticate = mock.Mock(wraps=inspection.resolve_auth_payload)
    parse_root = mock.Mock(wraps=chain_module._decode_root_plaintext)
    replay = mock.Mock(wraps=chain_module.recover_chain_entries)
    monkeypatch.setattr(inputs, "load_recovery_frames", load)
    monkeypatch.setattr(root_selection, "import_recovery_documents", import_docs)
    monkeypatch.setattr(inspection, "resolve_auth_payload", authenticate)
    monkeypatch.setattr(chain_module, "_decode_root_plaintext", parse_root)
    monkeypatch.setattr(chain_module, "recover_chain_entries", replay)
    session = RecoverySession()
    request = RecoveryInputs(passphrase="secret")
    inspected = inspect_from_request(request, session=session)
    plan = plan_from_request(request, output_path=Path("first"), session=session)
    assert plan.unlock is inspected.unlock
    first = session.recover_chain(plan)
    second_plan = plan_from_request(request, output_path=Path("second"), session=session)
    assert session.recover_chain(second_plan) is first
    assert [(entry.path, data) for entry, data in first.extracted] == [("a.txt", b"root!")]
    assert load.call_count == import_docs.call_count == authenticate.call_count == 1
    assert parse_root.call_count == replay.call_count == 1
    assert imported_chain.decrypt.call_count == 2

    with pytest.raises(ValueError):
        session.recover_chain(replace(plan, expected_head_doc_hash="00" * 32))
    assert replay.call_count == 2


def test_source_authentication_survives_adding_passphrase_but_not_policy_change(
    imported_chain, monkeypatch
) -> None:

    imported_chain.frames[:] = imported_chain.frames[1:]
    imported_chain.auth_frames[:] = imported_chain.auth_frames[1:]
    authenticate = mock.Mock(wraps=inspection.resolve_auth_payload)
    monkeypatch.setattr(inspection, "resolve_auth_payload", authenticate)
    session = RecoverySession()
    request = RecoveryInputs()
    initial = inspect_from_request(request, session=session)
    assert initial.auth_status == "verified"
    assert not initial.unlock.satisfied
    plan = plan_from_request(request.model_copy(update={"passphrase": "secret"}), session=session)
    assert plan.auth_payload is initial.auth_payload
    assert authenticate.call_count == 1
    plan_from_request(
        request.model_copy(update={"passphrase": "secret"}), allow_unsigned=True, session=session
    )
    assert authenticate.call_count == 2


def test_shared_session_does_not_reuse_decryption_for_changed_passphrase(imported_chain) -> None:

    session = RecoverySession()
    request = RecoveryInputs(passphrase="secret")
    plan = plan_from_request(request, session=session)
    session.recover_chain(plan)
    imported_chain.decrypt.side_effect = ValueError("wrong passphrase")
    with pytest.raises(ValueError):
        plan_from_request(request.model_copy(update={"passphrase": "wrong"}), session=session)
    assert imported_chain.decrypt.call_count == 4


def test_shared_session_rescans_changed_carrier_and_rejects_changed_during_read(
    imported_chain, monkeypatch, tmp_path
) -> None:

    path = tmp_path / "backup.pdf"
    path.write_bytes(b"original")
    session = RecoverySession()
    request = RecoveryInputs(source_paths=[path], passphrase="secret")
    load = mock.Mock(wraps=inputs.load_recovery_frames)
    monkeypatch.setattr(inputs, "load_recovery_frames", load)
    plan_from_request(request, session=session)
    plan_from_request(request, session=session)
    assert load.call_count == 1
    path.write_bytes(b"changed")
    plan_from_request(request, session=session)
    assert load.call_count == 2

    def change_while_reading(*args, **kwargs):
        path.write_bytes(b"changed during decode")
        return imported_chain.frames, "Scan", str(path)

    path.write_bytes(b"third input")
    load.side_effect = change_while_reading
    with pytest.raises(ValueError, match="changed while they were being read"):
        plan_from_request(request, session=session)


def test_restore_add_files_and_replacement_share_matching_preparation(
    imported_chain, monkeypatch, tmp_path: Path
) -> None:
    session = RecoverySession()
    source = ("complete-backup.pdf",)
    request = RecoveryInputs(source_paths=source, passphrase="secret")
    scan = mock.Mock(wraps=inputs.load_recovery_frames)
    replay = mock.Mock(wraps=chain_module.recover_chain_entries)
    monkeypatch.setattr(inputs, "load_recovery_frames", scan)
    monkeypatch.setattr(chain_module, "recover_chain_entries", replay)
    plan = plan_from_request(request, session=session)
    restored = session.recover_chain(plan)
    update = AddFilesRequest(
        inputs=RecoveryInputs(source_paths=[Path(source[0])], passphrase="secret"),
        allow_stale_head=True,
    )
    update.use_recovery_session(session)
    added = open_update_source(update)
    assert added.chain is restored.validated_chain
    generate = mock.Mock(return_value=((), ()))
    monkeypatch.setattr(replacement_service, "publish_shards", generate)
    replacement = ReplacementRecoveryRequest(
        inputs=RecoveryInputs(source_paths=update.inputs.source_paths, passphrase="secret"),
        allow_stale_head=True,
        output_dir=tmp_path / "replacement",
    )
    replacement.use_recovery_session(session)
    replaced = replacement_service.replace_recovery_docs(replacement)
    assert replaced.doc_hash == added.trust.doc_hash == plan.doc_hash
    assert added.signing_seed == restored.manifest.signing_seed
    assert replaced.selected_extension_doc_hash == restored.selected_extension_doc_hash
    shards, signing_shards = generate.call_args.args
    assert not signing_shards
    assert all(shard.sign_pub == added.trust.sign_pub for shard in shards)
    assert scan.call_count == replay.call_count == 1
    assert imported_chain.decrypt.call_count == 2


@pytest.fixture
def frame_loads(monkeypatch) -> mock.Mock:
    load = mock.Mock(wraps=inputs.load_recovery_frames)
    monkeypatch.setattr(inputs, "load_recovery_frames", load)
    return load


def test_the_frames_of_a_source_stay_when_its_documents_can_not_be_assembled(
    frame_loads: mock.Mock, tmp_path: Path
) -> None:
    pages = small_backup().signed
    path = write_codes(tmp_path / "pages.txt", (*pages[1:], small_backup().sheets()[0]))
    request = RecoveryInputs(payloads_file=path)
    session = RecoverySession()

    for _ in range(2):
        with pytest.raises(ValueError):
            session.load_source(request)
        kept = session.source_frames(request)
        assert [frame.frame_type for frame in kept[-2:]] == [
            FrameType.AUTH,
            FrameType.KEY_DOCUMENT,
        ]
        assert kept[:-1] == pages[1:]

    assert frame_loads.call_count == 1


def test_a_source_is_assembled_from_the_frames_that_were_read_first(
    frame_loads: mock.Mock, tmp_path: Path
) -> None:
    request = RecoveryInputs(payloads_file=write_codes(tmp_path / "p.txt", small_backup().signed))
    session = RecoverySession()

    frames = session.source_frames(request)
    loaded = session.load_source(request)

    assert loaded == RecoverySession().load_source(request)
    assert loaded.frames is frames is session.source_frames(request)
    assert frame_loads.call_count == 2  # Once for each session.


def test_the_frames_are_read_again_when_the_source_changes(
    frame_loads: mock.Mock, tmp_path: Path
) -> None:
    pages = small_backup().signed
    path = write_codes(tmp_path / "pages.txt", pages[1:])
    request = RecoveryInputs(payloads_file=path)
    session = RecoverySession()
    with pytest.raises(ValueError):
        session.load_source(request)

    write_codes(path, pages)

    assert len(session.load_source(request).documents) == 1
    assert session.source_frames(request) == pages
    session.source_frames(request, allow_unsigned=True)
    assert frame_loads.call_count == 3


def test_frames_that_can_not_be_read_are_not_kept(frame_loads: mock.Mock, tmp_path: Path) -> None:
    path = tmp_path / "pages.txt"
    path.write_text("to be or not to be\n", encoding="utf-8")
    request = RecoveryInputs(payloads_file=path)
    session = RecoverySession()

    for _ in range(2):
        with pytest.raises(ValueError):
            session.source_frames(request)

    assert frame_loads.call_count == 2


def test_a_source_reports_the_same_phases_in_the_same_order(tmp_path: Path) -> None:
    signed = small_backup().signed
    request = RecoveryInputs(
        payloads_file=write_codes(tmp_path / "pages.txt", signed[:-1]),
        auth_payloads_file=write_codes(tmp_path / "signature.txt", signed[-1:]),
    )
    apart: list[Event] = []
    whole: list[Event] = []

    with event_session(whole.append):
        inputs.load_recovery_frames(request, allow_unsigned=False, include_recovery_sheets=True)
        inputs.load_extra_auth_frames(request, allow_unsigned=False)
    with event_session(apart.append):
        RecoverySession().load_source(request)

    assert apart == whole == [Phase.SOURCE, Phase.AUTHENTICATION]


def test_a_signature_that_can_not_be_read_leaves_the_frames(
    frame_loads: mock.Mock, tmp_path: Path
) -> None:
    signature = tmp_path / "signature.txt"
    signature.write_text("no signature\n", encoding="utf-8")
    request = RecoveryInputs(
        payloads_file=write_codes(tmp_path / "pages.txt", small_backup().original.pages),
        auth_payloads_file=signature,
    )
    session = RecoverySession()

    with pytest.raises(ValueError):
        session.load_source(request)

    assert session.source_frames(request) == small_backup().original.pages
    assert frame_loads.call_count == 1
