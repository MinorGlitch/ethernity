from __future__ import annotations

from textual.app import ComposeResult
from textual.reactive import var
from textual.widgets import Button, Select, Static

from ethernity.app.widgets.form import FormRow, FormScroll, FormSection
from ethernity.app.widgets.static_text import PathLabel, update_static_text
from ethernity.app.widgets.workflow.controls import InlineNotice
from ethernity.app.workflow_presenter import DESIGN_OPTIONS
from ethernity.app.workspaces.workspace_controls import (
    PAPER_OPTIONS,
    BaseWorkspace,
    control_value,
    field_row,
    first_value,
    group,
    labeled_select_row,
    select_row,
    set_select,
    value,
)
from ethernity.tasks.kit import KIT_VARIANT_LABELS
from ethernity.tasks.page_layout import KIT_RENDER_DOC_TYPES
from ethernity.tasks.presentation.models import (
    InlineNoticePresentation,
    TaskPresentation,
    WorkspaceAction,
    WorkspaceGroup,
)


class KitWorkspace(BaseWorkspace):
    task_key = "kit"
    print_setup: var[WorkspaceGroup | None] = var(None, init=False)
    variant: var[WorkspaceGroup | None] = var(None, init=False)
    output: var[WorkspaceGroup | None] = var(None, init=False)
    qr: var[WorkspaceGroup | None] = var(None, init=False)

    step_sections = {
        "kit": ("kit-output-section",),
        "layout": ("kit-layout-section",),
        "qr": ("kit-qr-section",),
    }

    def compose(self) -> ComposeResult:
        with FormScroll(classes="task-workspace"):
            with FormSection("PDF file", id="kit-output-section", first=True):
                yield FormRow(
                    "Save as",
                    PathLabel("", id="kit-output-value", classes="field-text form-path-value"),
                    Button("Change...", id="workspace-kit-output", tooltip="Choose PDF..."),
                )
                yield InlineNotice(id="kit-output-notice")
            with FormSection("Print setup", id="kit-layout-section"):
                yield labeled_select_row(
                    "Kit type",
                    "workspace-kit-variant-select",
                    [(label, key) for key, label in KIT_VARIANT_LABELS.items()],
                )
                yield select_row("Paper size", "workspace-kit-paper", PAPER_OPTIONS)
                yield select_row("Print design", "workspace-kit-design", DESIGN_OPTIONS)
            with FormSection("QR codes", id="kit-qr-section"):
                yield field_row(
                    "Bytes per code",
                    "kit-chunk-size-value",
                    WorkspaceAction("workspace-kit-chunk-size", "Set QR sizing..."),
                )
                yield InlineNotice(id="kit-qr-warning")

    def update_presentation(self, presentation: TaskPresentation) -> None:
        self.variant = group(presentation, "variant")
        self.print_setup = group(presentation, "layout")
        self.output = group(presentation, "output")
        self.qr = group(presentation, "qr")

    def watch_variant(self, variant: WorkspaceGroup) -> None:
        set_select(
            self.query_one("#workspace-kit-variant-select", Select),
            control_value(variant, "variant"),
        )

    def watch_print_setup(self, layout: WorkspaceGroup) -> None:
        self.sync_page_layout(
            layout,
            "#workspace-kit-paper",
            "#workspace-kit-design",
            KIT_RENDER_DOC_TYPES,
        )

    def watch_output(self, output: WorkspaceGroup) -> None:
        self.query_one("#kit-output-value", PathLabel).set_path(
            control_value(output, "output"), first_value(output)
        )
        notice = None
        if output.status == "warning":
            notice = InlineNoticePresentation(
                "This PDF exists. Creating the kit will replace it.",
                tone="warning",
            )
        elif output.status == "blocked":
            notice = InlineNoticePresentation(
                "Choose a valid PDF output path.",
                tone="error",
            )
        self.query_one("#kit-output-notice", InlineNotice).sync_presentation(notice)

    def watch_qr(self, qr: WorkspaceGroup) -> None:
        qr_summary = value(qr, "chunk-size")
        qr_warning = None
        if qr.status == "warning":
            qr_warning = InlineNoticePresentation(
                "Custom QR sizing may make codes harder to scan.",
                tone="warning",
            )
        self.query_one("#kit-qr-warning", InlineNotice).sync_presentation(qr_warning)
        update_static_text(
            self.query_one("#kit-chunk-size-value", Static),
            qr_summary,
        )
