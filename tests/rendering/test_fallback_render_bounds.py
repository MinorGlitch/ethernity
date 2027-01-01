"""Maximum-size text recovery for both first-page policies on compact paper."""

from dataclasses import replace

import pytest

from ethernity.core.bounds import MAX_FALLBACK_LINES, MAX_MAIN_FRAME_DATA_BYTES
from ethernity.encoding.framing import encode_frame
from ethernity.encoding.zbase32 import encode_zbase32
from ethernity.render.backend_dispatch import plan_document_summary
from tests.support.documents import sample_document
from tests.support.samples import A5


@pytest.mark.parametrize("design", ("forge", "sentinel"))
def test_largest_frame_fits_without_losing_fallback_text(tmp_path, design):
    sample = sample_document(tmp_path / "guide.pdf", design, "recovery", A5)
    auth, main = sample.fallback_sections
    main = replace(main, frame=replace(main.frame, data=b"m" * MAX_MAIN_FRAME_DATA_BYTES))
    inputs = replace(sample, frames=(auth.frame, main.frame), fallback_sections=(auth, main))

    summary = plan_document_summary(inputs).fallback_summary
    assert summary.fully_consumed and summary.consumed_section_count == 2
    lines = iter(summary.emitted_fallback_lines)
    for section in (auth, main):
        expected = encode_zbase32(encode_frame(section.frame))
        offset = 0
        count = 0
        while offset < len(expected):
            payload = next(lines).replace(" ", "").replace("-", "")
            assert payload and expected.startswith(payload, offset)
            offset += len(payload)
            count += 1
        assert count <= MAX_FALLBACK_LINES
        if section is main:
            assert count >= 10_000
    assert next(lines, None) is None
