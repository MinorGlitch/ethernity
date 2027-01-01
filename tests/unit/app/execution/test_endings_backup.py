"""What New backup says before, during and after its run."""

from __future__ import annotations

import errno
import os
import sys
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest
from pypdf import PdfReader
from pypdf.errors import PdfReadError, PyPdfError

from ethernity.app.desk.backup_edits import BackupEdits
from ethernity.app.desk.execution.backup_ending import BackupStories, lost_sheets_warning
from ethernity.app.desk.execution.endings import StoryText
from ethernity.app.desk.execution.job import run_to_ending
from ethernity.app.desk.execution.outcome import (
    SavedState,
    SaveWatch,
    ending_from_error,
    ending_from_result,
)
from ethernity.app.desk.execution.progress import RunProgress
from ethernity.app.desk.execution.review import ReviewedTask
from ethernity.app.desk.printing.page_plan import BackupCount
from ethernity.app.desk.screens.backup import backup_job
from ethernity.core.execution_control import ExecutionControl
from ethernity.jobs.backup import service
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.shared import documents
from ethernity.jobs.shared.backup_facts import BackupResult, SheetQuorum
from ethernity.jobs.shared.events import Destination, emit_finalizing, report
from ethernity.jobs.shared.issues import JobIssue, JobValidationError
from ethernity.render.errors import RenderValidationError
from tests.support.runs import blank_pdf, button_actions

FILES = Path("/home/ada/legal")
OUT = Path("/home/ada/paper").absolute()
COUNT = BackupCount(key="key")
SAVING = RunProgress(stages=("Save",), stage_index=0, can_stop=False)


def stories(**choices: object) -> BackupStories:
    state = BackupRequest(input_dirs=[FILES], output_dir=OUT, **choices)
    return BackupStories.of(state, COUNT)


@pytest.mark.parametrize(
    ("needed", "printed", "loss"),
    [
        (3, 3, "Lose 1 of the 3 shards"),
        (1, 3, "Lose all 3 shards"),
        (1, 1, "Lose the shard"),
    ],
)
def test_the_warning_names_the_first_unrecoverable_loss(
    needed: int, printed: int, loss: str
) -> None:
    quorum = SheetQuorum(required=needed, total=printed)
    warning = lost_sheets_warning(quorum, own_passphrase=False)
    assert loss in warning and "nobody can open" in warning


def test_without_sheets_the_guide_is_what_can_not_be_lost() -> None:
    made = lost_sheets_warning(None, own_passphrase=False)
    own = lost_sheets_warning(None, own_passphrase=True)

    assert made == "Lose the recovery guide and nobody can open this backup again."
    assert own == "Lose the recovery guide and only your own passphrase opens this backup."


def test_review_does_not_invent_page_counts_or_retain_the_passphrase() -> None:
    built = stories(passphrase="correct horse battery staple")
    assert "correct horse" not in repr(built)
    review = built.confirm()
    assert "only your own passphrase" in review.notes[0].text
    assert review.outcomes == (StoryText("6 PDFs"),)
    assert review.folder is not None and review.folder.parent == OUT


@pytest.mark.parametrize("sheets,needed", [(0, 0), (1, 1), (5, 2)])
def test_the_backup_job_passes_the_required_number_of_sheets(sheets: int, needed: int) -> None:
    request = BackupRequest(input_dirs=[FILES], output_dir=OUT)
    assert BackupEdits().set_sheet_count(request, sheets) is None
    assert backup_job(request, BackupCount(key="key"), FILES).needed == needed


def test_a_validation_error_offers_a_change_before_retrying() -> None:
    error = JobValidationError(JobIssue(code="BACKUP_FILES_REQUIRED", message="Choose files."))
    ending = ending_from_error(error, progress=RunProgress(), saved="nothing", stories=stories())

    assert ending.story.reason == StoryText("Choose files.")
    assert ending.story.first_button == "go_back"
    assert not ending.task_is_over


def test_a_missing_file_is_named_safely_relative_to_the_marked_folder() -> None:
    path = FILES / "5.33.00\u202fPM\x1b[2J.png"
    ending = ending_from_error(
        FileNotFoundError(errno.ENOENT, "gone", str(path)),
        progress=RunProgress(),
        saved="nothing",
        stories=stories(),
    )
    reason = ending.story.reason
    assert reason is not None
    assert f"legal{os.sep}5.33.00\u202fPM\ufffd[2J.png" in reason.text
    assert "\x1b" not in reason.text
    assert ending.story.first_button == "go_back"


def test_an_input_drive_error_without_a_filename_still_names_the_problem() -> None:
    ending = ending_from_error(
        OSError(errno.EIO, "io"), progress=RunProgress(), saved="nothing", stories=stories()
    )
    assert ending.story.reason is not None
    assert "One of your files" in ending.story.reason.text


