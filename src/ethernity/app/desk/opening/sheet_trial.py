"""What becomes of sheets and pages that were loaded into an open backup.

The core takes a passphrase or recovery sheets, never both. So the backup is read with the sheets
alone. When they don't open it, the passphrase comes back and the backup is as open as before.
It is the same with more pages: those that would close the backup are not added.
``OpenBackup`` begins and ends a trial.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path

from ethernity.app.desk.opening.backup_snapshot import BackupReading, OpenBackupSnapshot
from ethernity.app.desk.opening.sheets import CheckedSheet
from ethernity.jobs.shared.backup_facts import SheetKind

_OTHER_PAGES = "These pages don't fit this backup"
_DID_NOT_OPEN = frozenset({"PASSPHRASE_DID_NOT_OPEN", "SHEETS_DID_NOT_OPEN"})


@dataclass(frozen=True, slots=True)
class TrialEnd:
    """How a trial ended.

    - ``words`` are for the user. None when what was loaded does what it was loaded for.
    - ``back_to`` is what is loaded from now on. None when it stays as it was tried.
    - ``snapshot`` is what is known then. None when the backup has to be read once more.
    - ``then`` is the trial that this reading ends.
    """

    words: str | None = None
    back_to: BackupReading | None = field(default=None, repr=False)
    snapshot: OpenBackupSnapshot | None = field(default=None, repr=False)
    then: PagesTrial | None = None


@dataclass(frozen=True, slots=True)
class SheetTrial:
    """An open backup that is read once more: ``tried`` in place of ``before``.

    ``found`` is what was known before. ``asked`` are the files that the user chose as sheets of
    this ``kind``.
    """

    before: BackupReading = field(repr=False)
    tried: BackupReading = field(repr=False)
    found: OpenBackupSnapshot = field(repr=False)
    asked: tuple[Path, ...]
    kind: SheetKind

    def end(self, after: OpenBackupSnapshot) -> TrialEnd:
        opened = after.phase == "open"
        waiting = replace(self.tried, passphrase=self.before.passphrase)
        if after.phase == "failed":
            # The pages are the same, so what was found before is no longer true of them.
            return TrialEnd(back_to=waiting)

        chosen = [sheet for sheet in after.sheets if sheet.file in self.asked]
        fault = _fault_of(chosen, self.kind)
        useless = self.kind == "signing_key" and all(sheet.kind != self.kind for sheet in chosen)
        if opened and not useless:
            wrong = any(not sheet.fits for sheet in chosen)
            return TrialEnd(f"{fault}. It is not used." if wrong else None)

        by_passphrase = self.before.passphrase is not None
        still = "The backup is still open."
        if by_passphrase:
            still = "The passphrase still opens this backup."
        if by_passphrase and after.phase == "locked" and after.problem is None:
            # Too few so far. They wait, and count when others are loaded.
            words = f"{fault or after.needs}. {still}"
            found = replace(self.found, sheets=after.sheets)
            return TrialEnd(words, waiting, found)
        problem = after.problem.words if after.problem is not None else None
        words = f"{fault or problem or 'These shards are not enough'}. {still}"
        return TrialEnd(words, self.before, self.found)


@dataclass(frozen=True, slots=True)
class PagesTrial:
    """An open backup that is read with more pages: ``tried`` in place of ``before``.

    ``found`` is what was known before. With new pages, sheets that wait beside a passphrase are
    tried first, without it.
    """

    before: BackupReading = field(repr=False)
    tried: BackupReading = field(repr=False)
    found: OpenBackupSnapshot = field(repr=False)

    def end(self, after: OpenBackupSnapshot) -> TrialEnd:
        opened = after.phase == "open"
        if not opened and self.tried.passphrase != self.before.passphrase:
            again = replace(self.tried, passphrase=self.before.passphrase)
            return TrialEnd(back_to=again, then=replace(self, tried=again))

        new_sheets = [sheet for sheet in after.sheets if sheet not in self.found.sheets]
        stray = next((sheet.words for sheet in new_sheets if not sheet.fits), None)
        if not opened:
            problem = after.problem
            reason = problem.words if problem is not None else after.needs
            if problem is not None and problem.code in _DID_NOT_OPEN:
                # The same opened it before, so it is the new pages that are wrong.
                reason = _OTHER_PAGES
            # The first pages can be gone by now, so a reading that failed says little about them.
            known = self.found if after.phase == "locked" else None
            return self._nothing_added(stray or reason, known)
        if after.foreign_documents > self.found.foreign_documents:
            return self._nothing_added(_OTHER_PAGES, self.found)
        if stray is None:
            return TrialEnd()
        if after.documents > self.found.documents or any(sheet.fits for sheet in new_sheets):
            return TrialEnd(f"{stray}. It is not used.")
        return self._nothing_added(stray, self.found)

    def _nothing_added(self, reason: str | None, known: OpenBackupSnapshot | None) -> TrialEnd:
        return TrialEnd(f"{reason}. Nothing is added.", self.before, known)


def _fault_of(chosen: Iterable[CheckedSheet], kind: SheetKind) -> str | None:
    """What is wrong with the files the user chose. None when nothing is."""

    sheets = tuple(chosen)
    wrong = next((sheet.words for sheet in sheets if not sheet.fits), None)
    if wrong is not None or any(sheet.kind == kind for sheet in sheets):
        return wrong
    if kind == "passphrase":
        return "This is a signing-key shard"
    return "This is not a signing-key shard"


__all__ = ["PagesTrial", "SheetTrial", "TrialEnd"]
