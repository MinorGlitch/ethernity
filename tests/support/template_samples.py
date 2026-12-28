"""Inputs shared by the template document, shard, and recovery matrices."""

from dataclasses import replace
from pathlib import Path

from ethernity.encoding.framing import VERSION, Frame, FrameType
from ethernity.page_sizes import PAPER_SIZES, PaperSize
from ethernity.render.designs import list_design_definitions
from ethernity.render.recovery_meta import build_recovery_meta
from ethernity.render.types import DocumentOrigin, FallbackSection, RenderInputs, ShardPosition

DESIGNS = tuple(list_design_definitions())

A4, LETTER, A5 = PAPER_SIZES["A4"], PAPER_SIZES["LETTER"], PAPER_SIZES["A5"]
LAID_OUT_PAPERS = (
    A4,
    LETTER,
    # The part of a page that A4 and Letter have in common.
    PaperSize("A4_BY_LETTER", "A4 wide, Letter high", 210, 279.4),
    PaperSize("CUSTOM", "Custom", 260, 360),
    A5,
)
# Paper that every design prints with its compact layout, though it is larger than A5.
NARROW_PAPER = PaperSize("CUSTOM", "Custom", 190, 285)
# Paper that is larger than the drawing of every design: a row of fallback text is longer on it.
LARGE_PAPER = PaperSize("CUSTOM", "Custom", 250, 353)
# The papers of the program, and one that is narrower and one that is larger than A4.
PRINTED_PAPERS = (A4, A5, LETTER, NARROW_PAPER, LARGE_PAPER)


def inputs_for(
    tmp_path: Path,
    design: str,
    kind: str,
    *,
    size: PaperSize = LAID_OUT_PAPERS[0],
    payload_size: int = 400,
    phrase: str | None = "alpha bravo charlie",
) -> RenderInputs:
    shard = kind in ("shard", "signing_key_shard")
    frame = Frame(
        VERSION,
        FrameType.KEY_DOCUMENT if shard else FrameType.MAIN_DOCUMENT,
        b"\x88" * 8,
        0,
        1,
        b"s" * payload_size,
    )
    return RenderInputs(
        frames=() if kind == "kit_index" else (frame,),
        output_path=tmp_path / "document.pdf",
        design_name=design,
        doc_type=kind,
        page_size=size,
        origin=DocumentOrigin(kind="root_backup"),
        context={
            "created_timestamp_utc": "2026-07-06 12:00 UTC",
            "doc_id": "88" * 8,
        },
        shard=ShardPosition(index=1, total=3, threshold=2) if shard else None,
        render_qr=kind in ("main", "kit", "shard", "signing_key_shard"),
        render_fallback=kind == "recovery" or shard,
        recovery_meta=build_recovery_meta(
            passphrase=phrase, quorum_threshold=2, quorum_shares=3, signing_pub=b"\x31" * 32
        )
        if kind == "recovery"
        else None,
        fallback_sections=(FallbackSection("SHARD PAYLOAD" if shard else "MAIN FRAME", frame),)
        if kind == "recovery" or shard
        else (),
    )


def with_codes(inputs: RenderInputs, count: int) -> RenderInputs:
    """Return the inputs of a backup or a kit with this many frames, and so this many QR codes.

    The codes repeat the ones of the inputs, whatever the count is: a drawn code can be reused.
    """
    frames, payloads = inputs.frames, inputs.encoded_payloads()
    made = tuple(replace(frames[i % len(frames)], index=i, total=count) for i in range(count))
    repeated = tuple(payloads[i % len(payloads)] for i in range(count))
    return replace(inputs, frames=made, qr_payloads=repeated)
