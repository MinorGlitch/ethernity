"""A visible change must fail review without rewriting the approved picture."""

from pathlib import Path

import pytest

from tests.support.snapshots import assert_svg_snapshot


def test_a_changed_cell_fails_and_keeps_both_pictures(tmp_path: Path) -> None:
    baseline = tmp_path / "panel.svg"
    approved = '<svg id="terminal-12-cell">locked</svg>\n'
    baseline.write_text(approved, encoding="utf-8")

    assert_svg_snapshot(approved.replace("12", "34"), baseline, update=False)
    changed = approved.replace("locked", "unlocked")
    with pytest.raises(AssertionError, match="TUI SVG changed"):
        assert_svg_snapshot(changed, baseline, update=False)
    assert baseline.read_text(encoding="utf-8") == approved
    assert "unlocked" in (tmp_path / "panel.received.svg").read_text(encoding="utf-8")
