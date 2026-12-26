"""The largest frame of a backup is printed in no more lines than the format allows.

These cases are slow, and a test file runs on one worker: they have a file of their own so
that no other test waits for them.
"""

from pathlib import Path

import pytest

from ethernity.core.bounds import MAX_FALLBACK_LINES, MAX_MAIN_FRAME_DATA_BYTES
from ethernity.encoding.framing import encode_frame
from ethernity.render.backend_dispatch import plan_document_summary
from tests.rendering import test_fallback_render_bounds as bounds


@pytest.mark.parametrize("paper", bounds._PAPERS)
@pytest.mark.parametrize("design_name", sorted(bounds._recovery_designs()))
def test_largest_main_frame_is_printed_in_no_more_lines_than_the_cap(
    design_name: str, paper: str
) -> None:
    inputs = bounds._recovery_inputs(
        Path("not-written.pdf"),
        design_name=design_name,
        paper_size=bounds._paper(bounds._recovery_designs()[design_name], paper),
        main_bytes=MAX_MAIN_FRAME_DATA_BYTES,
    )
    auth, main = (
        bounds._zbase32_char_count(len(encode_frame(section.frame)))
        for section in inputs.fallback_sections or ()
    )

    summary = plan_document_summary(inputs).fallback_summary

    assert summary is not None
    lines = iter(summary.emitted_fallback_lines)
    while auth > 0:
        auth -= bounds._fallback_payload_char_count(next(lines))
    main_lines = tuple(lines)
    assert auth == 0
    assert sum(map(bounds._fallback_payload_char_count, main_lines)) == main
    assert 10_000 <= len(main_lines) <= MAX_FALLBACK_LINES
