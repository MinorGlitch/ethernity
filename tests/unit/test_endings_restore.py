"""What Restore says before, during and after its run."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from ethernity.core.execution_control import ExecutionControl, execution_session
from ethernity.core.failures import FailureInfo
from ethernity.tasks.endings import RunStory, StoryAct
from ethernity.tasks.endings.restore import RestoreStories
from ethernity.tasks.models import TaskExecutionResult, TaskIssue, TaskResultDetail
from ethernity.tasks.open_backup import (
    BackupSource,
    LoadedVersion,
    OpenBackup,
    OpenBackupSnapshot,
    read_backup,
)
from ethernity.tasks.restore import (
    RestoreTaskState,
    choose_version,
    follow_opened_backup,
    restore_to_run,
)
from ethernity.tasks.run_ending import (
    FailureReason,
    RunFailure,
    SavedState,
    SaveWatch,
    SuccessKind,
    ending_from_error,
    ending_from_result,
)
from ethernity.tasks.run_progress import RunEvents, RunProgress, StageProgress
from ethernity.workflows.shared.events import event_session
from tests.unit.small_backups import PASSPHRASE, small_backup, write_codes

PAGES = Path("/home/ada/scans")
# With the drive that Windows adds to it, because a story names its whole place.
OUT = Path("/home/ada/restored-files").absolute()
SECRET = "zulu marmalade 4471"
STAGES = ("Read and verify pages", "Unlock backup", "Prepare files", "Save files")
FILES = (("legal/will.txt", 50_000), ("notes.txt", 6_800))
SNAPSHOT = OpenBackupSnapshot(
    phase="open",
    form="folder",
    documents=2,
    signatures="verified",
    newest_works=True,
    versions=(
        LoadedVersion(index=0, name="original", state="usable", fingerprint="aa", files=FILES[:1]),
        LoadedVersion(
            index=1,
            name="update 01",
            state="usable",
            fingerprint="bb",
            is_newest=True,
            files=FILES,
        ),
    ),
)
UNSIGNED = replace(SNAPSHOT, signatures="missing", unsigned=True)
WRONG = replace(SNAPSHOT, signatures="wrong", unsigned=True)


def stories(
    snapshot: OpenBackupSnapshot = SNAPSHOT, *, index: int = 1, answer=None
) -> RestoreStories:
    state = RestoreTaskState(source_paths=[PAGES], output_path=OUT, passphrase=SECRET)
    assert choose_version(state, snapshot, index) is None
    return RestoreStories.of(state, snapshot, answer)


def at(stage: str | None, **facts: object) -> RunProgress:
    """The moment at which ``stage`` runs."""

    place = STAGES.index(stage) if stage is not None else -1
    marks = ["done"] * max(place, 0) + ["running"] * (place >= 0)
    marks += ["waiting"] * (len(STAGES) - len(marks))
    pairs = zip(STAGES, marks, strict=True)
    return RunProgress(stages=tuple(StageProgress(*pair) for pair in pairs), **facts)


def result(trust: str = "Signatures valid; newer updates may be missing") -> TaskExecutionResult:
    return TaskExecutionResult(
        status="succeeded",
        message="Files restored.",
        output_paths=(OUT / "legal/will.txt", OUT / "notes.txt"),
        details=(TaskResultDetail(key="trust_basis", label="Verification", value=trust),),
    )


GAP = replace(
    SNAPSHOT,
    documents=3,
    newest_works=False,
    versions=(
        replace(SNAPSHOT.versions[0], is_newest=True),
        LoadedVersion(index=1, name="update 01", state="not_loaded", words="not loaded"),
        LoadedVersion(
            index=2,
            name="update 02",
            state="needs_earlier",
            words="can't be used without 01",
            fingerprint="cc",
        ),
    ),
)
UNVERIFIED = result("Restored without verifying authenticity")


def acts(story: RunStory) -> list[StoryAct]:
    return [button.act for button in story.buttons]


def notes(story: RunStory) -> list[str]:
    return [note.text for note in story.notes]


def test_the_last_look_says_what_comes_out_and_where() -> None:
    story = stories().confirm()

    assert story.title == "Restore these files?"
    assert story.sentence == "2 files, 56.8 KB"
    assert (story.left, story.folder) == ("files", OUT)
    assert story.buttons[0].label == "Restore 2 files"


def test_the_last_look_says_that_pages_of_another_backup_are_left_out() -> None:
    told = stories(replace(SNAPSHOT, foreign_documents=2), answer="fingerprint")

    assert notes(told.confirm()) == ["Pages of another backup are left out"]
    assert notes(told.done("done", result(), at("Save files"))) == []


def test_while_it_runs_it_counts_the_files() -> None:
    story = stories().running(at("Save files", files_done=1, files_total=2))

    assert [(item.text, item.detail) for item in story.outcomes] == [("1", "of 2 files")]
    assert [step.state for step in story.steps] == ["done", "done", "done", "running"]
    assert story.hint == "esc stops and saves nothing"


def test_a_run_that_is_stopping_can_not_be_stopped_again() -> None:
    story = stories().running(at("Prepare files").as_stopping())

    assert (story.title, story.hint) == ("Stopping", "Nothing will be saved.")


def test_a_verified_restore_says_that_a_later_update_may_exist() -> None:
    story = stories().done("done", result(), at("Save files"))

    assert (story.title, story.sentence) == ("Your files are back", "2 files, 56.8 KB")
    assert notes(story) == ["A later update may exist on paper"]
    assert not story.careful
    assert acts(story) == ["open_folder"]


def test_nothing_is_said_about_later_updates_when_the_answer_is_known() -> None:
    matched = stories(answer="fingerprint").done("done", result(), at("Save files"))
    older = stories(index=0).done("done", result(), at("Save files"))

    assert notes(matched) == []
    assert notes(older) == []
    assert older.sentence == "1 file, 50.0 KB, from the original"


@pytest.mark.parametrize("answer", [None, "said_last", "fingerprint"])
def test_a_loaded_update_that_is_left_out_is_named_before_and_after(answer) -> None:
    told = stories(GAP, index=0, answer=answer)

    for story in (told.confirm(), told.done("done", result(), at("Save files"))):
        assert story.sentence == "1 file, 50.0 KB, from the original"
        assert [(note.text, note.detail) for note in story.notes] == [
            ("Update 02 is left out", "Update 02 can't be used without 01. Load that one too.")
        ]


def test_an_older_version_that_was_chosen_says_nothing_about_updates_left_out() -> None:
    later = replace(GAP.versions[2], state="not_signed", words="needs signatures")
    snapshot = replace(GAP, versions=(*SNAPSHOT.versions, later))

    assert notes(stories(snapshot, index=0).confirm()) == []
    newest = stories(snapshot).confirm()
    assert notes(newest) == ["Update 02 is left out"]
    assert newest.sentence == "2 files, 56.8 KB, from update 01"


def test_an_update_left_out_of_unsigned_pages_is_named_beside_the_missing_signature() -> None:
    later = replace(
        SNAPSHOT.versions[1], state="not_signed", words="needs signatures", is_newest=False
    )
    snapshot = replace(UNSIGNED, versions=(replace(SNAPSHOT.versions[0], is_newest=True), later))
    told = stories(snapshot, index=0)

    for story in (told.confirm(), told.done("done", UNVERIFIED, at("Save files"))):
        assert notes(story) == [
            "Nobody can tell if these pages were changed",
            "Update 01 is left out",
        ]


@pytest.mark.parametrize(
    ("snapshot", "note"),
    [
        (UNSIGNED, "Nobody can tell if these pages were changed"),
        (WRONG, "The signature does not belong to these pages"),
    ],
    ids=["not signed", "wrong signature"],
)
def test_a_restore_that_was_not_verified_asks_for_care(
    snapshot: OpenBackupSnapshot, note: str
) -> None:
    told = stories(snapshot)

    story = told.done("done", UNVERIFIED, at("Save files"))

    assert story.title == "Your files are back, not verified"
    assert story.careful
    assert notes(story) == [note]
    assert notes(told.confirm()) == [note]


def test_the_word_of_the_run_counts_when_it_verified_nothing() -> None:
    story = stories().done("done", UNVERIFIED, at("Save files"))

    assert story.careful
    assert story.title == "Your files are back, not verified"


def test_warnings_of_the_run_reach_the_result() -> None:
    warning = TaskIssue(code="X", message="A page was read twice.", severity="warning")
    progress = at("Save files", warnings=(warning,))

    for kind in ("done_with_notes", "partly_done", "save_unknown", "saved_not_found"):
        assert "A page was read twice." in notes(stories().done(kind, result(), progress))


@pytest.mark.parametrize(
    ("kind", "title", "offered"),
    [
        ("partly_done", "Not all of your files are back", ["open_folder", "go_back"]),
        ("save_unknown", "Your files may be there", ["open_folder", "go_back"]),
        ("saved_not_found", "Your files are not where they were saved", ["go_back"]),
    ],
)
def test_a_doubtful_save_never_offers_another_run(
    kind: SuccessKind, title: str, offered: list[str]
) -> None:
    story = stories().done(kind, result(), at("Save files"))

    assert story.title == title
    assert story.reason is not None
    assert acts(story) == offered


@pytest.mark.parametrize("saved", ["there", "unknown"])
def test_a_failure_after_something_was_saved_never_offers_another_run(saved: SavedState) -> None:
    failure = RunFailure(
        reason="other", saved=saved, stage="Save files", info=FailureInfo(code="X")
    )

    story = stories().failed(failure, at("Save files"))

    assert acts(story) == ["open_folder", "go_back"]
    assert story.folder == OUT


@pytest.mark.parametrize(
    ("reason", "stage", "text", "first"),
    [
        ("file_missing", STAGES[0], "page.pdf is gone.", "go_back"),
        ("file_refused", STAGES[0], "page.pdf can't be opened.", "go_back"),
        ("file_unreadable", STAGES[0], "page.pdf can't be read any more.", "go_back"),
        ("disk_full", STAGES[2], "There is no room for the files.", "choose_folder"),
        ("place_refused", STAGES[2], "Nothing can be saved in this folder.", "choose_folder"),
        ("place_gone", STAGES[2], "The folder can't be reached.", "choose_folder"),
        ("other", STAGES[0], "The pages could not be read again.", "go_back"),
        ("other", STAGES[1], "The backup did not open.", "go_back"),
        ("other", STAGES[2], "Something unexpected went wrong.", "try_again"),
        ("other", None, "Something unexpected went wrong.", "try_again"),
    ],
)
def test_every_failure_has_a_reason_and_a_way_on(
    reason: FailureReason, stage: str | None, text: str, first: str
) -> None:
    path = PAGES / "page.pdf"
    failure = RunFailure(
        reason=reason, saved="nothing", stage=stage, info=FailureInfo(code="X"), path=path
    )

    story = stories().failed(failure, at(stage))

    assert story.reason is not None
    assert story.reason.text == text
    assert story.first_button == first
    assert "try_again" in acts(story)
    assert story.outcomes[0].text == "Nothing was saved"


def test_a_stop_saves_nothing_and_can_start_again() -> None:
    story = stories().stopped(at("Prepare files", files_done=1, files_total=2))

    assert (story.title, story.sentence) == ("Stopped", "with 1 of 2 files ready")
    assert story.outcomes[0].text == "Nothing was saved"
    assert acts(story) == ["go_back", "start_again"]


def test_no_ending_repeats_the_passphrase() -> None:
    told = stories()
    error = ValueError(f"cannot open with {SECRET}")

    ending = ending_from_error(
        error, progress=at("Unlock backup"), saved="nothing", stories=told, secrets=[SECRET]
    )

    assert SECRET not in f"{told!r}{ending!r}{ending.detail}"
    assert not ending.task_is_over


def test_a_real_restore_tells_its_stages_and_ends_well(tmp_path: Path) -> None:
    backup = OpenBackup()
    pages = write_codes(tmp_path / "codes.txt", small_backup().signed)
    backup.load(BackupSource("export", (pages,)))
    backup.use_passphrase(PASSPHRASE)
    backup.store(backup.reading(), read_backup(backup.reading()))
    snapshot = backup.snapshot
    assert snapshot is not None
    state = RestoreTaskState(output_path=tmp_path / "out")
    follow_opened_backup(state, backup)
    told, watch = RestoreStories.of(state, snapshot), SaveWatch(tmp_path / "out")
    control, seen = ExecutionControl(), list[RunProgress]()
    events = RunEvents("restore", control, seen.append)

    with execution_session(control), event_session(events):
        done = restore_to_run(state, snapshot).execute()
    ending = ending_from_result(
        done, progress=events.progress, saved=watch.after(), stories=told, secrets=[PASSPHRASE]
    )

    assert ending.kind == "done"
    assert ending.task_is_over
    assert ending.story.title == "Your files are back"
    assert (events.progress.files_done, events.progress.files_total) == (3, 3)
    assert {progress.stage for progress in seen} >= {"Prepare files", "Save files"}
