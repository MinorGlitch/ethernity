"""The largest frame of a backup is printed in no more lines than the format allows.

These cases are slow.
"""

import pytest

from ethernity.core.bounds import MAX_FALLBACK_LINES, MAX_MAIN_FRAME_DATA_BYTES
from ethernity.encoding.framing import encode_frame
from ethernity.render.backend_dispatch import plan_document_summary
from tests.rendering.fallback_lines import characters_in, characters_of, long_recovery
from tests.support.samples import RECOVERY_DESIGNS, RECOVERY_PAPERS


@pytest.mark.parametrize("paper", RECOVERY_PAPERS)
@pytest.mark.parametrize("design", sorted(RECOVERY_DESIGNS))
def test_largest_main_frame_is_printed_in_no_more_lines_than_the_cap(
    design: str, paper: str
) -> None:
    inputs = long_recovery(design, paper, main_bytes=MAX_MAIN_FRAME_DATA_BYTES)
    auth, main = (
        characters_of(len(encode_frame(section.frame)))
        for section in inputs.fallback_sections or ()
    )

    summary = plan_document_summary(inputs).fallback_summary

    assert summary is not None
    lines = iter(summary.emitted_fallback_lines)
    while auth > 0:
        auth -= characters_in(next(lines))
    main_lines = tuple(lines)
    assert auth == 0
    assert sum(map(characters_in, main_lines)) == main
    assert 10_000 <= len(main_lines) <= MAX_FALLBACK_LINES
