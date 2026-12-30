"""One opened backup, shared by Restore, Add files, Replace sheets and Rebuild.

``OpenBackup`` keeps what the user loaded and typed. A worker reads it with ``read_backup``, and
what comes back is an ``OpenBackupSnapshot``: everything the screens show, and which of the four
tasks can use the backup.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable
from dataclasses import replace
from functools import partial
from itertools import count
from pathlib import Path
from typing import Protocol, TypeVar

from ethernity.app.desk.fingerprint_words import FingerprintMatch
from ethernity.app.desk.opening.backup_reader import read_backup
from ethernity.app.desk.opening.backup_snapshot import (
    BackupReading,
    BackupSource,
    LoadedVersion,
    NewestAnswer,
    NewestQuestion,
    OpenBackupSnapshot,
    OpenProblem,
    OpenStep,
    OpenTask,
    Phase,
    Refusal,
    Unlocks,
    exports_in,
    files_to_use,
    files_with,
    scans_in,
)
from ethernity.app.desk.opening.file_looks import RunningLooks
from ethernity.app.desk.opening.papers import (
    STILL_READING,
    TO_OPEN,
    PapersFacts,
    Stage,
    papers_facts,
)
from ethernity.app.desk.opening.read_files import FileCodes, ReadFiles
from ethernity.app.desk.opening.sheet_trial import PagesTrial, SheetTrial
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.restore.service import RestoreRequest
from ethernity.jobs.shared.recovery import frame_inputs
from ethernity.jobs.shared.recovery.recovery_inputs import CheckedSheet
from ethernity.jobs.shared.recovery.scanned_files import ScannedFiles
from ethernity.jobs.shared.recovery.session import RecoverySession
from ethernity.jobs.shared.recovery.source_assessment import (
    ContentRecoveryTaskState,
    RecoveryTaskState,
)


class _LookedAt(Protocol):
    """What was found out about files before they are loaded."""

    @property
    def usable(self) -> Iterable[Path]:
        """The files and folders that can be loaded next."""


_Found = TypeVar("_Found", bound=_LookedAt)

# Every backup that is opened, and every closing, has its own number.
_NUMBERS = count(1)


class OpenBackup:
    """The backup that is open now. The app keeps one, and every task works on it.

    Changing what is loaded makes a new reading necessary: hand ``reading()`` to a worker that
    calls ``read_backup`` and then ``forget_lost_scans``, and give what was read to ``store``.
    Then call ``end_trial``.

    Only one worker may read at a time, because the sessions are not made for two. Whoever reads
    holds ``turn``, also when another backup is opened or another screen asks meanwhile.

    ``sheet_files`` are all sheets that are loaded, the wrong ones too until others take their
    place. Beside a passphrase the recovery sheets among them wait until they are enough.

    What was scanned of each file is kept while the file is loaded, for both sessions and for
    every task that gets one of them. So a file is only scanned again when it changed.
    """

    def __init__(self) -> None:
        self.turn = asyncio.Lock()
        self._active: tuple[OpenTask, RecoveryTaskState] | None = None
        self._scans = ScannedFiles()
        self.close()
        # Nothing was open yet, so there is no backup that a task could still have choices for.
        self._number = None

    def close(self) -> None:
        """Forget the backup, with its passphrase and its decrypted files."""

        self._number: int | None = next(_NUMBERS)
        if self._active is not None:
            self._active[1].follow_backup(self._number)
            self.detach()
        self._restore_index: int | None = None
        self._source: BackupSource | None = None
        self._passphrase: str | None = None
        self._sheet_files: tuple[Path, ...] = ()
        self._allow_unsigned = False
        # A worker may still be reading with the previous sessions.
        self._scans.close()
        self._scans = ScannedFiles()
        self._looks = RunningLooks(self._scans)
        self._session = RecoverySession(scans=self._scans)
        self._unsigned_session = RecoverySession(scans=self._scans)
        self._read: BackupReading | None = None
        self._snapshot: OpenBackupSnapshot | None = None
        self._files = ReadFiles()
        self._unlocks: Unlocks | None = None
        self._answer: tuple[NewestAnswer, str] | None = None
        self._expected_newest: str | None = None
        self._trial: SheetTrial | PagesTrial | None = None

    @property
    def number(self) -> int | None:
        """New each time a backup is opened or closed, and the same while that one is changed.

        For work that takes time: what it found is only for the backup with the number of before.
        """

        return self._number

    @property
    def source(self) -> BackupSource | None:
        return self._source

    @property
    def sheet_files(self) -> tuple[Path, ...]:
        return self._sheet_files

    @property
    def passphrase(self) -> str | None:
        return self._passphrase

    @property
    def has_passphrase(self) -> bool:
        return self._passphrase is not None

    @property
    def allow_unsigned(self) -> bool:
        return self._allow_unsigned

    @property
    def snapshot(self) -> OpenBackupSnapshot | None:
        """What was found. None until it was read, and again after something changed."""

        return None if self.needs_reading else self._snapshot

    def note(self, step: OpenStep) -> None:
        """Take over one step of what a worker does, for the papers."""

        if isinstance(step, Unlocks):
            self._unlocks = step
        elif isinstance(step, FileCodes) and not exports_in((step.file,)):
            # The codes of a scan are among the scans, and one copy of a share is enough.
            self._files = self._files.after(replace(step, frames=()))
        else:
            self._files = self._files.after(step)

    def papers(self, stage: Stage, *, looks_at_pages: bool = False) -> PapersFacts:
        """The papers of the backup for the screen: while it is read, locked, or has a problem.

        While nothing is open they tell what a backup needs, whatever the stage.
        While it is read again for a shard or a passphrase, the pages are the ones of before.
        Only missing pages are a problem that the papers can show.

        They unlock once the worker has told so. ``looks_at_pages`` is whether new files are looked
        at before they are added. Then the backup is not read, and nothing unlocks.
        """

        if self._source is None:
            return TO_OPEN
        found, read, last = self.snapshot, self._read, self._snapshot
        unlocking = False
        if stage == "reading" and read is not None and read.source == self._source:
            found = last
        unlocks = self._unlocks
        if stage == "reading" and unlocks is not None and self.matches(unlocks.reading):
            found, unlocking = unlocks.found, True
        problem = last.problem if last is not None else None
        pages_missing = problem is not None and problem.code == "SOURCE_PAGES_MISSING"
        if stage == "problem" and not pages_missing:
            return PapersFacts()
        return papers_facts(
            self._files.with_shards(self._sheet_files),
            found,
            stage=stage,
            sheet_files=self._sheet_files,
            by_passphrase=self.has_passphrase,
            unlocking=unlocking,
            looks_at_pages=looks_at_pages,
            pages_were_missing=pages_missing,
        )

    @property
    def phase(self) -> Phase:
        if self._source is None:
            return "nothing"
        snapshot = self.snapshot
        return "reading" if snapshot is None else snapshot.phase

    @property
    def needs_reading(self) -> bool:
        found = self._snapshot
        return self._source is not None and (
            found is None or not self.matches(self._read, verified=found.signatures == "verified")
        )

    def matches(self, reading: BackupReading | None, *, verified: bool = False) -> bool:
        """Compare inputs without collecting all the files for a worker again.

        Only a completed reading with verified signatures survives an unsigned policy change.
        Reopening the exact same pages starts a new session.
        """

        return (
            reading is not None
            and reading.session is self._session
            and reading.source == self._source
            and reading.passphrase == self._passphrase
            and reading.sheet_files == self._sheet_files
            and (verified or reading.allow_unsigned == self._allow_unsigned)
        )

    def load(self, source: BackupSource) -> None:
        """Open another backup. Nothing of the last one is kept."""

        self.close()
        self._source = source

    def add_pages(self, paths: Iterable[Path]) -> None:
        """Load more pages. An open backup stays open: ``end_trial`` takes back what closes it.

        Sheets that wait are tried again, as the new pages can have others. A page that was loaded
        as a sheet by mistake is only a page from now on.
        """

        added = tuple(paths)
        found, before = self.snapshot, self.reading()
        self._source = self._opened_source().with_files(added)
        wrong = self._wrong_sheet_files()
        self._sheet_files = tuple(
            path
            for path in self._sheet_files
            if path not in wrong or not {path, *path.parents} & {*added}
        )
        if found is None or found.phase != "open":
            return
        waiting, _ = files_to_use(self._sheet_files, found.sheets, by_passphrase=False)
        if waiting:
            self._passphrase = None
        self._trial = PagesTrial(before, self.reading(), found)

    def use_signatures(self, *, text: Path | None = None, codes: Path | None = None) -> None:
        """Read the signatures from a file of their own, or no longer when both are None."""

        if text is not None and codes is not None:
            raise ValueError("Choose one file with signatures, not two.")
        self._source = replace(self._opened_source(), signature_text=text, signature_codes=codes)

    def use_passphrase(self, passphrase: str | None) -> None:
        """Unlock with a passphrase in place of recovery sheets. Signing-key sheets stay loaded."""

        self._opened_source()
        self._passphrase = passphrase or None
        if self._passphrase is not None:
            signing = files_with(self._last_sheets(), "signing_key")
            self._sheet_files = tuple(path for path in self._sheet_files if path in signing)

    def load_sheets(self, paths: Iterable[Path], *, signing_key: bool = False) -> None:
        """Load the sheets that the user chose, in place of those that don't fit.

        An open backup stays open: ``end_trial`` takes back what does not do.
        """

        chosen = tuple(paths)
        found, before = self.snapshot, self.reading()
        wrong = self._wrong_sheet_files()
        self._sheet_files = tuple(path for path in self._sheet_files if path not in wrong)
        self.add_sheets(chosen, keep_passphrase=signing_key)
        if found is not None and found.phase == "open":
            kind = "signing_key" if signing_key else "passphrase"
            self._trial = SheetTrial(before, self.reading(), found, chosen, kind)

    def add_sheets(self, paths: Iterable[Path], *, keep_passphrase: bool = False) -> None:
        """Load sheets in place of the passphrase. Keep it when they are for the signing key."""

        self._opened_source()
        self._sheet_files = tuple(dict.fromkeys((*self._sheet_files, *paths)))
        if not keep_passphrase:
            self._passphrase = None

    def allow_unsigned_pages(self, allow: bool) -> None:
        self._allow_unsigned = allow

    def reading(self) -> BackupReading:
        return BackupReading(
            self._opened_source(),
            self._passphrase,
            self._sheet_files,
            self._allow_unsigned,
            self._session,
            self._unsigned_session,
            self._files.with_shards(self._sheet_files),
        )

    def keeping_scans(self, look: Callable[[], _Found]) -> Callable[[], _Found]:
        """The same look at files, where a file that is loaded next is not scanned again.

        What it scans is kept for the backup that is open now, also when another one is opened
        before the look begins or ends. Nothing stays of what can't be used, nor of a look that
        is stopped before its last file. When it is stopped after that, what can be used stays
        until ``store`` takes over the next reading or the backup is closed. What another look has
        asked for stays while that one goes on.
        """

        return partial(self._look_with, self._scans, self._looks, look)

    def _look_with(
        self, scans: ScannedFiles, looks: RunningLooks, look: Callable[[], _Found]
    ) -> _Found:
        asked = looks.begin()
        usable: tuple[Path, ...] = ()
        try:
            with frame_inputs.scan_store(asked):
                found = look()
            usable = tuple(found.usable)
        finally:
            looks.end(asked)
            # Another look or a reading can go on beside this one, and keeps what it scanned.
            used = (*self._loaded_files(), *looks.files(), *usable)
            scans.keep_only(used, among=asked.files)
        return found

    def _loaded_files(self) -> tuple[Path, ...]:
        # A look asks from its own thread, while the backup can be closed.
        source = self._source
        pages = source.paths if source is not None else ()
        return (*pages, *self._sheet_files)

    def forget_lost_scans(self) -> None:
        """Keep nothing of files that have changed or are gone. They can have shares of the key.

        It looks at every scanned file on the disk, so call it from the worker that has read.
        """

        self._keep_used_scans(look_at_disk=True)

    def _keep_used_scans(self, *, look_at_disk: bool) -> None:
        # A look that goes on forgets its own files in the end.
        scans, used = self._scans, (*self._loaded_files(), *self._looks.files())
        scans.keep_only(used, look_at_disk=look_at_disk)

    def store(self, reading: BackupReading, snapshot: OpenBackupSnapshot) -> bool:
        """Take over what a worker found. False when it is late: something changed since."""

        if not self.matches(reading):
            return False
        self._read, self._snapshot, self._unlocks = reading, snapshot, None
        # A shard that is no longer loaded must not stay in memory. This is the thread of the
        # screen, so the disk is not asked here: ``forget_lost_scans`` has done that.
        self._keep_used_scans(look_at_disk=False)
        self._files = self._files.with_shards(reading.sheet_files)
        newest = snapshot.newest.fingerprint if snapshot.newest is not None else None
        if self._answer is not None and newest is not None and self._answer[1] != newest:
            self._answer = None
        if newest is not None and newest == self._expected_newest:
            self._answer = ("fingerprint", newest)
        return True

    def end_trial(self) -> str | None:
        """After ``store``: go back if the sheets or pages that were just loaded did not do.

        Gives words for the user when something of them can't be used, or not yet. The backup may
        have to be read once more, so look at ``needs_reading`` afterwards.
        """

        trial, self._trial = self._trial, None
        after = self.snapshot
        if trial is None or after is None or not self.matches(trial.tried):
            return None
        end = trial.end(after)
        if end.back_to is not None:
            if end.back_to.source != self._source:
                self._files = end.back_to.read_before
            self._source = end.back_to.source
            self._passphrase = end.back_to.passphrase
            self._sheet_files = end.back_to.sheet_files
            self._trial = end.then
            if end.snapshot is not None:
                self.store(self.reading(), end.snapshot)
        return end.words

    @property
    def newest_answer(self) -> NewestAnswer | None:
        """How the user answered "is this the newest". None when open again."""

        newest = self._newest_fingerprint()
        if self._answer is None or self._answer[1] != newest:
            return None
        return self._answer[0]

    def say_newest_is_last(self) -> None:
        """The user says that nothing newer was printed."""

        self._answer = ("said_last", self._require_newest())

    def newest_matches(self, match: FingerprintMatch) -> bool:
        """The user compared the fingerprint. Only a match with the newest version answers."""

        if match.fingerprint is None or match.fingerprint != self._newest_fingerprint():
            return False
        self._answer = ("fingerprint", match.fingerprint)
        return True

    def expect_newest(self, fingerprint: str) -> None:
        """An update was just made. Once it is loaded, its fingerprint answers the question."""

        self._expected_newest = fingerprint

    def forget_answer(self) -> None:
        self._answer = None

    def asks_newest(self, task: OpenTask) -> bool:
        """Whether the task waits only for the answer. False while ``why_not`` has a reason."""

        snapshot = self.snapshot
        return (
            snapshot is not None
            and snapshot.why_not(task) is None
            and snapshot.needs_newest(task)
            and self.newest_answer is None
        )

    @property
    def answer_words(self) -> str | None:
        """What the user answered, for the row of the newest version."""

        snapshot, answer = self.snapshot, self.newest_answer
        if snapshot is None or snapshot.newest is None or answer is None:
            return None
        index = snapshot.newest.index
        name = f"{index:02}" if index else "the original"
        if answer == "fingerprint":
            return f"The fingerprint matches {name}."
        return f"You said {name} is the last one."

    def why_not(self, task: OpenTask) -> str | None:
        """Why the task can't use the backup now, in words. None when it can."""

        refusal = self.refusal(task)
        return refusal.words if refusal is not None else None

    def refusal(self, task: OpenTask) -> Refusal | None:
        """The same with what the user can load to change that."""

        snapshot = self.snapshot
        if snapshot is not None:
            return snapshot.refusal(task)
        return Refusal("Open a backup first" if self._source is None else STILL_READING)

    def choose_version(self, index: int) -> str | None:
        """Choose the original (0) or an update. The newest follows additional pages."""

        snapshot = self.snapshot
        version = snapshot.version(index) if snapshot is not None else None
        if version is None:
            return "It isn't loaded."
        if version.state != "usable":
            return f"{version.name.capitalize()}: {version.words}."
        self._restore_index = None if version.is_newest else index
        return None

    @property
    def active_task(self) -> OpenTask | None:
        return self._active[0] if self._active is not None else None

    def activate(self, task: OpenTask, state: RecoveryTaskState) -> None:
        """Only the current request borrows the backup and its session."""

        if self._number is None:
            return
        if self._active is not None and self._active[1] is not state:
            self.detach()
        state.follow_backup(self._number)
        if self._source is not None:
            self._active = task, state
            self._set_inputs(task, state, self._source)

    def detach(self) -> None:
        """Forget the borrowed inputs and cached secrets. Keep the user's task choices."""

        if self._active is None:
            return
        task, state = self._active
        self._active = None
        self._set_inputs(task, state, None)
        if isinstance(state, ContentRecoveryTaskState):
            state.parsed_recovery_text()
        if isinstance(state, AddFilesRequest):
            state.clear_review()

    def _set_inputs(
        self, task: OpenTask, state: RecoveryTaskState, source: BackupSource | None
    ) -> None:
        """Sheets that can't be used or wait beside a passphrase stay here."""

        fields = type(state).model_fields
        if isinstance(state, RestoreRequest):
            set_restore_target(state, self._restore_index if source is not None else None)
        if source is None:
            source = BackupSource("files")
            sheets = for_signing = ()
            answer = snapshot = passphrase = None
            session = RecoverySession()
        else:
            sheets, for_signing = files_to_use(
                self._sheet_files, self._last_sheets(), by_passphrase=self.has_passphrase
            )
            answer, snapshot, passphrase = self.newest_answer, self.snapshot, self._passphrase
            session = self._unsigned_session if snapshot and snapshot.unsigned else self._session

        pages = source.paths if source.takes_files else ()
        folder = pages[0] if "backup_folder" in fields and source.form == "folder" else None
        if folder is not None:
            pages = ()
        if task == "replace_recovery_docs":
            # A scan can hold both kinds of sheet. Keep it with the pages for a new set.
            # replace_to_run separates old signing sheets only for a compatible reprint.
            pages = (*pages, *scans_in(for_signing))
        values = {
            "source_paths": list(pages),
            "backup_folder": folder,
            "recovery_text": source.text,
            "recovery_text_file": source.paths[0] if source.form == "text_file" else None,
            "payloads_file": source.paths[0] if source.form == "export" else None,
            "auth_text_file": source.signature_text,
            "auth_payloads_file": source.signature_codes,
            "passphrase": passphrase,
            "recovery_documents": list(scans_in(sheets)),
            "recovery_payload_files": list(exports_in(sheets)),
            "signing_key_recovery_payload_files": list(exports_in(for_signing)),
            "signing_key_recovery_documents": [],
            "expected_head_doc_hash": (
                self._newest_fingerprint() if answer == "fingerprint" else None
            ),
            "allow_stale_head": answer == "said_last"
            or (snapshot is not None and not snapshot.needs_newest(task)),
            "allow_unsigned": snapshot is not None and snapshot.unsigned,
        }
        for name, value in values.items():
            if name in fields and getattr(state, name) != value:
                setattr(state, name, value)
        state.use_recovery_session(session)

    def _opened_source(self) -> BackupSource:
        if self._source is None:
            raise ValueError("No backup is open.")
        return self._source

    def _last_sheets(self) -> tuple[CheckedSheet, ...]:
        return self._snapshot.sheets if self._snapshot is not None else ()

    def _wrong_sheet_files(self) -> frozenset[Path | None]:
        """The files in which no sheet fits."""

        sheets = self._last_sheets()
        fitting = {sheet.file for sheet in sheets if sheet.fits}
        return frozenset({sheet.file for sheet in sheets} - fitting)

    def _newest_fingerprint(self) -> str | None:
        snapshot = self.snapshot
        newest = snapshot.newest if snapshot is not None else None
        return newest.fingerprint if newest is not None else None

    def _require_newest(self) -> str:
        fingerprint = self._newest_fingerprint()
        if fingerprint is None:
            raise ValueError("The backup is not open yet.")
        return fingerprint


def set_restore_target(state: RestoreRequest, index: int | None) -> None:
    """None follows the newest. Zero always means the original."""

    state.extension_doc_hash = None
    state.extension_index = index or None
    if index is None:
        state.target = "latest"
    else:
        state.target = "specific_update" if index else "original"


def look_for_sheets_among_pages(state: RecoveryTaskState) -> None:
    """Let a filled task see that sheets among the pages unlock the backup.

    A task without a passphrase and without loaded sheets refuses to run until it has looked at
    its pages. That is quick after ``read_backup``, but looks at the disk: call it from a worker.
    """

    if not (state.passphrase or state.recovery_documents or state.recovery_payload_files):
        state.assess_source()


# The screens and the other tasks get what they need of the other two modules from here.
__all__ = [
    "BackupSource",
    "LoadedVersion",
    "NewestAnswer",
    "NewestQuestion",
    "OpenBackup",
    "OpenBackupSnapshot",
    "OpenProblem",
    "OpenTask",
    "Phase",
    "look_for_sheets_among_pages",
    "read_backup",
    "set_restore_target",
]
