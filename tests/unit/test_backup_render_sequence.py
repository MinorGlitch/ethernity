"""Backup documents validate in order and report only completed work."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ethernity.config import AppConfig
from ethernity.core.execution_control import (
    ExecutionControl,
    OperationCancelled,
    execution_session,
)
from ethernity.crypto import sharding
from ethernity.jobs.shared import backup as execution, events, shard_rendering
from ethernity.qr.codec import QrConfig
from ethernity.render.errors import RenderValidationError
from ethernity.render.types import (
    DocumentOrigin,
    RenderedDocumentSummary,
    RenderInputs,
    RenderResult,
)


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
def render_sequence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    origin = DocumentOrigin(kind="root_backup")

    def inputs(doc_type: str, **context: object) -> RenderInputs:
        return RenderInputs(
            frames=(),
            output_path=tmp_path / f"{doc_type}.pdf",
            context=context,
            doc_type=doc_type,
            origin=origin,
            render_qr=False,
            render_fallback=False,
        )

    qr = inputs("main")
    recovery = inputs("recovery")
    kit = inputs("kit_index", inventory_rows=[{"component_id": "root-123"}])

    def render_document(document: RenderInputs) -> RenderResult:
        if document is kit:
            assert document.context["kit_qr_page_count"] == 4
        return RenderResult(
            document_summary=RenderedDocumentSummary(
                output_path=str(document.output_path),
                doc_type=document.doc_type,
                frame_digests=(),
                encoded_payload_count=0,
                physical_qr_count=0,
                page_count=4,
            )
        )

    renderer = Mock(side_effect=render_document)
    validator = Mock()
    shard_renderer = Mock(
        side_effect=lambda shard, **_kwargs: str(
            tmp_path / f"{shard.key_type}-{shard.share_index}.pdf"
        )
    )
    monkeypatch.setattr(execution.backend_dispatch, "render_frames_to_pdf", renderer)
    monkeypatch.setattr(execution, "validate_rendered_pdf_document", validator)
    monkeypatch.setattr(shard_rendering, "render_shard_document", shard_renderer)
    return SimpleNamespace(
        args={
            "qr_inputs": qr,
            "recovery_inputs": recovery,
            "kit_index_inputs": kit,
            "shard_payloads": [],
            "signing_key_shard_payloads": [],
            "doc_id": b"d" * 8,
            "output_dir": str(tmp_path),
            "render_service": Mock(),
            "layout_debug_dir": str(tmp_path / "layout"),
            "qr_payload_codec": "raw",
            "origin": origin,
        },
        renderer=renderer,
        validator=validator,
        shard_renderer=shard_renderer,
        heard=[],
    )


@pytest.mark.parametrize("include_index", (False, True))
def test_render_sequence_validates_documents_and_orders_both_shard_groups(
    render_sequence, include_index: bool
) -> None:
    sequence = render_sequence
    args = sequence.args
    seed, public_key = execution.signing_module.generate_signing_keypair()
    for field, split, secret in (
        ("shard_payloads", sharding.split_passphrase, "test passphrase"),
        ("signing_key_shard_payloads", sharding.split_signing_seed, seed),
    ):
        args[field] = list(
            reversed(
                split(
                    secret,
                    threshold=2,
                    shares=3,
                    doc_hash=b"h" * 32,
                    sign_priv=seed,
                    sign_pub=public_key,
                )
            )
        )
    if not include_index:
        args["kit_index_inputs"] = None

    with events.event_session(sequence.heard.append):
        passphrase_paths, signing_paths = execution._render_all_documents(**args)

    documents = [args["qr_inputs"], args["recovery_inputs"]]
    if include_index:
        documents.append(args["kit_index_inputs"])
    assert [call.args[0] for call in sequence.renderer.call_args_list] == documents
    assert [call.kwargs["inputs"] for call in sequence.validator.call_args_list] == documents
    if include_index:
        assert sequence.validator.call_args.kwargs["expected_text"] == ("root-123",)
    assert [call.args[0].share_index for call in sequence.shard_renderer.call_args_list] == (
        [1, 2, 3] * 2
    )
    assert passphrase_paths == [
        str(Path(args["output_dir"]) / f"passphrase-{i}.pdf") for i in (1, 2, 3)
    ]
    assert signing_paths == [
        str(Path(args["output_dir"]) / f"signing-seed-{i}.pdf") for i in (1, 2, 3)
    ]
    total = len(documents) + 6
    assert sequence.heard == [
        events.Documents(total),
        events.DocumentDone("backup", 1, total),
        events.DocumentDone("guide", 2, total),
        *([events.DocumentDone("inventory", 3, total)] if include_index else []),
        *(events.DocumentDone("sheet", len(documents) + i, total, i, 3) for i in (1, 2, 3)),
        *(
            events.DocumentDone("signing_sheet", len(documents) + 3 + i, total, i, 3)
            for i in (1, 2, 3)
        ),
    ]


def test_failed_validation_stops_rendering_before_reporting_completion(render_sequence) -> None:
    sequence = render_sequence
    sequence.validator.side_effect = [None, RenderValidationError("invalid recovery document")]
    with events.event_session(sequence.heard.append), pytest.raises(RenderValidationError):
        execution._render_all_documents(**sequence.args)
    assert sequence.renderer.call_count == 2
    sequence.shard_renderer.assert_not_called()
    assert sequence.heard == [
        events.Documents(3),
        events.DocumentDone("backup", 1, 3),
    ]


def test_pending_cancellation_stops_before_rendering(render_sequence) -> None:
    sequence = render_sequence
    control = ExecutionControl()
    assert control.request_cancel()
    with (
        execution_session(control),
        events.event_session(sequence.heard.append),
        pytest.raises(OperationCancelled),
    ):
        execution._render_all_documents(**sequence.args)
    sequence.renderer.assert_not_called()
    sequence.shard_renderer.assert_not_called()
    assert sequence.heard == []


def test_a_stop_at_a_checked_page_ends_the_sequence_before_its_document_is_done(
    render_sequence,
) -> None:
    sequence = render_sequence
    control = ExecutionControl()

    def check_two_pages(*, inputs: RenderInputs, **_options: object) -> None:
        events.report_checked_page(inputs.doc_type, 1, 2)
        control.request_cancel()
        events.report_checked_page(inputs.doc_type, 2, 2)

    sequence.validator.side_effect = check_two_pages
    with (
        execution_session(control),
        events.event_session(sequence.heard.append),
        pytest.raises(OperationCancelled),
    ):
        execution._render_all_documents(**sequence.args)

    assert sequence.renderer.call_count == 1
    assert sequence.heard == [events.Documents(3), events.PageChecked("backup", 1, 2)]
