"""Report every changed picture without modifying any approved file."""

from pathlib import Path

import pytest

from tests.support.samples import SECRET
from tests.support.snapshots import _compare_snapshots


def test_generated_ids_can_change_but_visible_names_cannot(tmp_path: Path) -> None:
    approved = '<svg id="terminal-12-cell"><text>terminal-12-cell</text></svg>\n'
    baseline = tmp_path / "panel.svg"
    baseline.write_text(approved, encoding="utf-8")
    _compare_snapshots([baseline.name], [approved.replace("12", "34", 1)], tmp_path)

    changed = approved.replace("12", "34")
    with pytest.raises(AssertionError) as error:
        _compare_snapshots([baseline.name, "new.svg"], [changed, "<svg/>"], tmp_path)
    assert "panel.svg changed" in str(error.value) and "new.svg missing" in str(error.value)
    assert baseline.read_text(encoding="utf-8") == approved
    assert "terminal-34-cell" in (tmp_path / "panel.received.svg").read_text(encoding="utf-8")
    assert (tmp_path / "new.received.svg").is_file()
    assert not (tmp_path / "new.svg").exists()


def test_a_secret_stops_the_whole_scene_before_writing(tmp_path: Path) -> None:
    with pytest.raises(AssertionError, match="second.svg shows a passphrase"):
        _compare_snapshots(["first.svg", "second.svg"], ["<svg/>", SECRET], tmp_path)
    assert not list(tmp_path.iterdir())
