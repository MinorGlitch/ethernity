#!/usr/bin/env python3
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

"""Extension document rendering steps."""

from __future__ import annotations

from ethernity.core.bounds import MAX_CIPHERTEXT_BYTES
from ethernity.crypto.signing import encode_auth_payload, sign_auth
from ethernity.encoding.chunking import chunk_payload
from ethernity.encoding.framing import DOC_ID_LEN, VERSION, Frame, FrameType
from ethernity.jobs.add_files.errors import AddFilesWorkflowError
from ethernity.jobs.shared import issue_codes
from ethernity.jobs.shared.events import report_checked_page, report_render_page
from ethernity.qr.capacity import choose_frame_chunk_size
from ethernity.render import backend_dispatch
from ethernity.render.fallback_labels import AUTH_FALLBACK_LABEL, MAIN_FALLBACK_LABEL
from ethernity.render.layout_debug import layout_debug_json_path
from ethernity.render.recovery_meta import build_recovery_meta
from ethernity.render.service import RenderService
from ethernity.render.types import DocumentOrigin, FallbackSection, RenderInputs
from ethernity.render.validation import validate_rendered_pdf_document

from .models import (
    ExtensionOutputSettings,
    ExtensionPublication,
    ExtensionRenderResult,
)


def extension_inputs(
    plan: ExtensionPublication,
    *,
    output_settings: ExtensionOutputSettings,
) -> tuple[RenderInputs, RenderInputs]:
    """Prepare both documents from the same approved extension."""
    if len(plan.encrypted.ciphertext) > MAX_CIPHERTEXT_BYTES:
        raise AddFilesWorkflowError(
            code=issue_codes.EXTENSION_TOO_LARGE,
            message=(
                "extension ciphertext exceeds MAX_CIPHERTEXT_BYTES "
                f"({MAX_CIPHERTEXT_BYTES}): {len(plan.encrypted.ciphertext)} bytes"
            ),
        )

    render_service = RenderService(
        output_settings.config, on_page=report_render_page, on_checked_page=report_checked_page
    )
    origin = DocumentOrigin(
        kind="extension",
        extension_index=plan.prepared.next_index,
        update_mode=plan.encrypted.built.document.header.update_mode,
        root_doc_id=plan.prepared.root_doc_hash[:DOC_ID_LEN].hex(),
    )
    frames, auth_frame, qr_frames, qr_payloads = _build_main_qr_payloads(
        plan,
        output_settings=output_settings,
        render_service=render_service,
    )
    qr_inputs = render_service.qr_inputs(
        qr_frames,
        plan.paths.qr_document_path,
        qr_payloads=qr_payloads,
        layout_debug_json_path=layout_debug_json_path(
            output_settings.layout_debug_dir, "qr_document"
        ),
        origin=origin,
    )
    recovery_inputs = _build_recovery_inputs(
        plan,
        output_settings=output_settings,
        render_service=render_service,
        frames=frames,
        auth_frame=auth_frame,
        origin=origin,
    )

    return qr_inputs, recovery_inputs


def render_extension_documents(
    plan: ExtensionPublication, *, output_settings: ExtensionOutputSettings
) -> ExtensionRenderResult:
    qr_inputs, recovery_inputs = extension_inputs(plan, output_settings=output_settings)
    qr_render_result = backend_dispatch.render_frames_to_pdf(qr_inputs)
    validate_rendered_pdf_document(
        inputs=qr_inputs,
        result=qr_render_result,
        document_label="rendered extension main document",
    )
    recovery_render_result = backend_dispatch.render_frames_to_pdf(recovery_inputs)
    validate_rendered_pdf_document(
        inputs=recovery_inputs,
        result=recovery_render_result,
        document_label="rendered extension recovery document",
    )

    return ExtensionRenderResult(
        recovery_document_fallback_frames=tuple(
            section.frame for section in recovery_inputs.fallback_sections or ()
        ),
        recovery_document_fallback_summary=recovery_render_result.fallback_summary,
    )


def _build_main_qr_payloads(
    plan: ExtensionPublication,
    *,
    output_settings: ExtensionOutputSettings,
    render_service: RenderService,
) -> tuple[list[Frame], Frame, list[Frame], list[bytes | str]]:
    auth_frame = _build_extension_auth_frame(plan, output_settings=output_settings)
    main_chunk_size = choose_frame_chunk_size(
        len(plan.encrypted.ciphertext),
        preferred_chunk_size=output_settings.qr_chunk_size,
        doc_id=plan.encrypted.doc_id,
        frame_type=FrameType.MAIN_DOCUMENT,
        qr_config=output_settings.config.qr_config,
        payload_codec=output_settings.qr_payload_codec,
    )
    frames = list(
        chunk_payload(
            plan.encrypted.ciphertext,
            doc_id=plan.encrypted.doc_id,
            frame_type=FrameType.MAIN_DOCUMENT,
            chunk_size=main_chunk_size,
        )
    )
    qr_frames = [*frames, auth_frame]
    return (
        frames,
        auth_frame,
        qr_frames,
        render_service.build_qr_payloads(qr_frames, codec=output_settings.qr_payload_codec),
    )


def _build_extension_auth_frame(
    plan: ExtensionPublication,
    *,
    output_settings: ExtensionOutputSettings,
) -> Frame:
    auth_signature = sign_auth(
        plan.encrypted.doc_hash,
        sign_pub=output_settings.sign_pub,
        sign_priv=plan.prepared.signing_seed,
    )
    auth_payload = encode_auth_payload(
        plan.encrypted.doc_hash,
        sign_pub=output_settings.sign_pub,
        signature=auth_signature,
    )
    return Frame(
        version=VERSION,
        frame_type=FrameType.AUTH,
        doc_id=plan.encrypted.doc_id,
        index=0,
        total=1,
        data=auth_payload,
    )


def _build_recovery_inputs(
    plan: ExtensionPublication,
    *,
    output_settings: ExtensionOutputSettings,
    render_service: RenderService,
    frames: list[Frame],
    auth_frame: Frame,
    origin: DocumentOrigin,
) -> RenderInputs:
    recovery_meta = build_recovery_meta(
        passphrase=None,
        quorum_threshold=None,
        quorum_shares=None,
        signing_pub=output_settings.sign_pub,
        quorum_label="Root Backup Recovery",
    )
    fallback_sections = [
        FallbackSection(label=AUTH_FALLBACK_LABEL, frame=auth_frame),
        FallbackSection(
            label=MAIN_FALLBACK_LABEL,
            frame=Frame(
                version=VERSION,
                frame_type=FrameType.MAIN_DOCUMENT,
                doc_id=plan.encrypted.doc_id,
                index=0,
                total=1,
                data=plan.encrypted.ciphertext,
            ),
        ),
    ]
    return render_service.recovery_inputs(
        frames,
        plan.paths.recovery_document_path,
        recovery_meta=recovery_meta,
        fallback_sections=fallback_sections,
        layout_debug_json_path=layout_debug_json_path(
            output_settings.layout_debug_dir,
            "recovery_document",
        ),
        origin=origin,
    )
