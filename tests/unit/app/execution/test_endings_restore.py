"""What Restore says before, during and after its run."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from ethernity.app.desk.execution.endings import RunStory
from ethernity.app.desk.execution.outcome import (
    SaveWatch,
    ending_from_error,
    ending_from_result,
)
from ethernity.app.desk.execution.progress import RunEvents, RunProgress
from ethernity.app.desk.opening.open_backup import (
    BackupSource,
    LoadedVersion,
    OpenBackup,
    OpenBackupSnapshot,
    read_backup,
    set_restore_target,
)
from ethernity.app.desk.panels.restore_ending import RestoreStories
from ethernity.app.desk.panels.restore_facts import restore_to_run
from ethernity.core.execution_control import ExecutionControl, execution_session
from ethernity.jobs.restore.service import RestoreRequest, restore
from ethernity.jobs.shared.events import event_session
from ethernity.jobs.shared.issues import JobIssue
from ethernity.jobs.shared.recovery.inputs import RecoveryInputs
from ethernity.jobs.shared.recovery.service import RestoreResult
from tests.support.backups import PASSPHRASE, small_backup, write_codes
from tests.support.runs import button_actions

PAGES = Path("/home/ada/scans")
# With the drive that Windows adds to it, because a story names its whole place.
OUT = Path("/home/ada/restored-files").absolute()
SECRET = "zulu marmalade 4471"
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
    state = RestoreRequest(
        inputs=RecoveryInputs(source_paths=[PAGES], passphrase=SECRET), output_path=OUT
    )
    set_restore_target(state, index)
    return RestoreStories.of(state, snapshot, answer)


SAVED = RunProgress(can_stop=False)

VERIFIED = RestoreResult(
    output_paths=(OUT / "legal/will.txt", OUT / "notes.txt"),
    trust_basis="internally_consistent",
    signing_key_verified=False,
)
UNVERIFIED = replace(VERIFIED, trust_basis="unauthenticated")
MATCHED = replace(VERIFIED, trust_basis="matched_expected_head", signing_key_verified=True)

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


def notes(story: RunStory) -> list[str]:
    return [note.text for note in story.notes]


def test_the_last_look_says_that_pages_of_another_backup_are_left_out() -> None:
    told = stories(replace(SNAPSHOT, foreign_documents=2), answer="fingerprint")

    assert notes(told.confirm()) == ["Pages of another backup are left out"]
    assert notes(told.done("done", VERIFIED, SAVED)) == []


def test_nothing_is_said_about_later_updates_when_the_answer_is_known() -> None:
    matched = stories(answer="fingerprint").done("done", MATCHED, SAVED)
    older = stories(index=0).done("done", VERIFIED, SAVED)

    assert matched.title == "Your files are back"
    assert notes(matched) == []
    assert notes(older) == []
    assert older.sentence == "1 file, 50.0 KB, from the original"


def test_a_loaded_update_that_is_left_out_is_named_before_and_after() -> None:
    told = stories(GAP, index=0, answer="fingerprint")

    for story in (told.confirm(), told.done("done", VERIFIED, SAVED)):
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

    for story in (told.confirm(), told.done("done", UNVERIFIED, SAVED)):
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

    story = told.done("done", UNVERIFIED, SAVED)

    assert story.title == "Your files are back, not verified"
    assert story.careful
    assert notes(story) == [note]
    assert notes(told.confirm()) == [note]


def test_a_missing_restore_destination_keeps_the_request_and_warnings() -> None:
    warning = JobIssue(code="X", message="A page was read twice.", severity="warning")
    result = ending_from_result(
        VERIFIED, progress=replace(SAVED, warnings=(warning,)), saved="nothing", stories=stories()
    )
    assert result.kind == "saved_not_found"
    assert button_actions(result.story) == ["go_back"]
    assert warning.message in notes(result.story)
    assert not result.task_is_over


def test_no_ending_repeats_the_passphrase() -> None:
    told = stories()
    progress = RunProgress(stages=("Unlock backup",), stage_index=0)
    error = ValueError(f"cannot open with {SECRET}")

    ending = ending_from_error(
        error, progress=progress, saved="nothing", stories=told, secrets=[SECRET]
    )

    assert ending.story.first_button == "go_back"
    assert ending.story.reason and "did not open" in ending.story.reason.text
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
    state = RestoreRequest(output_path=tmp_path / "out")
    backup.activate("restore", state)
    told, watch = RestoreStories.of(state, snapshot), SaveWatch(tmp_path / "out")
    control, seen = ExecutionControl(), list[RunProgress]()
    events = RunEvents("restore", control, seen.append)

    with execution_session(control), event_session(events):
        done = restore(restore_to_run(state, snapshot))
    ending = ending_from_result(
        done, progress=events.progress, saved=watch.after(), stories=told, secrets=[PASSPHRASE]
    )

    assert ending.kind == "done"
    assert ending.task_is_over
    assert ending.story.title == "Your files are back"
    assert not events.progress.can_stop
    assert [p.files_done for p in seen] == sorted(p.files_done for p in seen)
    assert (events.progress.files_done, events.progress.files_total) == (3, 3)
    assert {progress.stage for progress in seen} >= {"Prepare files", "Save files"}
