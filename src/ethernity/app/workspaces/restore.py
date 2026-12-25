from __future__ import annotations

from textual.app import ComposeResult
from textual.containers import VerticalGroup
from textual.reactive import var
from textual.widgets import Select

from ethernity.app.widgets.collapsible import AppCollapsible
from ethernity.app.widgets.workflow.controls import InlineNotice
from ethernity.app.workspaces.document import DocumentWorkspace
from ethernity.app.workspaces.workspace_controls import (
    RESTORE_AUTH_OPTIONS,
    SIGNATURE_SOURCE_OPTIONS,
    button_row,
    control_value,
    group,
    labeled_select_row,
    set_select,
    update_buttons,
)
from ethernity.tasks.presentation.models import (
    InlineNoticePresentation,
    TaskPresentation,
    WorkspaceAction,
    WorkspaceGroup,
)


class RestoreWorkspace(DocumentWorkspace):
    task_key = "restore"
    authentication: var[WorkspaceGroup | None] = var(None, init=False)

    def section_options(self, key: str) -> ComposeResult:
        if key == "source":
            yield self._verification_controls()

    @staticmethod
    def _verification_controls() -> VerticalGroup:
        options = AppCollapsible(
            labeled_select_row(
                "Signatures",
                "workspace-restore-auth-policy",
                RESTORE_AUTH_OPTIONS,
                tooltip="Allow unsigned backups only when the original has no signatures.",
            ),
            labeled_select_row(
                "Source", "workspace-restore-signature-source", SIGNATURE_SOURCE_OPTIONS
            ),
            button_row(
                WorkspaceAction("workspace-restore-expected-head", "Set latest fingerprint...")
            ),
            title="Verification",
            id="restore-verification-options",
        )
        return VerticalGroup(
            options,
            InlineNotice(id="restore-signature-notice"),
            id="restore-verification-section",
            classes="workspace-options",
        )

    def update_presentation(self, presentation: TaskPresentation) -> None:
        super().update_presentation(presentation)
        self.authentication = group(presentation, "authentication")

    def watch_authentication(self, auth: WorkspaceGroup) -> None:
        self.query_one("#restore-verification-options", AppCollapsible).set_heading(
            "Verification", auth.status_summary
        )
        set_select(
            self.query_one("#workspace-restore-auth-policy", Select),
            control_value(auth, "allow-unsigned"),
        )
        set_select(
            self.query_one("#workspace-restore-signature-source", Select),
            control_value(auth, "signature-source"),
        )
        update_buttons(self, auth.actions)
        self.query_one("#restore-signature-notice", InlineNotice).sync_presentation(
            InlineNoticePresentation("Unsigned backups will not be authenticated.", tone="warning")
            if control_value(auth, "allow-unsigned") == "allow-unsigned"
            else None
        )
