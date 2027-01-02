"""Turn one planned document into a page for a preview, a run or its printed check."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from ethernity.app.desk.pictures.page import Document
from ethernity.app.desk.printing.page_plan import DocumentPages
from ethernity.app.desk.printing.page_sketch import PrintedDocument, page_sketch
from ethernity.app.desk.task_types import TaskKey
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.shared.backup_facts import SheetQuorum
from ethernity.jobs.shared.documents import DocumentKind
from ethernity.render.types import ShardPosition

_PageLabel = Literal["numbered", "group", "title"]

# What stands on a page that is too narrow for its title.
_SHORT_NAMES: dict[DocumentKind, str] = {
    "backup": "MAIN",
    "guide": "RECOVERY",
    "inventory": "INVENTORY",
    "sheet": "SHARD",
    "signing_sheet": "KEY SHARD",
    "kit": "KIT",
}


@dataclass(frozen=True, slots=True)
class DrawPage:
    """The print choices captured for a preview or a run. Draw each page in a worker."""

    design: str
    paper_size: str
    made_by: TaskKey
    recovery: SheetQuorum | None = None
    signing: SheetQuorum | None = None
    update_number: int | None = None
    backup_id: str | None = None
    guide_holds_passphrase: bool = False
    label: _PageLabel = "numbered"

    def __call__(self, document: DocumentPages, /, page: int = 1) -> Document:
        kind = document.kind
        sheet = self._position(document)
        printed = PrintedDocument(
            kind, self.made_by, sheet, self.update_number, self.backup_id, document.codes
        )
        sketch = page_sketch(self.design, self.paper_size, printed, page, document.pages)
        name = _SHORT_NAMES[kind]
        if self.label == "title":
            name = sketch.title
        elif kind == "backup" and self.made_by == "add_files":
            name = "UPDATE"
        elif self.label == "numbered" and sheet is not None:
            name = f"{name} {sheet.index}"
        return Document(
            kind=kind,
            page=sketch,
            name=name,
            pages=document.pages,
            holds_passphrase=kind == "guide" and self.guide_holds_passphrase,
        )

    def _position(self, document: DocumentPages) -> ShardPosition | None:
        if document.kind not in ("sheet", "signing_sheet"):
            return None
        quorum = self.signing if document.kind == "signing_sheet" else self.recovery
        if quorum is None:
            return None
        number = document.number or 1
        total = quorum.total
        if self.made_by == "add_files":
            # An older sheet can belong to a larger or smaller set than the new ones.
            total = max(number, document.total or total)
        elif self.made_by == "rebuild":
            total = max(number, total)
        return ShardPosition(index=number, total=total, threshold=min(quorum.required, total))


def backup_drawing(state: BackupRequest, *, label: _PageLabel = "numbered") -> DrawPage:
    """The run numbers each sheet, the preview groups them and settings uses the full title."""

    facts = state.facts()
    return DrawPage(
        state.design,
        state.paper_size,
        "backup",
        facts.recovery,
        facts.signing_recovery,
        label=label,
    )


__all__ = ["DrawPage", "backup_drawing"]
