from __future__ import annotations

from textual.app import ComposeResult
from textual.containers import HorizontalGroup, VerticalGroup
from textual.reactive import var
from textual.widgets import Button, Collapsible, Static

from ethernity.app.widgets.collapsible import AppCollapsible, sync_collapsible_panel
from ethernity.app.widgets.form import FormRow, FormScroll, FormSection
from ethernity.app.widgets.passphrase_input import PassphraseInput
from ethernity.app.widgets.static_text import update_static_text
from ethernity.app.widgets.workflow.controls import InlineNotice, KeyedRadioSet
from ethernity.app.widgets.workflow.paths import DestinationEditor
from ethernity.app.workflow_presenter import DESIGN_OPTIONS
from ethernity.app.workspaces.workspace_controls import (
    BACKUP_PASSPHRASE_WORD_OPTIONS,
    BACKUP_SIGNING_KEY_OPTIONS,
    PAPER_OPTIONS,
    QR_DENSITY_HELP,
    BaseWorkspace,
    WorkspacePathList,
    choice_group,
    control_value,
    field_row,
    group,
    labeled_select_row,
    path_selection_list,
    select_row,
    selected_choice,
    status_note,
    update_buttons,
    update_issue_note,
    update_path_selection_list,
    update_status_note,
    value,
)
from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.page_layout import BACKUP_RENDER_DOC_TYPES
from ethernity.tasks.presentation.models import (
    DestinationBodyPresentation,
    TaskPresentation,
    WorkspaceAction,
    WorkspaceGroup,
)


