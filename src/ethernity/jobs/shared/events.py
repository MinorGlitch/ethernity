#!/usr/bin/env python3
# Copyright (C) 2026 Alex Stoyanov
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License along with this program.
# If not, see <https://www.gnu.org/licenses/>.

from __future__ import annotations

from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from enum import Enum, auto
from pathlib import Path
from typing import Any, TypeAlias

from ethernity.core.execution_control import begin_final_write, cancellation_point
from ethernity.jobs.shared.documents import DocumentKind
from ethernity.jobs.shared.notices import WorkflowNotice
from ethernity.render import doc_types


@dataclass
class CommandError(ValueError):
    code: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        ValueError.__init__(self, self.message)


class Phase(Enum):
    PLAN = auto()
    CONFIGURATION = auto()
    INPUT = auto()
    SOURCE = auto()
    SCAN = auto()
    AUTHENTICATION = auto()
    UNLOCK = auto()
    DECRYPT = auto()
    PREPARE = auto()
    ENCRYPT = auto()
    SHARD = auto()
    GENERATE = auto()
    OUTPUT = auto()
    RENDER = auto()
    VALIDATE = auto()
    VERIFY = auto()
    WRITE = auto()
    PUBLISH = auto()
    SAVE = auto()


@dataclass(frozen=True, slots=True)
class Destination:
    path: Path


@dataclass(frozen=True, slots=True)
class Scanned:
    current: int


@dataclass(frozen=True, slots=True)
class FilesRead:
    current: int
    total: int | None = None


@dataclass(frozen=True, slots=True)
class LoadedFiles:
    files: tuple[tuple[str, int], ...] = field(repr=False)


@dataclass(frozen=True, slots=True)
class FilesWritten:
    current: int
    total: int


@dataclass(frozen=True, slots=True)
class QrReduced:
    requested: int
    effective: int
    encrypted_bytes: int


@dataclass(frozen=True, slots=True)
class Documents:
    total: int


@dataclass(frozen=True, slots=True)
class DocumentDone:
    """One validated PDF, still in staging until publication."""

    kind: DocumentKind
    current: int
    total: int
    number: int | None = None
    share_count: int | None = None


@dataclass(frozen=True, slots=True)
class PageDrawn:
    kind: DocumentKind
    current: int
    total: int


@dataclass(frozen=True, slots=True)
class PageChecked:
    kind: DocumentKind
    current: int
    total: int


@dataclass(frozen=True, slots=True)
class SheetRead:
    current: int
    total: int
    number: int


class KeyCheck(Enum):
    KEY = auto()
    OPEN = auto()


Event: TypeAlias = (
    Phase
    | Destination
    | Scanned
    | FilesRead
    | LoadedFiles
    | FilesWritten
    | QrReduced
    | Documents
    | DocumentDone
    | PageDrawn
    | PageChecked
    | SheetRead
    | KeyCheck
    | WorkflowNotice
)
_REPORT: ContextVar[Callable[[Event], None] | None] = ContextVar("report", default=None)


@contextmanager
def event_session(callback: Callable[[Event], None]) -> Generator[None, None, None]:
    token = _REPORT.set(callback)
    try:
        yield
    finally:
        _REPORT.reset(token)


def report(event: Event) -> None:
    """Phase and progress reports are cancellation points, including without a listener."""
    if not isinstance(event, Destination | WorkflowNotice | QrReduced):
        cancellation_point()
    callback = _REPORT.get()
    if callback is not None:
        callback(event)


def emit_finalizing() -> None:
    """Announce the point after which cancellation can no longer undo the run."""
    begin_final_write()
    report(Phase.SAVE)


# Adapt the renderer's document types once, at the edge of the job.
_KINDS: dict[str, DocumentKind] = {
    doc_types.DOC_TYPE_MAIN: "backup",
    doc_types.DOC_TYPE_RECOVERY: "guide",
    doc_types.DOC_TYPE_KIT_INDEX: "inventory",
    doc_types.DOC_TYPE_SHARD: "sheet",
    doc_types.DOC_TYPE_SIGNING_KEY_SHARD: "signing_sheet",
    doc_types.DOC_TYPE_KIT: "kit",
}


def report_render_page(doc_type: str, current: int, total: int) -> None:
    report(PageDrawn(_KINDS[doc_type], current, total))


def report_checked_page(doc_type: str, current: int, total: int) -> None:
    report(PageChecked(_KINDS[doc_type], current, total))
