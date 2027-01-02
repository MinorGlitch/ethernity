"""Backup documents validate in order and report only completed work."""

from dataclasses import replace
from pathlib import Path
from random import Random

import pytest

from ethernity.app.desk.printing.page_plan import count_backup
from ethernity.config import AppConfig
from ethernity.core.execution_control import (
    ExecutionControl,
    OperationCancelled,
    execution_session,
)
from ethernity.crypto import age_runtime, decrypt_bytes, sharding
from ethernity.encoding.chunking import reassemble_payload
from ethernity.encoding.framing import FrameType
from ethernity.formats.document_codec import decode_backup_document, extract_payloads
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.backup.service import create_backup
from ethernity.jobs.shared import backup as execution, events
from ethernity.jobs.shared.recovery.frame_inputs import frame_from_scanned_payload
from ethernity.jobs.shared.recovery.inputs import load_shard_frames
from ethernity.qr.codec import QrConfig
from ethernity.qr.scan import scan_qr_payloads
from ethernity.render.errors import RenderValidationError
from ethernity.render.types import RenderInputs, RenderResult
from tests.support.backups import SETTINGS, encrypt_quickly


@pytest.mark.parametrize("requested", (1024, 2048))
def test_qr_reduction_reports_the_effective_size_only_when_needed(requested: int) -> None:
    config = AppConfig(
        design_name="sentinel",
        paper_size="A4",
        qr_config=QrConfig(error="H"),
        qr_chunk_size=requested,
    )
    heard: list[events.Event] = []
    with events.event_session(heard.append):
        size = execution._backup_qr_chunk_size(b"x" * 5000, config, b"d" * 8, "raw")

    if requested == 1024:
        assert size == requested
        assert heard == []
    else:
        assert 0 < size < requested
        assert heard == [events.QrReduced(requested, size, 5000)]


@pytest.fixture
def backup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> BackupRequest:
    # Exercise the actual PDFs and staged credential checks without paying for key derivation.
    monkeypatch.setattr(age_runtime, "_encrypt_with_pyrage", encrypt_quickly)
    note = tmp_path / "sub" / "note.bin"
    note.parent.mkdir()
    note.write_bytes(Random(7).randbytes(1800))
    return BackupRequest(
        input_paths=[note],
        base_dir=tmp_path,
        config_path=SETTINGS,
        output_dir=tmp_path / "saved",
        qr_chunk_size=200,
        recovery_method="custom_shards",
        shard_threshold=3,
        signing_key_mode="sharded",
        signing_key_shard_threshold=1,
        signing_key_shard_count=2,
        passphrase_words=18,
    )


@pytest.mark.slow
def test_backup_reports_checked_pages_and_publishes_the_chosen_quorums(
    backup: BackupRequest,
) -> None:
    plan = count_backup(backup).plan
    assert plan is not None
    heard: list[events.Event] = []
    with events.event_session(heard.append):
        result = create_backup(backup)

    assert events.LoadedFiles((("sub/note.bin", 1800),)) in heard
    assert result.qr_path.parent.parent == backup.output_dir
    assert [doc.kind for doc in result.documents] == [
        "backup",
        "guide",
        "inventory",
        "sheet",
        "sheet",
        "sheet",
        "signing_sheet",
        "signing_sheet",
    ]
    assert [(item.kind, item.pages) for item in result.documents] == [
        (doc.kind, doc.pages) for doc in plan.documents
    ]
    codes = scan_qr_payloads([result.qr_path])
    assert len(codes) == plan.documents[0].codes
    sheets = [
        sharding.decode_shard_payload(frame.data)
        for frame in load_shard_frames([], result.shard_paths)
    ]
    phrase = sharding.recover_passphrase(sheets)
    assert len(phrase.split()) == 18
    assert [sheet.threshold for sheet in sheets] == [3, 3, 3]
    signing = load_shard_frames([], result.signing_key_shard_paths)
    assert [sharding.decode_shard_payload(frame.data).threshold for frame in signing] == [1, 1]

    frames = [frame_from_scanned_payload(code) for code in codes]
    ciphertext = reassemble_payload([f for f in frames if f.frame_type == FrameType.MAIN_DOCUMENT])
    manifest, payload = decode_backup_document(decrypt_bytes(ciphertext, passphrase=phrase))
    assert manifest.input_origin == "file" and manifest.input_roots == ()
    assert not manifest.sealed
    [(entry, contents)] = extract_payloads(manifest, payload)
    source = backup.input_paths[0]
    assert entry.path == "sub/note.bin"
    assert entry.mtime == int(source.stat().st_mtime)
    assert contents == source.read_bytes()

    total = len(result.documents)
    assert events.Documents(total) in heard
    completed = [event for event in heard if isinstance(event, events.DocumentDone)]
    assert [(e.kind, e.current, e.total, e.number, e.share_count) for e in completed] == [
        (doc.kind, index, total, doc.number, doc.total)
        for index, doc in enumerate(plan.documents, 1)
    ]
    pages = [event for event in heard if isinstance(event, events.PageDrawn | events.PageChecked)]
    expected = []
    for doc in result.documents:
        assert doc.pages is not None
        expected.extend(events.PageDrawn(doc.kind, n, doc.pages) for n in range(doc.pages + 1))
        expected.extend(events.PageChecked(doc.kind, n, doc.pages) for n in range(1, doc.pages + 1))
    assert pages == expected
    assert [event for event in heard if isinstance(event, events.SheetRead | events.KeyCheck)] == [
        events.SheetRead(1, 3, 1),
        events.SheetRead(2, 3, 2),
        events.SheetRead(3, 3, 3),
        events.KeyCheck.KEY,
        events.KeyCheck.OPEN,
    ]
    assert heard[-1] is events.Phase.SAVE


@pytest.mark.slow
def test_inventory_missing_a_component_prevents_publication(
    backup: BackupRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    draw = execution.backend_dispatch.render_frames_to_pdf

    def omit_row(inputs: RenderInputs) -> RenderResult:
        if inputs.doc_type == "kit_index":
            rows = inputs.context["inventory_rows"]
            assert isinstance(rows, list)
            inputs = replace(inputs, context={**inputs.context, "inventory_rows": rows[:-1]})
        return draw(inputs)

    monkeypatch.setattr(execution.backend_dispatch, "render_frames_to_pdf", omit_row)
    heard: list[events.Event] = []
    with (
        events.event_session(heard.append),
        pytest.raises(RenderValidationError, match="SIGNING-SHARD-02"),
    ):
        create_backup(backup)
    assert [e.kind for e in heard if isinstance(e, events.DocumentDone)] == ["backup", "guide"]
    assert backup.output_dir is not None and not list(backup.output_dir.iterdir())


@pytest.mark.slow
@pytest.mark.parametrize("stop", [events.Phase.RENDER, events.PageChecked("backup", 1, 2)])
def test_stop_before_or_during_rendering_discards_staging(
    backup: BackupRequest, stop: events.Event
) -> None:
    control = ExecutionControl()
    heard: list[events.Event] = []

    def cancel(event: events.Event) -> None:
        heard.append(event)
        if event == stop:
            assert control.request_cancel()

    with (
        execution_session(control),
        events.event_session(cancel),
        pytest.raises(OperationCancelled),
    ):
        create_backup(backup)
    assert heard[-1] == stop
    assert not any(isinstance(event, events.DocumentDone) for event in heard)
    assert backup.output_dir is not None and not list(backup.output_dir.iterdir())
