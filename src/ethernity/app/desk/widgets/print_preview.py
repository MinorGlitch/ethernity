"""The print preview shared by tasks that produce PDFs."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import replace

from textual import on, work
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.widgets import Label, ListView

from ethernity.app.desk.pictures.page import PageView
from ethernity.app.desk.printing.choices import PrintField
from ethernity.app.desk.printing.design_preview import open_design_preview
from ethernity.app.desk.printing.drawing import DrawPage
from ethernity.app.desk.printing.page_plan import DocumentPages, DocumentRow
from ethernity.app.desk.widgets.controls import DocumentItem, DocumentList
from ethernity.app.desk.widgets.parts import Words, slab_head
from ethernity.jobs.shared.documents import DocumentKind
from ethernity.page_sizes import paper_size_display_name


class PrintPreview(Vertical):
    """Own the selected PDF, its first page and the keys for changing print choices.

    The task decides which documents to make and which paper and design combinations work.
    A count can change the rows while the user is moving through them.
    """

    BINDINGS = [
        Binding("s", "next_paper", "paper size"),
        Binding("o", "open_sample", "sample PDF"),
    ]

    class Step(Message):
        """One of the two choices moved. The task applies it to its request."""

        def __init__(self, field: PrintField, step: int) -> None:
            super().__init__()
            self.field = field
            self.step = step

    def __init__(
        self,
        *,
        planned: bool = False,
        tell: Callable[[str], None] | None = None,
        compact: bool = False,
    ) -> None:
        self._page = PageView()
        self._page.planned = planned
        self._list = DocumentList()
        self._design = Words(classes="slab-fact" if compact else "design")
        self._paper = None if compact else Words(classes="paper")
        if self._paper is None:
            # Settings has its own paper control and uses S to retry a save.
            head = Horizontal(
                Label("Prints", classes="slab-title"), self._design, classes="slab-head"
            )
        else:
            head = slab_head(
                "Prints",
                Label("‹", classes="arrow"),
                self._design,
                Label("›", classes="arrow"),
                self._paper,
            )
        super().__init__(head, self._page, self._list, classes="slab prints")
        self._tell = tell
        self._lit: DocumentKind = "backup"
        self._documents: tuple[DocumentPages, ...] = ()
        self._draw: DrawPage | None = None

    def show_plan(
        self,
        rows: tuple[DocumentRow, ...],
        documents: tuple[DocumentPages, ...],
        draw: DrawPage,
    ) -> None:
        """Show the rows and draw the first PDF of the highlighted kind."""

        paper = paper_size_display_name(draw.paper_size)
        if self._paper is None:
            self._design.words = f"{draw.design.title()} {paper}"
        else:
            self._design.words = draw.design.title()
            self._paper.words = paper
        self._list.documents = rows
        self._documents, self._draw = documents, draw
        self._show_page()

    def select(self, kind: DocumentKind) -> None:
        """Bring the paper that needs attention into view, for example the guide on Rebuild."""

        def light() -> None:
            for index, row in enumerate(self._list.documents):
                if row.kind == kind:
                    self._list.index = index
                    break

        # Run behind DocumentList's queued row update, including its asynchronous mount.
        self._list.call_next(light)

    @on(ListView.Highlighted)
    def look_at_document(self, event: ListView.Highlighted) -> None:
        event.stop()
        if isinstance(event.item, DocumentItem) and event.item.document.kind != self._lit:
            self._lit = event.item.document.kind
            self._show_page()

    def _show_page(self) -> None:
        if not self._documents or self._draw is None:
            return
        document = next(
            (doc for doc in self._documents if doc.kind == self._lit), self._documents[0]
        )
        old = self._page.document
        if old is not None and old.pages != document.pages:
            # Drop the old count immediately, even while the next drawing is being prepared.
            self._page.document = replace(old, pages=None)
        self.draw_page(self._draw, document)

    @work(group="page", exclusive=True, description="Read how a page looks")
    async def draw_page(self, draw: DrawPage, document: DocumentPages) -> None:
        self._page.document = await asyncio.to_thread(draw, document)

    @on(DocumentList.DesignStepped)
    def change_design(self, event: DocumentList.DesignStepped) -> None:
        event.stop()
        self.post_message(self.Step("design", event.step))

    def action_next_paper(self) -> None:
        self.post_message(self.Step("paper_size", 1))

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "next_paper":
            return self._paper is not None
        if action == "open_sample":
            return self._tell is not None
        return super().check_action(action, parameters)

    @work(group="sample", exclusive=True, description="Make a sample PDF and open it")
    async def action_open_sample(self) -> None:
        if self._tell is not None and self._draw is not None:
            await open_design_preview(self._draw.design, self._draw.paper_size, self._tell)
