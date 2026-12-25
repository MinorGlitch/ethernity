from __future__ import annotations

from textual.app import ComposeResult
from textual.widget import Widget
from textual.widgets import ContentSwitcher

from ethernity.app.workflow_registry import workflow_definition
from ethernity.app.workspaces.backup import BackupWorkspace
from ethernity.app.workspaces.document import DocumentWorkspace
from ethernity.app.workspaces.kit import KitWorkspace
from ethernity.app.workspaces.maintenance import AddFilesWorkspace, RebuildWorkspace
from ethernity.app.workspaces.replace_recovery import ReplaceRecoveryWorkspace
from ethernity.app.workspaces.restore import RestoreWorkspace
from ethernity.app.workspaces.workspace_controls import BaseWorkspace
from ethernity.tasks.presentation.models import TaskPresentation

_WORKSPACES = {
    workspace.task_key: workspace
    for workspace in (
        BackupWorkspace,
        RestoreWorkspace,
        AddFilesWorkspace,
        RebuildWorkspace,
        ReplaceRecoveryWorkspace,
        KitWorkspace,
    )
}


class TaskWorkspaces(Widget):
    """Task-specific center workspaces."""

    def compose(self) -> ComposeResult:
        backup = BackupWorkspace(id="backup-workspace")
        self._workspaces: dict[str, BaseWorkspace] = {"backup-workspace": backup}
        self._switcher = ContentSwitcher(initial="backup-workspace", id="task-workspace-switcher")
        with self._switcher:
            yield backup

    async def prepare(self, presentation: TaskPresentation) -> None:
        """Mount a workspace once, retaining its controls when switching away."""
        task = presentation.task_key
        workspace_id = workflow_definition(task).workspace_id
        if workspace_id is None or workspace_id in self._workspaces:
            return
        workspace_type = _WORKSPACES[task]
        if issubclass(workspace_type, DocumentWorkspace):
            assert presentation.workflow is not None
            workspace = workspace_type(presentation.workflow, id=workspace_id)
        else:
            workspace = workspace_type(id=workspace_id)
        await self._switcher.add_content(workspace)
        self._workspaces[workspace_id] = workspace

    def update_presentation(self, presentation: TaskPresentation) -> None:
        if presentation.task_key == "settings":
            return
        definition = workflow_definition(presentation.task_key)
        if definition.workspace_id is None:
            return
        self._switcher.current = definition.workspace_id
        self._workspaces[definition.workspace_id].update_presentation(presentation)
