"""What Rebuild says before, during and after its run."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

import pytest

from ethernity.app.desk.execution.outcome import ending_from_error
from ethernity.app.desk.execution.progress import RunProgress
from ethernity.app.desk.opening.open_backup import OpenBackupSnapshot
from ethernity.app.desk.panels.rebuild import rebuild_job
from ethernity.app.desk.panels.rebuild_ending import RebuildStories
from ethernity.app.desk.printing.page_plan import DocumentPages, PagePlan
from ethernity.crypto.age_runtime import AgeError, PassphraseAuthenticationError
from ethernity.jobs.rebuild.request import RebuildRequest
from ethernity.jobs.shared.events import CommandError
from ethernity.jobs.shared.recovery.inputs import RecoveryInputs
from tests.support.opened_backup import open_snapshot, sheet
from tests.support.runs import button_actions

OLD, OUT = Path("/home/ada/scans"), Path("/home/ada/paper")
SECRET = "zulu marmalade 4471"
BARE = open_snapshot(by_passphrase=True)
SHEETS = open_snapshot(sheets=(sheet(1), sheet(2)))
PLAN = PagePlan(
    documents=(
        DocumentPages(kind="backup", pages=9),
        DocumentPages(kind="guide", pages=2),
        DocumentPages(kind="inventory", pages=1),
    ),
    exact=False,
)


def stories(snapshot: OpenBackupSnapshot = SHEETS) -> RebuildStories:
    state = RebuildRequest(
        inputs=RecoveryInputs(passphrase=SECRET), backup_folder=OLD, output_dir=OUT
    )
    return RebuildStories.of(state, snapshot, PLAN)


OPENING = RunProgress(stages=("Open backup",), stage_index=0)


@pytest.mark.parametrize("snapshot,needed", [(BARE, 0), (SHEETS, 2)])
def test_the_rebuild_job_tests_the_newest_files_and_requires_the_new_sheets(
    snapshot: OpenBackupSnapshot, needed: int
) -> None:
    request = RebuildRequest(
        inputs=RecoveryInputs(passphrase=SECRET), backup_folder=OLD, output_dir=OUT
    )
    job = rebuild_job(request, snapshot, PLAN, Mock(folder=OLD, here="Rebuild"))
    assert job.needed == needed
    assert job.tested is not None
    assert job.tested() == [
        ("accounts.kdbx", 11300),
        ("will-2026.pdf", 4900),
        ("recovery-codes.txt", 1400),
    ]


def test_rebuild_distinguishes_printing_a_passphrase_from_printing_new_shards() -> None:
    guide = stories(BARE).confirm()
    sheets = stories(SHEETS).confirm()
    assert guide.risky and guide.first_button == "go_back"
    assert "guide alone opens this backup" in guide.notes[0].text
    assert not sheets.risky and sheets.first_button == "create"
    assert "New shards" in [part.text for part in sheets.outcomes]
    assert "The passphrase stays the same" in sheets.notes[0].text
    assert SECRET not in repr(stories())


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("PASSPHRASE_SHARDS_UNDER_QUORUM", "shards no longer open"),
        ("PASSPHRASE_AUTH_FAILED", "passphrase doesn't open"),
        ("RECOVERY_RESOURCE_LIMIT", "more work"),
        ("RECOVERY_HEAD_UNTRUSTED", "update is missing"),
        ("AUTH_SIGNATURE_INVALID", "signature"),
        ("ROOT_SIGNING_KEY_MISMATCH", "signature"),
        ("REBUILD_INVALID_POLICY", "shards don't fit together"),
        ("RUNTIME_ERROR", "could not be read again"),
    ],
)
def test_a_backup_that_does_not_open_again_says_why(code: str, expected: str) -> None:
    ending = ending_from_error(
        CommandError(code, "could not open"), progress=OPENING, saved="nothing", stories=stories()
    )
    story = ending.story

    assert story.reason is not None and expected in story.reason.text
    assert story.reason.detail
    assert button_actions(story) == ["go_back", "try_again"]
    assert story.buttons[0].label == "Back to the backup"


def test_a_wrapped_unlock_error_explains_why_rebuild_cannot_open_the_backup() -> None:
    error = CommandError("RUNTIME_ERROR", "worker stopped")
    error.__cause__ = PassphraseAuthenticationError(AgeError(backend="test", detail="refused"))

    ending = ending_from_error(error, progress=OPENING, saved="nothing", stories=stories())

    assert ending.story.reason and "passphrase doesn't open" in ending.story.reason.text
    assert ending.story.first_button == "go_back"
