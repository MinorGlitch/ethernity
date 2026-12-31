"""Which output documents survive when some files have disappeared."""

from __future__ import annotations

from pathlib import Path

from ethernity.jobs.shared.documents import CreatedDocument, counted_documents


def test_result_keeps_surviving_documents_in_order_without_guessing_page_counts(
    tmp_path: Path,
) -> None:
    guide = tmp_path / "guide.pdf"
    sheet = tmp_path / "sheet.pdf"
    guide.touch()
    sheet.touch()
    made = counted_documents((("guide", (guide,)), ("sheet", (tmp_path / "gone.pdf", sheet))))
    assert made == (CreatedDocument(guide, "guide", None), CreatedDocument(sheet, "sheet", None))
