"""Soft hyphens in displayed paths take one terminal cell each."""

from __future__ import annotations

import pytest
from rich.cells import cell_len

from ethernity.tasks.file_summary import display_path


@pytest.mark.parametrize("limit", [4, 12, 24, 40, 56])
def test_soft_hyphens_count_towards_the_limit(limit: int) -> None:
    path = "/tmp/" + "a\u00ad\u00ad" * 30 + "/kit.pdf"
    assert cell_len(display_path(path, max_chars=limit)) <= limit