@pytest.mark.parametrize(
    ("document", "action"), [("backup", "larger_codes"), ("guide", "try_again")]
)
def test_larger_codes_are_offered_only_for_an_unreadable_backup_pdf(
    document: documents.DocumentKind, action: str
) -> None:
    progress = RunProgress(document=document)
    ending = ending_from_error(
        RenderValidationError("unreadable"), progress=progress, saved="nothing", stories=stories()
    )
    assert ending.story.first_button == action
    assert ending.story.reason is not None and "read back" in ending.story.reason.text


def test_a_failed_save_explains_the_all_or_nothing_guarantee() -> None:
    ending = ending_from_error(
        OSError(errno.ENOSPC, "full"), progress=SAVING, saved="nothing", stories=stories()
    )
    assert ending.kind == "failed_while_saving"
    assert "all or none" in ending.story.outcomes[0].detail
    assert button_actions(ending.story) == ["choose_folder", "try_again"]


WARNED = replace(
    SAVING,
    warnings=(JobIssue(code="WARNING", message="Something was noted.", severity="warning"),),
)


@pytest.fixture
def saved_pdfs(tmp_path: Path) -> BackupResult:
    folder = tmp_path / "out" / "backup-1"
    folder.mkdir(parents=True)

    def pdf(name: str, pages: int = 1) -> Path:
        path = folder / f"{name}.pdf"
        blank_pdf(path, pages)
        return path

    return BackupResult(
        doc_id=b"2" * 8,
        doc_hash=b"2" * 32,
        qr_path=pdf("backup", 2),
        recovery_path=pdf("guide", 3),
        kit_index_path=pdf("inventory"),
        shard_paths=(pdf("sheet-1"), pdf("sheet-2")),
        signing_key_shard_paths=(pdf("signing"),),
    )