class BackupWorkspace(BaseWorkspace):
    task_key = "backup"
    files: var[WorkspaceGroup | None] = var(None, init=False)
    recovery: var[WorkspaceGroup | None] = var(None, init=False)
    print_setup: var[WorkspaceGroup | None] = var(None, init=False)
    documents: var[WorkspaceGroup | None] = var(None, init=False)
    destination: var[WorkspaceGroup | None] = var(None, init=False)
    advanced: var[WorkspaceGroup | None] = var(None, init=False)
    _files_expanded = True
    step_sections = {
        "files": ("backup-files-section", "backup-paths-section"),
        "recovery": (
            "backup-recovery-section",
            "backup-passphrase-section",
            "backup-signing-section",
        ),
        "print": ("backup-print-section", "backup-qr-section", "backup-output-section"),
    }

    def compose(self) -> ComposeResult:
        with FormScroll(classes="task-workspace"):
            with FormSection("Source files", id="backup-files-section", first=True):
                with HorizontalGroup(classes="workspace-button-row"):
                    yield Button(
                        "Choose files...",
                        id="workspace-backup-files",
                        classes="workspace-control",
                    )
                    yield Static("", classes="action-gap")
                    yield Static(
                        "", id="backup-files-value", classes="field-text detail-label", markup=False
                    )
                    yield Button(
                        "Clear files",
                        id="workspace-backup-clear-files",
                        classes="workspace-control",
                    )
                with AppCollapsible(
                    id="backup-files-panel",
                    title="Selected files",
                    collapsed=False,
                ):
                    yield path_selection_list("backup-files-list")

            with VerticalGroup(id="backup-paths-section", classes="workspace-options"):
                with AppCollapsible(
                    title="File paths",
                    id="backup-paths-options",
                ):
                    yield field_row(
                        "Base folder",
                        "backup-base-dir-value",
                        WorkspaceAction("workspace-backup-base-dir", "Choose base folder..."),
                    )
            with FormSection("Recovery method", id="backup-recovery-section"):
                yield status_note("backup-recovery-status")
                yield choice_group(
                    "workspace-backup-recovery",
                    tuple(
                        (option.key, option.label)
                        for option in BackupTaskState().facts().recovery_options
                    ),
                )
                yield field_row(
                    "Sheets",
                    "backup-quorum-value",
                    WorkspaceAction("workspace-backup-recovery-quorum", "Change..."),
                    row_id="backup-custom-quorum-row",
                )
                yield InlineNotice(id="backup-recovery-notice")
            with VerticalGroup(id="backup-passphrase-section", classes="workspace-options"):
                with AppCollapsible(
                    title="Passphrase options",
                    id="backup-passphrase-options",
                ):
                    yield FormRow(
                        "Custom phrase",
                        PassphraseInput(id="backup-passphrase"),
                        Button("Use generated", id="workspace-backup-generate-passphrase"),
                    )
                    yield labeled_select_row(
                        "Phrase length",
                        "workspace-backup-passphrase-words",
                        BACKUP_PASSPHRASE_WORD_OPTIONS,
                        row_id="backup-words-row",
                    )
            with VerticalGroup(id="backup-signing-section", classes="workspace-options"):
                with AppCollapsible(
                    title="Signing-key recovery",
                    id="backup-signing-options",
                ):
                    yield labeled_select_row(
                        "Store key",
                        "workspace-backup-signing-key-mode",
                        BACKUP_SIGNING_KEY_OPTIONS,
                    )
                    yield field_row(
                        "Quorum",
                        "backup-signing-key-shards-value",
                        WorkspaceAction("workspace-backup-signing-key-shards", "Change..."),
                        row_id="backup-key-sheets-row",
                    )
                yield InlineNotice(id="backup-signing-notice")
            with FormSection("Print setup", id="backup-print-section"):
                yield select_row("Paper size", "workspace-backup-paper-size", PAPER_OPTIONS)
                yield select_row("Print design", "workspace-backup-design", DESIGN_OPTIONS)
            with VerticalGroup(id="backup-output-section"):
                yield DestinationEditor(
                    DestinationBodyPresentation(
                        label="Parent folder",
                        empty_label="Current folder",
                        action=WorkspaceAction("workspace-backup-output", "Browse..."),
                    ),
                    id="backup-destination",
                )
                yield FormRow(
                    "New folder",
                    Static("", id="backup-output-value", classes="field-text", markup=False),
                )
                yield status_note("backup-destination-status")
                yield Static(
                    "",
                    id="backup-output-summary",
                    classes="backup-output-summary workspace-field-note",
                    markup=False,
                )
            with VerticalGroup(id="backup-qr-section", classes="workspace-options"):
                with AppCollapsible(
                    title="QR density",
                    id="backup-qr-options",
                ):
                    yield field_row(
                        "Density",
                        "backup-qr-chunk-size-value",
                        WorkspaceAction("workspace-backup-qr-chunk-size", "Set QR density..."),
                        tooltip=QR_DENSITY_HELP,
                    )
                yield InlineNotice(id="backup-qr-notice")
                yield Static(
                    "",
                    id="backup-estimate-error",
                    classes="workspace-field-note workspace-status-warning",
                    markup=False,
                )

    def update_presentation(self, presentation: TaskPresentation) -> None:
        self.files = group(presentation, "files")
        self.recovery = group(presentation, "recovery")
        self.print_setup = group(presentation, "print")
        self.documents = group(presentation, "documents")
        self.destination = group(presentation, "destination")
        self.advanced = group(presentation, "advanced")
        update_issue_note(self, "backup-qr-notice", presentation, "BACKUP_CUSTOM_QR_DENSITY")
        update_issue_note(
            self, "backup-recovery-notice", presentation, "BACKUP_SINGLE_RECOVERY_PHRASE"
        )
        update_issue_note(
            self,
            "backup-signing-notice",
            presentation,
            "BACKUP_SIGNING_KEY_QUORUM_INCOMPLETE",
            "BACKUP_SIGNING_KEY_QUORUM_MODE_REQUIRED",
        )

    def watch_files(self, files: WorkspaceGroup) -> None:
        files_summary = self.query_one("#backup-files-value", Static)
        update_static_text(files_summary, files.status_summary if files.values else "")
        files_summary.display = bool(files.values)
        self.query_one("#backup-files-panel").display = bool(files.values)
        update_path_selection_list(
            self.query_one("#backup-files-list", WorkspacePathList),
            files,
        )
        update_buttons(self, files.actions)
        sync_collapsible_panel(
            self,
            "backup-files-panel",
            expanded=self._files_expanded,
            title="Selected files",
        )

    def watch_recovery(self, recovery: WorkspaceGroup) -> None:
        update_status_note(self, "backup-recovery-status", recovery)
        self.query_one("#backup-recovery-status").display = recovery.status == "blocked"
        self.query_one("#workspace-backup-recovery-method", KeyedRadioSet).sync_choices(
            recovery.choices
        )
        custom_quorum = selected_choice(recovery.choices) == "custom_shards"
        self.query_one("#backup-custom-quorum-row").display = custom_quorum
        update_static_text(self.query_one("#backup-quorum-value", Static), recovery.status_summary)
        update_buttons(self, recovery.actions)

    def watch_print_setup(self, print_setup: WorkspaceGroup) -> None:
        self.sync_page_layout(
            print_setup,
            "#workspace-backup-paper-size",
            "#workspace-backup-design",
            BACKUP_RENDER_DOC_TYPES,
        )

    def watch_documents(self, documents: WorkspaceGroup) -> None:
        update_static_text(
            self.query_one("#backup-output-summary", Static),
            f"Estimated print set: {value(documents, 'inventory')}",
        )
        error = value(documents, "estimate-error")
        estimate_note = self.query_one("#backup-estimate-error", Static)
        estimate_note.display = bool(error)
        update_static_text(estimate_note, f"Print estimate unavailable: {error}" if error else "")

    def watch_destination(self, destination: WorkspaceGroup) -> None:
        update_status_note(self, "backup-destination-status", destination)
        self.query_one("#backup-destination-status").display = destination.status in {
            "warning",
            "blocked",
        }
        self.query_one("#backup-destination", DestinationEditor).sync_presentation(
            DestinationBodyPresentation(
                label="Parent folder",
                display_path=control_value(destination, "output"),
                empty_label="Current folder",
                action=WorkspaceAction("workspace-backup-output", "Browse..."),
            )
        )
        update_static_text(
            self.query_one("#backup-output-value", Static), value(destination, "output")
        )

    def watch_advanced(self, advanced: WorkspaceGroup) -> None:
        self.query_one("#backup-paths-options", AppCollapsible).set_heading(
            "File paths", value(advanced, "base-dir")
        )
        self.query_one("#backup-passphrase-options", AppCollapsible).set_heading(
            "Passphrase options", value(advanced, "passphrase")
        )
        self.query_one("#backup-signing-options", AppCollapsible).set_heading(
            "Signing-key recovery", value(advanced, "signing-key")
        )
        self.query_one("#backup-qr-options", AppCollapsible).set_heading(
            "QR density", value(advanced, "qr-chunk-size")
        )

        self.sync_values(
            advanced,
            {
                "base-dir": "#backup-base-dir-value",
                "qr-chunk-size": "#backup-qr-chunk-size-value",
                "signing-key": "#backup-signing-key-shards-value",
            },
        )
        self.sync_selects(
            advanced,
            {
                "passphrase-words": "#workspace-backup-passphrase-words",
                "signing-key": "#workspace-backup-signing-key-mode",
            },
        )

        update_buttons(self, advanced.actions)
        custom_phrase = control_value(advanced, "passphrase") == "custom"
        self.query_one("#backup-passphrase", PassphraseInput).placeholder = (
            "Passphrase set. Type to replace it." if custom_phrase else "Enter to use your own"
        )
        self.query_one("#workspace-backup-generate-passphrase").display = custom_phrase
        self.query_one("#backup-words-row").display = (
            control_value(advanced, "passphrase") == "generated"
        )
        self.query_one("#backup-key-sheets-row").display = (
            control_value(advanced, "signing-key") == "sharded"
        )

    def on_collapsible_expanded(self, event: Collapsible.Expanded) -> None:
        if event.collapsible.id == "backup-files-panel":
            event.stop()
            self._files_expanded = True
            return

    def on_collapsible_collapsed(self, event: Collapsible.Collapsed) -> None:
        if event.collapsible.id == "backup-files-panel":
            event.stop()
            self._files_expanded = False
            return
