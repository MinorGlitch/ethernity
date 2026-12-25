from __future__ import annotations

from textual.app import ComposeResult
from textual.containers import VerticalGroup
from textual.reactive import var
from textual.widgets import Static

from ethernity.app.widgets.collapsible import AppCollapsible
from ethernity.app.widgets.form import FormRow, FormSection
from ethernity.app.widgets.static_text import update_static_text
from ethernity.app.widgets.workflow.controls import InlineNotice
from ethernity.app.workspaces.document import DocumentWorkspace
from ethernity.app.workspaces.workspace_controls import (
    QR_DENSITY_HELP,
    SIGNATURE_SOURCE_OPTIONS,
    control_value,
    field_row,
    group,
    labeled_select_row,
    update_buttons,
    update_issue_note,
    value,
)
from ethernity.tasks.presentation.models import TaskPresentation, WorkspaceAction, WorkspaceGroup


class MaintenanceWorkspace(DocumentWorkspace):
    """Update and rebuild share the same verification and density controls."""

    advanced: var[WorkspaceGroup | None] = var(None, init=False)

    def section_options(self, key: str) -> ComposeResult:
        prefix = self.task_key.replace("_", "-")
        if key == "source":
            with VerticalGroup(id=f"{prefix}-verification-section", classes="workspace-options"):
                with AppCollapsible(title="Verification", id=f"{prefix}-verification-options"):
                    yield labeled_select_row(
                        "Signatures from",
                        f"workspace-{prefix}-signature-source",
                        SIGNATURE_SOURCE_OPTIONS,
                    )
                yield InlineNotice(id=f"{prefix}-verification-notice")
        elif key == "output":
            with VerticalGroup(id=f"{prefix}-qr-section", classes="workspace-options"):
                with AppCollapsible(title="QR density", id=f"{prefix}-qr-options"):
                    yield field_row(
                        "Density",
                        f"{prefix}-qr-chunk-size-value",
                        WorkspaceAction(f"workspace-{prefix}-qr-chunk-size", "Set QR density..."),
                        tooltip=QR_DENSITY_HELP,
                    )
                yield InlineNotice(id=f"{prefix}-qr-notice")

    def update_presentation(self, presentation: TaskPresentation) -> None:
        super().update_presentation(presentation)
        self.advanced = group(presentation, "advanced")
        prefix = self.task_key.replace("_", "-")
        update_issue_note(
            self, f"{prefix}-qr-notice", presentation, f"{self.task_key.upper()}_CUSTOM_QR_DENSITY"
        )
        update_issue_note(
            self,
            f"{prefix}-verification-notice",
            presentation,
            f"{self.task_key.upper()}_SIGNATURE_SOURCE_CONFLICT",
        )

    def watch_advanced(self, advanced: WorkspaceGroup) -> None:
        prefix = self.task_key.replace("_", "-")
        self.query_one(f"#{prefix}-verification-options", AppCollapsible).set_heading(
            "Verification", value(advanced, "signature-source")
        )
        self.query_one(f"#{prefix}-qr-options", AppCollapsible).set_heading(
            "QR density", value(advanced, "qr-chunk-size")
        )
        self.sync_selects(advanced, {"signature-source": f"#workspace-{prefix}-signature-source"})
        self.sync_values(advanced, {"qr-chunk-size": f"#{prefix}-qr-chunk-size-value"})
        update_buttons(self, advanced.actions)


class RebuildWorkspace(MaintenanceWorkspace):
    task_key = "rebuild"


class AddFilesWorkspace(MaintenanceWorkspace):
    task_key = "add_files"

    def section_options(self, key: str) -> ComposeResult:
        yield from super().section_options(key)
        if key == "files":
            with VerticalGroup(id="add-files-paths-section", classes="workspace-options"):
                with AppCollapsible(
                    title="File paths",
                    id="add-files-paths-options",
                ):
                    yield field_row(
                        "Base folder",
                        "add-files-base-dir-value",
                        WorkspaceAction("workspace-add-files-base-dir", "Choose base folder..."),
                    )
            with FormSection("Update series", id="add-files-series-section"):
                yield labeled_select_row(
                    "Mode",
                    "workspace-add-files-update-mode",
                    (
                        ("Cumulative (recommended)", "cumulative"),
                        ("Incremental (smaller updates)", "incremental"),
                    ),
                    row_id="add-files-update-mode-choice",
                    tooltip=(
                        "Cumulative needs the original and latest update. Incremental can print "
                        "less but needs every update. Fixed after the first update; "
                        "use Rebuild to change."
                    ),
                )
                yield FormRow(
                    "Mode",
                    Static(
                        "",
                        id="add-files-update-mode-value",
                        classes="field-text form-value",
                        markup=False,
                    ),
                    id="add-files-update-mode-summary",
                )
        elif key == "output":
            with FormSection("Recovery sheets", id="add-files-recovery-section"):
                yield field_row(
                    "New sheets",
                    "add-files-recovery-sheets-value",
                    WorkspaceAction(
                        "workspace-add-files-recovery-sheets", "Configure recovery sheets..."
                    ),
                )

    def watch_advanced(self, advanced: WorkspaceGroup) -> None:
        super().watch_advanced(advanced)
        self.query_one("#add-files-paths-options", AppCollapsible).set_heading(
            "File paths", value(advanced, "base-dir")
        )
        locked = control_value(advanced, "update-mode-locked") == "locked"
        self.query_one("#add-files-update-mode-choice").display = not locked
        mode_label = self.query_one("#add-files-update-mode-value", Static)
        self.query_one("#add-files-update-mode-summary").display = locked
        update_static_text(mode_label, value(advanced, "update-mode"))
        self.sync_selects(
            advanced,
            {
                "update-mode": "#workspace-add-files-update-mode",
            },
        )
        self.sync_values(
            advanced,
            {
                "base-dir": "#add-files-base-dir-value",
                "recovery-sheets": "#add-files-recovery-sheets-value",
            },
        )
