"""The small types that task modules hand to the screens."""

from __future__ import annotations

import io
from pathlib import Path
from typing import get_args

import pytest
from rich.console import Console

from ethernity.render.doc_types import DOC_TYPES
from ethernity.run import output
from ethernity.tasks.choices import ChoiceRow
from ethernity.tasks.file_scan import FileRow
from ethernity.tasks.models import CreatedDocument, DocumentKind, TaskExecutionResult

GUIDE = CreatedDocument(Path("backup-1/recovery_document.pdf"), "guide", 54)
UNCOUNTED_SHEET = CreatedDocument(Path("backup-1/shard-1-of-3.pdf"), "sheet", None)


def test_result_keeps_the_created_documents_in_order() -> None:
    result = TaskExecutionResult(
        status="succeeded", message="Backup documents created.", documents=(GUIDE, UNCOUNTED_SHEET)
    )

    assert result.documents == (GUIDE, UNCOUNTED_SHEET)


def test_result_names_no_documents_unless_told() -> None:
    assert TaskExecutionResult(status="cancelled", message="Stopped.").documents == ()


def test_every_document_that_can_be_printed_has_a_kind() -> None:
    assert len(get_args(DocumentKind)) == len(DOC_TYPES)


def test_run_prints_the_same_with_and_without_documents(monkeypatch: pytest.MonkeyPatch) -> None:
    def printed(documents: tuple[CreatedDocument, ...]) -> str:
        paper = io.StringIO()
        monkeypatch.setattr(output, "console", Console(file=paper, width=120))
        output.print_task_execution_result(
            TaskExecutionResult(
                status="succeeded",
                message="Backup documents created.",
                output_paths=(GUIDE.path,),
                documents=documents,
            )
        )
        return paper.getvalue()

    without_documents = printed(())
    assert "recovery_document.pdf" in without_documents
    assert printed((GUIDE, UNCOUNTED_SHEET)) == without_documents


def test_a_choice_is_stepped_through_unless_it_opens_a_dialog() -> None:
    sheets = ChoiceRow(
        key="sheets", label="Sheets", value="3", changed=False, can_go_down=True, can_go_up=True
    )

    assert sheets.kind == "step"
    assert sheets.hint is None


def test_a_file_that_was_only_listed_claims_nothing_more() -> None:
    row = FileRow(key="/home/ann/will.pdf", name="will.pdf", folder=False)

    assert (row.size, row.count, row.share, row.problem) == (None, None, None, None)
    assert row.marked == "no"