@pytest.mark.parametrize("kind", ["save_unknown", "saved_not_confirmed", "no_usable_result"])
def test_a_save_without_confirmation_never_offers_a_second_run(
    tmp_path: Path, saved_pdfs: BackupResult, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    folder = saved_pdfs.qr_path.parent
    staging = folder.rename(tmp_path / "staging")
    source = tmp_path / "deed.txt"
    source.write_text("deed")
    request = BackupRequest(input_paths=[source], output_dir=folder.parent)
    job = backup_job(request, COUNT, tmp_path)

    def save(_state: BackupRequest) -> BackupResult | None:
        report(Destination(folder))
        emit_finalizing()
        staging.rename(folder)
        if kind == "save_unknown":
            folder.parent.rename(tmp_path / "unplugged")
            return saved_pdfs
        if kind == "saved_not_confirmed":
            raise OSError(errno.EIO, "the disk did not answer")
        return None

    monkeypatch.setattr(service, "create_backup", save)
    ending = run_to_ending(job, ReviewedTask.capture(request), ExecutionControl(), lambda _: None)
    assert ending.kind == kind
    assert ending.story.outcomes[0].detail == "Another run would make a second backup."
    assert ending.story.folder == folder
    assert button_actions(ending.story) == ["open_folder", "go_back"]
    assert "try_again" not in ending.story.offered
    assert bool(ending.detail) == (kind != "save_unknown")
    assert "Nothing was saved" not in repr(ending.story)
    assert (ending.story.reason is not None) == (kind == "save_unknown")


def test_a_backup_without_shards_identifies_the_guide_as_sensitive(
    saved_pdfs: BackupResult,
) -> None:
    result = replace(saved_pdfs, shard_paths=(), signing_key_shard_paths=())
    ending = ending_from_result(
        result, progress=SAVING, saved="there", stories=stories(recovery_method="single_phrase")
    )
    assert "Hide the recovery guide" in ending.story.steps[-1].text
    assert ending.task_is_over


def test_job_counts_once_before_returning_and_reports_in_print_order(
    tmp_path: Path,
    saved_pdfs: BackupResult,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "deed.txt"
    source.write_text("deed")
    state = BackupRequest(input_paths=[source], output_dir=tmp_path / "out")
    monkeypatch.setattr(service, "run_backup", Mock(return_value=saved_pdfs))
    read = Mock(side_effect=PyPdfError("too many objects"))
    monkeypatch.setattr(documents, "PdfReader", read)
    # Unexpected parser errors must propagate out of the worker.
    with pytest.raises(PyPdfError, match="too many objects"):
        service.create_backup(state)
    monkeypatch.setattr(documents, "PdfReader", PdfReader)
    reported = service.create_backup(state)
    saved_pdfs.qr_path.unlink()
    assert [(d.kind, d.pages) for d in reported.documents] == [
        ("backup", 2),
        ("guide", 3),
        ("inventory", 1),
        ("sheet", 1),
        ("sheet", 1),
        ("signing_sheet", 1),
    ]
    assert {d.path for d in reported.documents} == set(reported.output_paths)
    assert reported.doc_hash == b"2" * 32


@pytest.mark.parametrize("first", [PdfReadError("no pdf"), OSError(errno.EIO, "io"), ValueError()])
def test_counting_stops_at_first_bad_pdf(
    saved_pdfs: BackupResult, monkeypatch: pytest.MonkeyPatch, first: Exception
) -> None:
    def read(path: Path) -> PdfReader:
        if path == saved_pdfs.signing_key_shard_paths[0]:
            raise first
        return PdfReader(path)

    reader = Mock(side_effect=read)
    monkeypatch.setattr(documents, "PdfReader", reader)
    assert [doc.pages for doc in saved_pdfs.documents] == [2, 3, None, 1, 1, None]
    assert [call.args[0] for call in reader.call_args_list] == list(saved_pdfs.output_paths[:-1])


def test_a_broken_guide_keeps_the_saved_backup_usable(saved_pdfs: BackupResult) -> None:
    saved_pdfs.recovery_path.write_bytes(b"not a pdf")
    assert [doc.pages for doc in saved_pdfs.documents] == [2, None, None, None, None, None]
    ending = ending_from_result(saved_pdfs, progress=WARNED, saved="there", stories=stories())
    assert ending.kind == "done_with_notes"
    assert ending.story.notes == (StoryText("Something was noted."),)
    assert button_actions(ending.story) == ["open_pdfs"]


@pytest.mark.parametrize("missing", ["deleted", "directory", "parent replaced"])
def test_missing_outputs_disable_page_counts_and_opening(
    saved_pdfs: BackupResult, monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    guide = saved_pdfs.recovery_path
    guide.unlink()
    if missing == "directory":
        guide.mkdir()
    elif missing == "parent replaced":
        guide.parent.rename(guide.parent.with_name("moved"))
        guide.parent.touch()
    monkeypatch.setattr(documents, "PdfReader", pytest.fail)
    left = set(saved_pdfs.output_paths) - {guide} if missing != "parent replaced" else set()
    assert {d.path for d in saved_pdfs.documents} == left
    assert all(d.pages is None for d in saved_pdfs.documents)
    ending = ending_from_result(saved_pdfs, progress=WARNED, saved="there", stories=stories())
    assert ending.kind == "partly_done"
    assert ending.story.reason is not None
    missing_text = "6 PDFs are missing" if not left else "guide.pdf is missing"
    assert missing_text in ending.story.reason.text
    assert ending.story.notes == (StoryText("Something was noted."),)
    assert not ending.task_is_over and "checked" not in repr(ending.story)
    assert button_actions(ending.story) == ["open_folder", "go_back"]


@pytest.mark.parametrize("number", [errno.EACCES, errno.EIO, errno.ELOOP])
def test_unreachable_pdfs_cannot_be_called_missing(
    saved_pdfs: BackupResult,
    monkeypatch: pytest.MonkeyPatch,
    number: int,
) -> None:
    # One PDF looks gone before the drive stops answering.
    if number == errno.EIO:
        saved_pdfs.qr_path.unlink()
    stat = Path.stat

    def refuse(path: Path, **options: object) -> os.stat_result:
        if path == saved_pdfs.recovery_path:
            raise OSError(number, "can't look", str(path))
        return stat(path, **options)

    monkeypatch.setattr(Path, "stat", refuse)
    monkeypatch.setattr(documents, "PdfReader", pytest.fail)
    assert {d.path for d in saved_pdfs.documents} == set(saved_pdfs.output_paths)
    assert all(d.pages is None for d in saved_pdfs.documents)


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="needs a folder that can be closed"
)
@pytest.mark.parametrize(
    ("mode", "around", "looked"),
    [
        pytest.param(0o000, False, "unknown", id="closed"),
        pytest.param(0o000, True, "unknown", id="closed further up"),
        # The names in it can be read, but not what is behind them.
        pytest.param(0o600, False, "there", id="only listed"),
    ],
)
def test_a_backup_is_ready_when_its_folder_is_closed_after_the_save(
    saved_pdfs: BackupResult,
    mode: int,
    around: bool,
    looked: SavedState,
) -> None:
    new_folder = saved_pdfs.qr_path.parent
    new_folder.rename(new_folder.with_name("staging"))
    watch = SaveWatch(new_folder)
    new_folder.with_name("staging").rename(new_folder)
    closed = new_folder.parent if around else new_folder
    try:
        closed.chmod(mode)
        assert all(doc.pages is None for doc in saved_pdfs.documents)
        saved = watch.after()
    finally:
        closed.chmod(0o700)

    ending = ending_from_result(
        saved_pdfs,
        progress=SAVING,
        saved=saved,
        stories=stories(),
    )
    story = ending.story

    assert saved == looked
    assert (ending.kind, ending.saved) == ("done_uncounted", "there")
    assert (story.title, story.sentence) == ("Your backup is ready", "6 PDFs, all checked")
    assert button_actions(story) == ["open_pdfs"]
    assert story.folder == new_folder
