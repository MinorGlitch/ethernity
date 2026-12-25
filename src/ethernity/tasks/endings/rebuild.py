"""What Rebuild says before, during and after its run.

A rebuilt backup is made like a new one, so ``BackupStories`` tells what both have in common. Here
is what differs: the old backup that is opened first, and the passphrase that stays the same.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

from ethernity.tasks.endings import RunStory, StoryButton, StoryText
from ethernity.tasks.endings.backup import BackupStories
from ethernity.tasks.file_summary import format_count
from ethernity.tasks.models import TaskExecutionResult
from ethernity.tasks.open_backup import OpenBackupSnapshot
from ethernity.tasks.output_checks import planned_backup_output
from ethernity.tasks.page_plan import PagePlan
from ethernity.tasks.rebuild import NewSheets, RebuildTaskState, sheets_to_make
from ethernity.tasks.run_ending import RunFailure, SuccessKind
from ethernity.tasks.run_progress import RunProgress
from ethernity.workflows.shared import issue_codes

_SAME_PASSPHRASE = StoryText("The passphrase stays the same", "Use New backup to change it.")
_CHANGED = "They may have changed since you loaded them."
_SHEETS_FAILED = StoryText(
    "The sheets no longer open the backup.", "Load them again, or type the passphrase."
)
_SIGNATURE_FAILED = StoryText("A signature is missing or doesn't match the pages.", _CHANGED)

# Why the old backup did not open again. Going back to it helps, with what is said here.
_REASONS = {
    issue_codes.PASSPHRASE_REQUIRED: _SHEETS_FAILED,
    issue_codes.PASSPHRASE_SHARDS_INVALID: _SHEETS_FAILED,
    issue_codes.PASSPHRASE_SHARDS_UNDER_QUORUM: _SHEETS_FAILED,
    "PASSPHRASE_AUTH_FAILED": StoryText(
        "The passphrase doesn't open the backup.", "Check it, and the pages you loaded."
    ),
    "RECOVERY_RESOURCE_LIMIT": StoryText(
        "Opening it takes more work than Ethernity allows.", "Load the pages of one backup only."
    ),
    issue_codes.RECOVERY_HEAD_UNTRUSTED: StoryText(
        "An update is missing, or two of them don't go together.", "Load all updates again."
    ),
    issue_codes.ROOT_SIGNING_KEY_MISMATCH: _SIGNATURE_FAILED,
    issue_codes.REBUILD_INVALID_POLICY: StoryText(
        "The old sheets don't fit together.", "Take out the wrong ones, or load the missing ones."
    ),
}
_NOT_READ_AGAIN = StoryText("The pages could not be read again.", _CHANGED)


@dataclass(frozen=True, slots=True)
class RebuildStories:
    """The words for one rebuilt backup. ``version`` is the newest one, which it is made of."""

    made: BackupStories
    sheets: NewSheets
    version: str

    @classmethod
    def of(
        cls, state: RebuildTaskState, snapshot: OpenBackupSnapshot, plan: PagePlan
    ) -> RebuildStories:
        """Take what was approved. ``plan`` has the PDFs without the sheets."""

        if state.output_dir is None or snapshot.newest is None:
            raise ValueError("Open a backup and choose a folder first.")
        sheets = sheets_to_make(snapshot)
        old = (state.backup_folder, *state.source_paths, *state.recovery_documents)
        made = BackupStories(
            plan=plan,
            measure=None,
            recovery=sheets.recovery,
            own_passphrase=True,
            marked=tuple(path for path in (*old, *state.recovery_payload_files) if path),
            folder=planned_backup_output(state.output_dir).expanduser().absolute(),
        )
        return cls(made, sheets, snapshot.newest.name)

    @property
    def marked(self) -> tuple[Path, ...]:
        return self.made.marked

    @property
    def folder(self) -> Path:
        return self.made.folder

    @property
    def reports_pdfs(self) -> bool:
        """The result only has paths. What was made and checked is in the progress of the run."""

        return False

    def confirm(self) -> RunStory:
        """The last look before the run."""

        story = replace(self.made.confirm(), sentence=f"with everything up to {self.version}")
        if self.sheets.passphrase_is_printed:
            alone = StoryText(
                "The guide alone opens this backup", "Whoever finds it can read everything."
            )
            return replace(
                story,
                title="Print the passphrase in the guide?",
                notes=(alone, _SAME_PASSPHRASE),
                first_button="go_back",
                risky=True,
            )
        create, back = story.buttons
        return replace(
            story,
            title="Create this new backup?",
            outcomes=(*story.outcomes, StoryText("New recovery sheets", "a whole new set")),
            notes=(_SAME_PASSPHRASE,),
            buttons=(replace(create, label="Create the PDFs"), back),
        )

    def running(self, progress: RunProgress) -> RunStory:
        """The run itself, also while it is saving or stopping."""

        story = self.made.running(progress)
        return story if progress.stopping else replace(story, title="Making your new backup")

    def stopped(self, progress: RunProgress) -> RunStory:
        story = _back_to_the_backup(self.made.stopped(progress))
        if progress.stage != "Open backup":
            return story
        return replace(story, sentence="while opening the old backup")

    def failed(self, failure: RunFailure, progress: RunProgress) -> RunStory:
        story = _back_to_the_backup(self.made.failed(failure, progress))
        if failure.saved != "nothing":
            return story
        story = replace(story, title="Your new backup was not made")
        reason = _why_it_did_not_open(failure)
        if reason is None:
            return story
        # Trying again helps less here than a look at what is loaded.
        ways = sorted(story.buttons, key=lambda button: button.act != "go_back")
        return replace(story, reason=reason, buttons=tuple(ways), first_button="go_back")

    def done(
        self, kind: SuccessKind, result: TaskExecutionResult, progress: RunProgress
    ) -> RunStory:
        if kind == "partly_done":
            # The core saves all or nothing, so nobody can say more than this.
            story = self.made.done("save_unknown", result, progress)
            only_a_part = StoryText("The run says that it only did a part.")
            return _back_to_the_backup(
                replace(story, title="Your new backup may not be complete", reason=only_a_part)
            )
        story = self.made.done(kind, result, progress)
        if kind in ("save_unknown", "saved_not_found"):
            return _back_to_the_backup(story)
        pdfs = format_count(len(progress.finished), "PDF")
        pages = format_count(sum(document.pages or 0 for document in progress.finished), "page")
        return replace(
            story,
            title="Your new backup is ready",
            sentence=f"{pdfs}, {pages}, all checked",
            notes=(*self._what_to_know(), *story.notes),
            careful=self.sheets.passphrase_is_printed,
        )

    def _what_to_know(self) -> tuple[StoryText, ...]:
        """Which papers hold the passphrase now."""

        if self.sheets.passphrase_is_printed:
            return (
                StoryText(
                    "The passphrase is printed in the guide",
                    "The guide opens it alone. Keep it where nobody else looks.",
                ),
                replace(
                    _SAME_PASSPHRASE,
                    detail=f"{_SAME_PASSPHRASE.detail} Any old sheets still hold it.",
                ),
            )
        old = StoryText(
            "Keep the old sheets safe or destroy them", "They hold the same passphrase."
        )
        return (old, _SAME_PASSPHRASE)


def _why_it_did_not_open(failure: RunFailure) -> StoryText | None:
    if failure.reason != "other":
        return None
    code = failure.info.code
    if code.startswith("AUTH_"):
        return _SIGNATURE_FAILED
    if code in _REASONS:
        return _REASONS[code]
    return _NOT_READ_AGAIN if failure.stage == "Open backup" else None


def _back_to_the_backup(story: RunStory) -> RunStory:
    """The old backup is still open, so that is where going back leads."""

    return replace(
        story,
        buttons=tuple(
            StoryButton("go_back", "Back to the backup") if button.act == "go_back" else button
            for button in story.buttons
        ),
    )


__all__ = ["RebuildStories"]
