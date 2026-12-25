from __future__ import annotations

from textual.app import ComposeResult
from textual.reactive import var
from textual.widgets import Select, Static

from ethernity.app.widgets.form import FormSection
from ethernity.app.widgets.static_text import update_static_text
from ethernity.app.widgets.workflow.controls import InlineNotice
from ethernity.app.workspaces.document import DocumentWorkspace
from ethernity.app.workspaces.workspace_controls import (
    SIGNING_KEY_RECOVERY_OPTIONS,
    field_row,
    group,
    labeled_select_row,
    selected_choice,
    set_select,
    update_buttons,
    update_issue_note,
    value,
)
from ethernity.tasks.presentation.models import (
    TaskPresentation,
    WorkspaceAction,
    WorkspaceGroup,
)


class ReplaceRecoveryWorkspace(DocumentWorkspace):
    signing_key: var[WorkspaceGroup | None] = var(None, init=False)
    task_key = "replace_recovery_docs"

    def section_options(self, key: str) -> ComposeResult:
        if key == "recovery":
            with FormSection("Signing-key recovery", id="replace-signing-section"):
                yield labeled_select_row(
                    "Key sheets",
                    "workspace-replace-signing-key-select",
                    SIGNING_KEY_RECOVERY_OPTIONS,
                )
                yield field_row(
                    "Sheets",
                    "replace-signing-key-quorum-value",
                    WorkspaceAction("workspace-replace-signing-key-quorum", "Change..."),
                    row_id="replace-signing-key-quorum-row",
                )
                yield field_row(
                    "Replace",
                    "replace-signing-key-count-value",
                    WorkspaceAction("workspace-replace-signing-key-count", "Set sheets..."),
                    row_id="replace-signing-key-count-row",
                )
                yield field_row(
                    "Exported key",
                    "replace-signing-key-payloads-value",
                    WorkspaceAction("workspace-replace-signing-key-payloads", "Choose files..."),
                    row_id="replace-signing-key-payloads-row",
                )
                yield InlineNotice(id="replace-signing-notice")

    def update_presentation(self, presentation: TaskPresentation) -> None:
        super().update_presentation(presentation)
        self.signing_key = group(presentation, "signing-key-recovery")
        update_issue_note(
            self,
            "replace-signing-notice",
            presentation,
            "REPLACE_RECOVERY_SIGNING_KEY_QUORUM_REQUIRED",
            "REPLACE_RECOVERY_SIGNING_KEY_REPLACEMENT_INPUT_REQUIRED",
            "REPLACE_RECOVERY_SIGNING_KEY_RECOVERY_OFF",
        )

    def watch_signing_key(self, signing_key: WorkspaceGroup) -> None:
        mode = selected_choice(signing_key.choices)
        set_select(
            self.query_one("#workspace-replace-signing-key-select", Select),
            mode,
        )
        update_static_text(
            self.query_one("#replace-signing-key-quorum-value", Static),
            value(signing_key, "signing-key"),
        )
        update_static_text(
            self.query_one("#replace-signing-key-count-value", Static),
            value(signing_key, "signing-key"),
        )
        update_static_text(
            self.query_one("#replace-signing-key-payloads-value", Static),
            value(signing_key, "signing-key-payloads"),
        )
        update_buttons(self, signing_key.actions)
        self.query_one("#replace-signing-key-quorum-row").display = mode == "custom"
        self.query_one("#replace-signing-key-count-row").display = mode == "replace"
        self.query_one("#replace-signing-key-payloads-row").display = mode == "replace"
