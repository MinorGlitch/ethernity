"""Independent print and restore panes."""

from __future__ import annotations

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import HorizontalGroup, Vertical, VerticalScroll
from textual.reactive import var
from textual.widgets import Button, Static

from ethernity.app.widgets.design_preview import DesignPreview
from ethernity.app.widgets.static_text import update_static_text
from ethernity.app.workspaces.workspace_controls import group, value
from ethernity.core.execution_control import ExecutionControl, OperationCancelled
from ethernity.tasks.backup_facts import BackupFacts
from ethernity.tasks.file_summary import format_count
from ethernity.tasks.presentation.models import SourceBodyPresentation, TaskPresentation
from ethernity.tasks.restore import InspectionKey, RestoreTaskState


class PrintPreview(VerticalScroll):
    """Show the actual plan. Only explicit requests render a sample PDF."""

    layout_choice: var[tuple[str, str] | None] = var(None, init=False)
    plan: var[tuple[BackupFacts, str] | None] = var(None, init=False)

    def compose(self) -> ComposeResult:
        yield Static("Page design", classes="preview-heading")
        yield DesignPreview(id="backup-design-preview")
        yield Static("Documents", classes="preview-heading")
        yield Static("", id="proof-details", markup=False)
        yield Static("Print estimate", classes="preview-heading")
        yield Static("", id="proof-estimate", markup=False)

    def sync(self, presentation: TaskPresentation, facts: BackupFacts) -> None:
        layout = group(presentation, "print")
        self.layout_choice = value(layout, "design"), value(layout, "paper")
        self.plan = facts, group(presentation, "files").status_summary

    def watch_layout_choice(self, choice: tuple[str, str]) -> None:
        self.query_one(DesignPreview).set_layout(*choice)

    def watch_plan(self, plan: tuple[BackupFacts, str]) -> None:
        facts, status = plan
        details = Text()
        for index, doc in enumerate(facts.documents, 1):
            if index > 1:
                details.append("\n")
            details.append(f"{index:02}   ", style="dim")
            details.append(doc.label)
        self.query_one("#proof-details", Static).update(details)
        estimate = facts.estimate
        info = (
            format_count(estimate.qr_count, "QR code")
            if estimate
            else facts.estimate_error or status
        )
        update_static_text(self.query_one("#proof-estimate", Static), info)


PREVIEW_TITLES = {"backup": "Print overview", "restore": "Files to restore"}


class WorkspacePreview(Vertical):
    """Separate scrolling, with explicit, cancellable file inspection for restore."""

    def __init__(self, *, id: str) -> None:
        super().__init__(id=id)
        self._inspection: ExecutionControl | None = None
        self._inspection_key: InspectionKey | None = None
        self._has_result = False
        self._preview_task: str | None = None
        self._frame: tuple[object, ...] | None = None

    def compose(self) -> ComposeResult:
        with HorizontalGroup(classes="pane-heading"):
            yield Static("", id="preview-title")
            yield Button("Back", id="close-preview")
        yield PrintPreview()
        with VerticalScroll(id="restore-preview"):
            yield Static("", id="restore-inventory", markup=False)
            yield Button(
                "Inspect files",
                id="inspect-files",
                tooltip="List the selected version's files without writing anything",
            )

    @staticmethod
    def supports(task: str) -> bool:
        """Only tasks with a computed result get a pane; the rest use the full width."""
        return task in PREVIEW_TITLES

    def focus_content(self) -> None:
        backup = self._preview_task == "backup"
        selector = "#backup-design-preview" if backup else "#restore-preview"
        self.call_after_refresh(self.query_one(selector).focus)

    def sync(
        self,
        presentation: TaskPresentation,
        facts: BackupFacts | None,
        *,
        inspection_key: InspectionKey | None,
        locked: bool,
    ) -> None:
        key = None if locked else inspection_key
        frame = (presentation, facts, key, locked)
        if self._frame == frame:
            return
        self._frame = frame
        if key != self._inspection_key:
            self.cancel_inspection()
            self._inspection_key = key
        self.disabled = locked
        task = presentation.task_key
        if self._preview_task != task:
            self._preview_task = task
            self.query_one(PrintPreview).display = task == "backup"
            self.query_one("#restore-preview").display = task == "restore"
            update_static_text(
                self.query_one("#preview-title", Static), PREVIEW_TITLES.get(task, "")
            )
        if facts is not None:
            self.query_one(PrintPreview).sync(presentation, facts)
        elif task == "restore":
            self._sync_restore(presentation)

    def _sync_restore(self, presentation: TaskPresentation) -> None:
        assert presentation.workflow is not None
        steps = {step.key: step for step in presentation.workflow.steps}
        source = steps["source"].body
        assert isinstance(source, SourceBodyPresentation)
        blocker = next(
            (issue for issue in presentation.summary.blockers if issue.section != "output"), None
        )
        button = self.query_one("#inspect-files", Button)
        if blocker or source.loading:
            self.cancel_inspection()
        button.disabled = blocker is not None or source.loading or self._inspection is not None
        if self._inspection or self._has_result:
            return
        hint = "Load and unlock the backup to list its files." if blocker else ""
        update_static_text(self.query_one("#restore-inventory", Static), hint)

    def invalidate_changed_inputs(self, state: RestoreTaskState) -> None:
        if self._inspection_key and state.inspection_inputs() != self._inspection_key.inputs:
            self.cancel_inspection()
            self.query_one("#inspect-files", Button).disabled = True
            self._frame = None

    def cancel_inspection(self) -> None:
        if self._inspection is not None:
            self._inspection.request_cancel()
            self._inspection = None
        self._has_result = False
        update_static_text(self.query_one("#restore-inventory", Static), "")

    def inspect_files(self, state: RestoreTaskState) -> None:
        button = self.query_one("#inspect-files", Button)
        if self._inspection or button.disabled or self.disabled:
            return
        control = self._inspection = ExecutionControl()
        button.disabled = True
        self.query_one("#restore-inventory", Static).update("Reading the selected version...")
        snapshot = RestoreTaskState.model_validate(state.model_dump())
        self.run_worker(self._inspect(snapshot, control), group="restore-inventory", exclusive=True)

    async def _inspect(self, snapshot: RestoreTaskState, control: ExecutionControl) -> None:
        try:
            inventory = await control.run_in_thread(snapshot.inspect_files)
        except OperationCancelled:
            return
        except (ValueError, RuntimeError, OSError):
            result = (
                "Could not read this version. Check the source, signatures and unlock information."
            )
        else:
            version = f"Update {inventory.update}" if inventory.update else "Original backup"
            size = sum(size for _, size in inventory.files)
            status = "Unauthenticated source"
            if inventory.authenticated:
                status = (
                    "Fingerprint matched"
                    if inventory.matched_head
                    else "Signed · newer updates may exist"
                )
            rows = [version, status, ""]
            rows.extend(f"{path}   {length:,} B" for path, length in inventory.files)
            rows.append(f"\n{format_count(len(inventory.files), 'file')}   /   {size:,} bytes")
            result = "\n".join(rows)
        if self.is_attached and self._inspection is control:
            self._inspection = None
            self._has_result = True
            self.query_one("#restore-inventory", Static).update(result)
            self.query_one("#inspect-files", Button).disabled = False
