"""What Rebuild says before, during and after its run."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from ethernity.core.failures import FailureInfo
from ethernity.tasks.endings import RunStory, StoryAct
from ethernity.tasks.endings.rebuild import RebuildStories
from ethernity.tasks.models import TaskExecutionResult, TaskIssue, TaskResultDetail
from ethernity.tasks.open_backup import LoadedVersion, OpenBackupSnapshot
from ethernity.tasks.page_plan import DocumentPages, PagePlan
from ethernity.tasks.rebuild import RebuildTaskState
from ethernity.tasks.recovery_inputs import CheckedSheet
from ethernity.tasks.run_ending import (
    FailureReason,
    RunFailure,
    SavedState,
    SuccessKind,
    ending_from_result,
)
from ethernity.tasks.run_progress import RunProgress, StageProgress

OLD, OUT = Path("/home/ada/scans"), Path("/home/ada/paper")
SECRET = "zulu marmalade 4471"
STAGES = ("Open backup", "Encrypt backup", "Create and check PDFs", "Test the key", "Save")
ORIGINAL = LoadedVersion(index=0, name="original", state="usable", fingerprint="aa")
NEWEST = LoadedVersion(index=2, name="update 02", state="usable", fingerprint="cc", is_newest=True)
BARE = OpenBackupSnapshot(
    phase="open",
    form="folder",
    signatures="verified",
    newest_works=True,
    versions=(ORIGINAL, NEWEST),
)
SHEETS = replace(
    BARE,
    sheets=tuple(
        CheckedSheet(
            file=None,
            kind="passphrase",
            number=number,
            needed=2,
            total=3,
            fits=True,
            words="",
            belongs_to="aa",
        )
        for number in (1, 2)
    ),
)
PLAN = PagePlan(
    documents=(
        DocumentPages(kind="backup", pages=9),
        DocumentPages(kind="guide", pages=2),
        DocumentPages(kind="inventory", pages=1),
    ),
    exact=False,
)
MADE = tuple(DocumentPages(kind="sheet", pages=1, number=number, total=3) for number in (1, 2, 3))
KINDS: tuple[SuccessKind, ...] = (
    "done",
    "done_with_notes",
    "done_uncounted",
    "partly_done",
    "save_unknown",
    "saved_not_found",
)


def stories(snapshot: OpenBackupSnapshot = SHEETS) -> RebuildStories:
    state = RebuildTaskState(backup_folder=OLD, output_dir=OUT, passphrase=SECRET)
    return RebuildStories.of(state, snapshot, PLAN)


def at(stage: str | None, **facts: object) -> RunProgress:
    """The moment at which ``stage`` runs."""

    reached = STAGES.index(stage) if stage is not None else -1
    return RunProgress(
        stages=tuple(
            StageProgress(
                name,
                "done" if place < reached else "running" if place == reached else "waiting",
            )
            for place, name in enumerate(STAGES)
        ),
        **facts,
    )


def failure(
    code: str = "RUNTIME_ERROR",
    *,
    reason: FailureReason = "other",
    saved: SavedState = "nothing",
    stage: str = "Open backup",
) -> RunFailure:
    return RunFailure(reason=reason, saved=saved, stage=stage, info=FailureInfo(code=code))


def result() -> TaskExecutionResult:
    return TaskExecutionResult(
        status="succeeded",
        message="Backup rebuilt.",
        output_paths=tuple(OUT / "backup-1234" / f"{name}.pdf" for name in "abcdef"),
        details=(TaskResultDetail(key="doc_hash", label="Full fingerprint", value="ab" * 32),),
    )


def done(snapshot: OpenBackupSnapshot, kind: SuccessKind = "done", **facts: object) -> RunStory:
    return stories(snapshot).done(kind, result(), at(None, **facts))


def acts(story: RunStory) -> list[StoryAct]:
    return [button.act for button in story.buttons]


def words(story: RunStory) -> str:
    texts = (*story.outcomes, *story.notes, *story.steps)
    return " ".join((story.title, story.sentence, *(f"{one.text} {one.detail}" for one in texts)))


def test_the_last_look_says_that_the_passphrase_stays() -> None:
    for snapshot in (BARE, SHEETS):
        story = stories(snapshot).confirm()
        assert "The passphrase stays the same" in words(story)
        assert "Use New backup to change it" in words(story)
        assert "with everything up to update 02" in story.sentence


def test_the_last_look_without_sheets_is_careful() -> None:
    story = stories(BARE).confirm()

    assert story.title == "Print the passphrase in the guide?"
    assert "The guide alone opens this backup" in words(story)
    assert (story.first_button, story.risky) == ("go_back", True)
    assert [button.label for button in story.buttons] == ["Create 3 PDFs", "Go back"]


def test_the_last_look_with_sheets_does_not_promise_a_number() -> None:
    story = stories(SHEETS).confirm()

    assert (story.first_button, story.risky) == ("create", False)
    assert story.buttons[0].label == "Create the PDFs"
    assert "New recovery sheets" in words(story)
    assert "guide alone" not in words(story)


def test_the_result_says_what_the_old_sheets_can_do() -> None:
    story = done(SHEETS, finished=(*PLAN.documents, *MADE))

    assert story.title == "Your new backup is ready"
    assert story.sentence == "6 PDFs, 15 pages, all checked"
    assert "Keep the old sheets safe or destroy them" in words(story)
    assert "They hold the same passphrase" in words(story)
    assert "Use New backup to change it" in words(story)
    assert not story.careful
    assert "".join(story.fingerprint) == "ab" * 32


def test_the_result_says_which_paper_holds_the_passphrase() -> None:
    story = done(BARE, finished=PLAN.documents)

    assert story.sentence == "3 PDFs, 12 pages, all checked"
    assert story.notes[0].text == "The passphrase is printed in the guide"
    assert "Use New backup to change it" in words(story)
    assert "old sheets" in words(story)
    assert story.careful


def test_it_tells_what_the_run_reported() -> None:
    warning = TaskIssue(code="X", message="Codes are smaller", severity="warning")

    assert "Codes are smaller" in words(done(SHEETS, "done_with_notes", warnings=(warning,)))


@pytest.mark.parametrize("kind", KINDS)
def test_every_ending_that_saved_has_a_way_on(kind: SuccessKind) -> None:
    story = done(SHEETS, kind)

    assert story.first_button in acts(story)
    if not kind.startswith("done"):
        # Another run would make a second backup, so the task stays as it is.
        assert "go_back" in story.offered
        assert story.reason is not None
        assert "try_again" not in story.offered


def test_a_result_of_the_core_is_an_ending() -> None:
    ending = ending_from_result(
        result(),
        progress=at("Save", finished=PLAN.documents, can_stop=False),
        saved="there",
        stories=stories(BARE),
    )

    assert ending.kind == "done"
    assert ending.task_is_over


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("PASSPHRASE_SHARDS_UNDER_QUORUM", "sheets no longer open"),
        ("PASSPHRASE_AUTH_FAILED", "passphrase doesn't open"),
        ("RECOVERY_RESOURCE_LIMIT", "more work"),
        ("RECOVERY_HEAD_UNTRUSTED", "update is missing"),
        ("AUTH_SIGNATURE_INVALID", "signature"),
        ("ROOT_SIGNING_KEY_MISMATCH", "signature"),
        ("REBUILD_INVALID_POLICY", "sheets don't fit together"),
        ("RUNTIME_ERROR", "could not be read again"),
    ],
)
def test_a_backup_that_does_not_open_again_says_why(code: str, expected: str) -> None:
    story = stories().failed(failure(code), at("Open backup"))

    assert story.reason is not None and expected in story.reason.text
    assert story.reason.detail
    assert acts(story) == ["go_back", "try_again"]
    assert story.buttons[0].label == "Back to the backup"


@pytest.mark.parametrize(
    ("reason", "first"),
    [("disk_full", "choose_folder"), ("file_missing", "go_back"), ("not_ready", "go_back")],
)
def test_other_failures_offer_what_helps(reason: FailureReason, first: StoryAct) -> None:
    story = stories().failed(failure(reason=reason, stage="Save"), at("Save"))

    assert story.reason is not None
    assert story.first_button == first


@pytest.mark.parametrize("saved", ["there", "unknown"])
def test_a_failure_after_saving_never_offers_another_run(saved: SavedState) -> None:
    story = stories().failed(
        failure("RECOVERY_HEAD_UNTRUSTED", saved=saved, stage="Save"), at("Save")
    )

    assert acts(story) == ["open_folder", "go_back"]
    assert story.buttons[1].label == "Back to the backup"


def test_it_stops_with_nothing_saved() -> None:
    story = stories().stopped(at("Open backup"))

    assert story.outcomes[0].text == "Nothing was saved"
    assert story.sentence == "while opening the old backup"
    assert acts(story) == ["go_back", "start_again"]


def test_the_run_is_about_a_new_backup() -> None:
    assert stories().running(at("Open backup")).title == "Making your new backup"
    assert stories().running(at("Open backup").as_stopping()).title == "Stopping"
    assert SECRET not in repr(stories())
