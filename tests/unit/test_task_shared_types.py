"""The small types that task modules hand to the screens."""

from __future__ import annotations

import io
from pathlib import Path
from typing import get_args

import pytest
from rich.console import Console

from ethernity.app.desk.file_rows import FileRow
from ethernity.app.desk.widgets.choices import ChoiceRow
from ethernity.jobs.kit.service import KitResult
from ethernity.jobs.shared.documents import CreatedDocument, DocumentKind, counted_documents
from ethernity.render.doc_types import DOC_TYPES
from ethernity.run import output


def test_result_keeps_surviving_documents_in_order_without_guessing_page_counts(
    tmp_path: Path,
) -> None:
    guide = tmp_path / "guide.pdf"
    sheet = tmp_path / "sheet.pdf"
    guide.touch()
    sheet.touch()
    made = counted_documents((("guide", (guide,)), ("sheet", (tmp_path / "gone.pdf", sheet))))
    assert made == (CreatedDocument(guide, "guide", None), CreatedDocument(sheet, "sheet", None))


def test_every_document_that_can_be_printed_has_a_kind() -> None:
    assert len(get_args(DocumentKind)) == len(DOC_TYPES)


def test_run_prints_the_same_with_and_without_documents(monkeypatch: pytest.MonkeyPatch) -> None:
    def printed(pages: int | None) -> str:
        paper = io.StringIO()
        monkeypatch.setattr(output, "console", Console(file=paper, width=120))
        result = KitResult(output_path=Path("kit.pdf"), chunk_count=1, bytes_total=5, pages=pages)
        output.print_result("Printed", result.output_paths, ())
        return paper.getvalue()

    without_documents = printed(None)
    assert "kit.pdf" in without_documents
    assert printed(5) == without_documents


def test_a_choice_is_stepped_through_unless_it_opens_a_dialog() -> None:
    sheets = ChoiceRow(
        key="sheets", label="Shards", value="3", changed=False, can_go_down=True, can_go_up=True
    )

    assert sheets.kind == "step"
    assert sheets.hint is None


def test_a_file_that_was_only_listed_claims_nothing_more() -> None:
    row = FileRow(key="/home/ann/will.pdf", name="will.pdf", folder=False)

    assert (row.size, row.count, row.share, row.problem) == (None, None, None, None)
    assert row.marked == "no"
