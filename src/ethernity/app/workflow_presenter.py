from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

from ethernity.app.app_types import UnlockTaskState
from ethernity.app.workflow_state import WorkflowUiState
from ethernity.page_sizes import paper_size_display_name
from ethernity.render.designs import supported_paper_size_names
from ethernity.tasks.add_files import AddFilesTaskState
from ethernity.tasks.file_summary import display_path, format_count, selected_items_summary
from ethernity.tasks.models import TaskSection, TaskValidation
from ethernity.tasks.page_layout import BACKUP_RENDER_DOC_TYPES
from ethernity.tasks.presentation.models import (
    ChoicePresentation,
    CompositeBodyPartPresentation,
    CompositeBodyPresentation,
    DestinationBodyPresentation,
    InlineNoticePresentation,
    OptionsBodyPresentation,
    PathItemPresentation,
    PathSelectionBodyPresentation,
    QuorumBodyPresentation,
    SelectFieldPresentation,
    SelectOptionPresentation,
    SourceAssessmentPresentation,
    SourceBodyPresentation,
    StepBodyPresentation,
    StepPresentation,
    StepSeverity,
    SummaryPresentation,
    UnlockBodyPresentation,
    WorkflowPresentation,
    WorkspaceAction,
    WorkspaceValue,
)
from ethernity.tasks.rebuild import RebuildTaskState
from ethernity.tasks.recovery_inputs import RecoverySourceInputs, detected_unlock_summary
from ethernity.tasks.replace_recovery_docs import ReplaceRecoveryDocsTaskState
from ethernity.tasks.restore import RestoreTaskState
from ethernity.tasks.source_assessment import SourceAssessableTaskState
from ethernity.tasks.task_types import TaskKey

DESIGN_OPTIONS = ("archive", "forge", "ledger", "maritime", "sentinel")
# These warnings repeat a value shown on the same form. Review and command output keep them.
_RESTATED_WARNINGS = frozenset({"REPLACE_RECOVERY_CUSTOM_QUORUM"})

DOCUMENT_SECTIONS: dict[TaskKey, tuple[tuple[str, tuple[str, ...]], ...]] = {
    "restore": (
        ("source", ("source",)),
        ("unlock", ("unlock",)),
        ("target", ("target",)),
        ("destination", ("output",)),
    ),
    "add_files": (
        ("source", ("source",)),
        ("files", ("files",)),
        ("unlock", ("unlock", "freshness")),
        ("output", ("output",)),
    ),
    "rebuild": (
        ("source", ("source",)),
        ("unlock", ("unlock", "freshness")),
        ("output", ("output",)),
    ),
    "replace_recovery_docs": (
        ("source", ("source", "freshness")),
        ("unlock", ("unlock",)),
        ("recovery", ("recovery",)),
        ("output", ("output",)),
    ),
}


def initial_workflow_ui_states() -> dict[TaskKey, WorkflowUiState]:
    return {
        task: WorkflowUiState.start(*(step for step, _sections in steps))
        for task, steps in DOCUMENT_SECTIONS.items()
    }


def is_document_task(task: TaskKey) -> bool:
    return task in DOCUMENT_SECTIONS


def step_for_section(task: TaskKey, section: str | None) -> str | None:
    if section is None:
        return None
    return next(
        (
            step_key
            for step_key, section_keys in DOCUMENT_SECTIONS.get(task, ())
            if section in section_keys
        ),
        None,
    )


def restore_workflow(
    state: RestoreTaskState,
    validation: TaskValidation,
    ui_state: WorkflowUiState,
    review_summary: SummaryPresentation,
    review_label: str,
) -> WorkflowPresentation:
    sections = {section.key: section for section in validation.sections}
    step_specs = (
        (
            "source",
            "Backup source",
            _source_summary(state, sections["source"]),
            _document_source_body(state, ui_state, "restore"),
        ),
        (
            "unlock",
            "Unlock",
            _unlock_summary(state, sections["unlock"]),
            _unlock_body(state, action_key="workspace-restore-unlock", ui_state=ui_state),
        ),
        (
            "target",
            "Version",
            sections["target"].summary,
            _restore_target_body(state),
        ),
        (
            "destination",
            "Destination",
            _destination_summary(state),
            _restore_destination_body(state),
        ),
    )
    return _workflow_presentation(
        task_key="restore",
        title="Restore files",
        validation=validation,
        ui_state=ui_state,
        step_specs=step_specs,
        review_summary=review_summary,
        review_label=review_label,
    )


def add_files_workflow(
    state: AddFilesTaskState,
    validation: TaskValidation,
    ui_state: WorkflowUiState,
    review_summary: SummaryPresentation,
    review_label: str,
) -> WorkflowPresentation:
    sections = {section.key: section for section in validation.sections}
    step_specs = (
        (
            "source",
            "Backup source",
            _add_files_source_summary(state),
            _document_source_body(state, ui_state, "add-files"),
        ),
        (
            "files",
            "Files",
            sections["files"].summary,
            _add_files_paths_body(state),
        ),
        (
            "unlock",
            "Unlock and verify",
            f"{_unlock_summary(state, sections['unlock'])}; {sections['freshness'].summary}",
            _maintenance_unlock_body(state, sections, ui_state, "add-files", show_version=True),
        ),
        (
            "output",
            "Save update",
            sections["output"].summary,
            DestinationBodyPresentation(
                label="Save to",
                display_path=str(state.output_dir) if state.output_dir is not None else "",
                empty_label="No output folder selected",
                action=WorkspaceAction("workspace-add-files-output", "Choose output folder..."),
            ),
        ),
    )
    return _workflow_presentation(
        task_key="add_files",
        title="Add files to backup",
        validation=validation,
        ui_state=ui_state,
        step_specs=step_specs,
        review_summary=review_summary,
        review_label=review_label,
    )


def rebuild_workflow(
    state: RebuildTaskState,
    validation: TaskValidation,
    ui_state: WorkflowUiState,
    review_summary: SummaryPresentation,
    review_label: str,
) -> WorkflowPresentation:
    sections = {section.key: section for section in validation.sections}
    step_specs = (
        (
            "source",
            "Backup source",
            sections["source"].summary,
            _rebuild_source_body(state, ui_state),
        ),
        (
            "unlock",
            "Unlock and verify",
            _rebuild_unlock_summary(state, sections),
            _maintenance_unlock_body(
                state,
                sections,
                ui_state,
                "rebuild",
                show_version=state.backup_folder is not None or bool(state.source_paths),
            ),
        ),
        (
            "output",
            "Rebuilt backup",
            sections["output"].summary,
            _print_output_body(state, "rebuild", "Choose output folder..."),
        ),
    )
    return _workflow_presentation(
        task_key="rebuild",
        title="Rebuild backup",
        validation=validation,
        ui_state=ui_state,
        step_specs=step_specs,
        review_summary=review_summary,
        review_label=review_label,
    )


def replace_recovery_workflow(
    state: ReplaceRecoveryDocsTaskState,
    validation: TaskValidation,
    ui_state: WorkflowUiState,
    review_summary: SummaryPresentation,
    review_label: str,
) -> WorkflowPresentation:
    sections = {section.key: section for section in validation.sections}
    step_specs = (
        (
            "source",
            "Backup source",
            _replace_source_summary(state, sections),
            _replace_source_body(state, sections, ui_state),
        ),
        (
            "unlock",
            "Unlock",
            _unlock_summary(state, sections["unlock"]),
            _unlock_body(state, action_key="workspace-replace-unlock", ui_state=ui_state),
        ),
        (
            "recovery",
            "Recovery sheets",
            sections["recovery"].summary,
            _replacement_recovery_body(state, ui_state),
        ),
        (
            "output",
            "Save sheets",
            sections["output"].summary,
            _print_output_body(state, "replace", "Choose folder..."),
        ),
    )
    return _workflow_presentation(
        task_key="replace_recovery_docs",
        title="Create replacement recovery sheets",
        validation=validation,
        ui_state=ui_state,
        step_specs=step_specs,
        review_summary=review_summary,
        review_label=review_label,
    )


def _workflow_presentation(
    *,
    task_key: TaskKey,
    title: str,
    validation: TaskValidation,
    ui_state: WorkflowUiState,
    step_specs: tuple[tuple[str, str, str, StepBodyPresentation], ...],
    review_summary: SummaryPresentation,
    review_label: str,
) -> WorkflowPresentation:
    visible_steps = _visible_steps(task_key, step_specs)
    if ui_state.active_step not in visible_steps:
        ui_state.activate("source")
    sections = {section.key: section for section in validation.sections}
    steps: list[StepPresentation] = []
    for step_key, step_title, summary, body in step_specs:
        section_keys = _sections_for_step(task_key, step_key)
        if not section_keys:
            raise ValueError(f"no validation sections registered for {task_key}.{step_key}")
        show_issue = ui_state.attempted_review or ui_state.is_touched(step_key)
        issue = _step_issue(
            validation=validation,
            review_summary=review_summary,
            section_keys=section_keys,
            show_error=show_issue,
        )
        draft_error = ui_state.draft_error(step_key)
        state_issue = (
            InlineNoticePresentation(draft_error, tone="error")
            if draft_error is not None
            else issue
        )
        visible_issue = None if _body_owns_notice(body, issue) else issue
        steps.append(
            StepPresentation(
                key=step_key,
                title=step_title,
                summary=summary,
                body=body,
                issue=visible_issue,
                severity=_step_severity(
                    warning=any(sections[key].status == "warning" for key in section_keys)
                    and not _only_restates_form(review_summary, section_keys),
                    issue=state_issue,
                ),
                visible=step_key in visible_steps,
            )
        )

    return WorkflowPresentation(
        task_key=task_key,
        title=title,
        active_step=ui_state.active_step,
        steps=tuple(steps),
        primary_action=WorkspaceAction(
            "primary",
            review_label,
            enabled=not ui_state.has_invalid_draft(),
        ),
    )


def _visible_steps(
    task: TaskKey,
    step_specs: tuple[tuple[str, str, str, StepBodyPresentation], ...],
) -> set[str]:
    """Disclose backup-dependent controls once documents have been selected."""

    source_body = next(body for key, _title, _summary, body in step_specs if key == "source")
    if isinstance(source_body, CompositeBodyPresentation):
        source = next(
            part.body for part in source_body.parts if isinstance(part.body, SourceBodyPresentation)
        )
    elif isinstance(source_body, SourceBodyPresentation):
        source = source_body
    else:
        raise ValueError("a document workflow requires a source body")
    visible = {"source", "destination", "output", "files"}
    if source.assessment is not None:
        visible.update(key for key, _title, _summary, _body in step_specs)
    if task == "restore":
        target = next(body for key, _title, _summary, body in step_specs if key == "target")
        explicit_target = isinstance(target, OptionsBodyPresentation) and any(
            choice.selected and choice.key != "latest" for choice in target.choices
        )
        if source.assessment is None or not (source.assessment.has_updates or explicit_target):
            visible.discard("target")
    return visible


def _document_source_body(
    state: RestoreTaskState | AddFilesTaskState | ReplaceRecoveryDocsTaskState,
    ui_state: WorkflowUiState,
    prefix: str,
) -> SourceBodyPresentation:
    assessment = _resolved_source_assessment(state, _recovery_source_assessment(state))
    return SourceBodyPresentation(
        primary_action=WorkspaceAction(
            f"workspace-{prefix}-source",
            "Change documents..." if assessment is not None else "Load backup documents...",
        ),
        secondary_actions=(
            WorkspaceAction(f"workspace-{prefix}-recovery-text", "Paste printed text..."),
            WorkspaceAction(f"workspace-{prefix}-payloads", "Load exported data..."),
        ),
        assessment=assessment,
        loading=ui_state.source_assessment_loading,
        notice=_source_assessment_notice(state),
    )


def _recovery_source_method(state: RecoverySourceInputs) -> str | None:
    if state.source_paths:
        return "scanned_pages"
    if state.recovery_text or state.recovery_text_file is not None:
        return "recovery_text"
    if state.payloads_file is not None:
        return "payload_files"
    return None


def _recovery_source_assessment(
    state: UnlockTaskState,
) -> SourceAssessmentPresentation | None:
    request = state.source_assessment_request()
    if request is None:
        return None
    return SourceAssessmentPresentation(
        source_kind=request.source_kind,
        source_label=request.source_label,
        source_summary=request.source_summary,
    )


def _unlock_body(
    state: UnlockTaskState,
    *,
    action_key: str,
    ui_state: WorkflowUiState,
) -> UnlockBodyPresentation:
    selected = _unlock_method(state)
    if selected is None and ui_state.is_touched("unlock.passphrase"):
        selected = "passphrase"
    action_by_method = {
        "passphrase": WorkspaceAction(action_key, "Change passphrase..."),
        "recovery_documents": WorkspaceAction(
            action_key,
            "Change recovery sheets...",
        ),
        "recovery_payloads": WorkspaceAction(
            action_key,
            "Change exported data...",
        ),
    }
    return UnlockBodyPresentation(
        methods=(
            ChoicePresentation("passphrase", "Passphrase", selected=selected == "passphrase"),
            ChoicePresentation(
                "recovery_documents",
                "Recovery sheets",
                selected=selected == "recovery_documents",
            ),
            ChoicePresentation(
                "recovery_payloads",
                "Exported recovery data",
                selected=selected == "recovery_payloads",
            ),
        ),
        method_action=(
            action_by_method[selected] if selected not in {None, "passphrase"} else None
        ),
        input_summary=_unlock_input_summary(state),
        passphrase_set=bool(state.passphrase),
    )


def _unlock_method(state: UnlockTaskState) -> str | None:
    if state.passphrase:
        return "passphrase"
    if state.recovery_documents:
        return "recovery_documents"
    if state.recovery_payload_files:
        return "recovery_payloads"
    return None


def _unlock_input_summary(state: UnlockTaskState) -> str:
    method = _unlock_method(state)
    if method == "passphrase":
        return "Passphrase set"
    if method == "recovery_documents":
        count = len(state.recovery_documents)
        first_path = display_path(state.recovery_documents[0])
        return (
            first_path
            if count == 1
            else f"{format_count(count, 'recovery sheet')}; first: {first_path}"
        )
    if method == "recovery_payloads":
        count = len(state.recovery_payload_files)
        first_path = display_path(state.recovery_payload_files[0])
        return (
            first_path
            if count == 1
            else f"{format_count(count, 'recovery data file')}; first: {first_path}"
        )
    return detected_unlock_summary(state) or ""


def _restore_target_body(
    state: RestoreTaskState,
) -> OptionsBodyPresentation:
    specific = state.target == "specific_update"
    return OptionsBodyPresentation(
        choices=(
            ChoicePresentation(
                "latest", "Newest loaded version", selected=state.target == "latest"
            ),
            ChoicePresentation(
                "original", "Initial backup only", selected=state.target == "original"
            ),
            ChoicePresentation(
                "specific_update",
                "Specific version or update",
                selected=specific,
            ),
        ),
        actions=(
            WorkspaceAction(
                "workspace-restore-target",
                "Set update number...",
                visible=specific,
            ),
            WorkspaceAction(
                "workspace-restore-target-fingerprint",
                "Set fingerprint...",
                visible=specific,
            ),
        ),
    )


def _restore_destination_body(state: RestoreTaskState) -> DestinationBodyPresentation:
    return DestinationBodyPresentation(
        label="Restore to",
        display_path=str(state.output_path) if state.output_path is not None else "",
        empty_label="No restore folder selected",
        action=WorkspaceAction("workspace-restore-output", "Choose restore folder..."),
    )


def _source_summary(state: RestoreTaskState, section: TaskSection) -> str:
    return (
        section.summary if _recovery_source_method(state) is not None else "Choose backup documents"
    )


def _unlock_summary(state: UnlockTaskState, section: TaskSection) -> str:
    if _unlock_method(state) is not None or detected_unlock_summary(state) is not None:
        return section.summary
    return "Choose an unlock method"


def _destination_summary(state: RestoreTaskState) -> str:
    if state.output_path is None:
        return "Choose a restore folder"
    return display_path(state.output_path)


def _add_files_source_summary(
    state: AddFilesTaskState,
) -> str:
    request = state.source_assessment_request()
    return request.source_summary if request is not None else "Choose backup documents"


def _version_controls(
    prefix: str, section: TaskSection, *, visible: bool, label: str = "Backup version"
) -> CompositeBodyPartPresentation:
    return CompositeBodyPartPresentation(
        "trust",
        OptionsBodyPresentation(
            values=(WorkspaceValue("freshness", label, section.summary if visible else ""),),
            actions=(
                WorkspaceAction(
                    f"workspace-{prefix}-freshness", "Use newest loaded version", visible=visible
                ),
                WorkspaceAction(
                    f"workspace-{prefix}-fingerprint",
                    "Enter expected fingerprint...",
                    visible=visible,
                ),
            ),
        ),
        title="Backup version",
    )


def _maintenance_unlock_body(
    state: AddFilesTaskState | RebuildTaskState,
    sections: Mapping[str, TaskSection],
    ui_state: WorkflowUiState,
    prefix: str,
    *,
    show_version: bool,
) -> CompositeBodyPresentation:
    return CompositeBodyPresentation(
        parts=(
            CompositeBodyPartPresentation(
                "unlock",
                _unlock_body(state, action_key=f"workspace-{prefix}-unlock", ui_state=ui_state),
                title="Unlock backup",
            ),
            _version_controls(prefix, sections["freshness"], visible=show_version),
        )
    )


def _add_files_paths_body(state: AddFilesTaskState) -> PathSelectionBodyPresentation:
    items = (
        *(
            PathItemPresentation(
                key=f"file-{index}",
                label="File",
                display_path=display_path(path),
            )
            for index, path in enumerate(state.input_paths)
        ),
        *(
            PathItemPresentation(
                key=f"folder-{index}",
                label="Folder",
                display_path=display_path(path),
            )
            for index, path in enumerate(state.input_dirs)
        ),
    )
    return PathSelectionBodyPresentation(
        items=items,
        empty_label="No files or folders selected",
        count_summary=selected_items_summary(
            len(state.input_paths), len(state.input_dirs), separator=", "
        ),
        actions=(
            WorkspaceAction("workspace-add-files-add-files", "Add files..."),
            WorkspaceAction("workspace-add-files-add-folder", "Add folder..."),
            WorkspaceAction(
                "workspace-add-files-remove-selected",
                "Remove selected",
                visible=bool(items),
                requires_selection=True,
            ),
            WorkspaceAction(
                "workspace-add-files-clear-files",
                "Clear all",
                visible=bool(items),
                enabled=bool(items),
            ),
        ),
    )


def _rebuild_source_body(
    state: RebuildTaskState,
    ui_state: WorkflowUiState,
) -> SourceBodyPresentation:
    assessment = _resolved_source_assessment(
        state,
        _folder_or_scans_assessment(
            backup_folder=state.backup_folder,
            source_paths=state.source_paths,
        ),
    )
    return SourceBodyPresentation(
        primary_action=WorkspaceAction(
            "workspace-rebuild-scans",
            "Change documents..." if assessment is not None else "Load backup documents...",
        ),
        secondary_actions=(WorkspaceAction("workspace-rebuild-backup", "Load backup folder..."),),
        assessment=assessment,
        loading=ui_state.source_assessment_loading,
        notice=_source_assessment_notice(state),
    )


def _rebuild_unlock_summary(
    state: RebuildTaskState,
    sections: Mapping[str, TaskSection],
) -> str:
    unlock = _unlock_summary(state, sections["unlock"])
    if state.backup_folder is None and not state.source_paths:
        return unlock
    return f"{unlock}; {sections['freshness'].summary}"


def _print_output_body(
    state: RebuildTaskState | ReplaceRecoveryDocsTaskState, prefix: str, action_label: str
) -> CompositeBodyPresentation:
    return CompositeBodyPresentation(
        parts=(
            CompositeBodyPartPresentation(
                "destination",
                DestinationBodyPresentation(
                    label="Save to",
                    display_path=(str(state.output_dir) if state.output_dir is not None else ""),
                    empty_label="No output folder selected",
                    action=WorkspaceAction(
                        f"workspace-{prefix}-output",
                        action_label,
                    ),
                ),
                title="Destination",
            ),
            CompositeBodyPartPresentation(
                "layout",
                OptionsBodyPresentation(
                    selects=(
                        SelectFieldPresentation(
                            key=f"workspace-{prefix}-paper",
                            label="Paper size",
                            options=_paper_size_options(state.design),
                            value=state.paper_size,
                            allow_blank=False,
                        ),
                        SelectFieldPresentation(
                            key=f"workspace-{prefix}-design",
                            label="Print design",
                            options=tuple(
                                SelectOptionPresentation(key, key.title()) for key in DESIGN_OPTIONS
                            ),
                            value=state.design,
                            allow_blank=False,
                        ),
                    ),
                ),
                title="Page layout",
            ),
        )
    )


def _replace_source_body(
    state: ReplaceRecoveryDocsTaskState,
    sections: Mapping[str, TaskSection],
    ui_state: WorkflowUiState,
) -> CompositeBodyPresentation:
    return CompositeBodyPresentation(
        parts=(
            CompositeBodyPartPresentation(
                "source",
                _document_source_body(state, ui_state, "replace"),
                title="Backup documents",
            ),
            _version_controls(
                "replace",
                sections["freshness"],
                visible=_recovery_source_method(state) == "scanned_pages",
                label="Scan version",
            ),
        )
    )


def _replace_source_summary(
    state: ReplaceRecoveryDocsTaskState,
    sections: Mapping[str, TaskSection],
) -> str:
    method = _recovery_source_method(state)
    if method is None:
        return "Choose existing backup documents"
    if method == "scanned_pages":
        return f"{sections['source'].summary}; {sections['freshness'].summary}"
    return sections["source"].summary


def _replacement_recovery_body(
    state: ReplaceRecoveryDocsTaskState,
    ui_state: WorkflowUiState,
) -> CompositeBodyPresentation:
    custom = (
        state.recovery_threshold != 2
        or state.recovery_document_count != 3
        or ui_state.is_touched("recovery.custom")
    )
    replacement_summary = (
        format_count(state.passphrase_replacement_count, "sheet")
        if state.passphrase_replacement_count is not None
        else ""
    )
    return CompositeBodyPresentation(
        parts=(
            CompositeBodyPartPresentation(
                "mode",
                OptionsBodyPresentation(
                    choices=(
                        ChoicePresentation(
                            "recommended",
                            "3 sheets; any 2 can restore (recommended)",
                            selected=not custom,
                        ),
                        ChoicePresentation(
                            "custom",
                            "Custom sheet counts",
                            selected=custom,
                        ),
                    ),
                ),
                title="Recovery method",
            ),
            CompositeBodyPartPresentation(
                "quorum",
                QuorumBodyPresentation(
                    threshold=state.recovery_threshold,
                    count=state.recovery_document_count,
                    visible=custom,
                ),
                title="Sheet counts",
            ),
            CompositeBodyPartPresentation(
                "passphrase",
                OptionsBodyPresentation(
                    values=(
                        WorkspaceValue(
                            "replacement-count",
                            "Sheets to replace",
                            replacement_summary,
                        ),
                    ),
                    selects=(
                        SelectFieldPresentation(
                            key="workspace-replace-passphrase-select",
                            label="Action",
                            options=(
                                SelectOptionPresentation("create", "Create new"),
                                SelectOptionPresentation("replace", "Replace existing"),
                                SelectOptionPresentation("off", "Do not create"),
                            ),
                            value=_passphrase_recovery_policy(state),
                            allow_blank=False,
                        ),
                    ),
                ),
                title="Passphrase sheets",
            ),
        )
    )


def _passphrase_recovery_policy(state: ReplaceRecoveryDocsTaskState) -> str:
    if not state.create_passphrase_recovery:
        return "off"
    if state.passphrase_replacement_count is not None:
        return "replace"
    return "create"


def _paper_size_options(design_name: str = "sentinel") -> tuple[SelectOptionPresentation, ...]:
    return tuple(
        SelectOptionPresentation(paper_size, paper_size_display_name(paper_size))
        for paper_size in supported_paper_size_names(
            design_name,
            doc_types=BACKUP_RENDER_DOC_TYPES,
        )
    )


def _resolved_source_assessment(
    state: SourceAssessableTaskState,
    fallback: SourceAssessmentPresentation | None,
) -> SourceAssessmentPresentation | None:
    assessment = state.current_source_assessment()
    if assessment is None:
        return fallback
    explicit_unlock = (
        isinstance(
            state,
            (RestoreTaskState, AddFilesTaskState, RebuildTaskState, ReplaceRecoveryDocsTaskState),
        )
        and _unlock_method(state) is not None
    )
    return SourceAssessmentPresentation(
        source_kind=assessment.source_kind,
        source_label=assessment.source_label,
        source_summary=assessment.source_summary,
        backup_identity=assessment.backup_identity,
        version_summary=assessment.version_summary,
        document_summary=assessment.document_summary,
        unlock_summary="" if explicit_unlock else assessment.unlock_summary,
        has_updates=assessment.has_updates,
    )


def _source_assessment_notice(
    state: SourceAssessableTaskState,
) -> InlineNoticePresentation | None:
    assessment = state.current_source_assessment()
    if assessment is None or assessment.issue is None:
        return None
    return InlineNoticePresentation(
        assessment.issue.message,
        tone="warning" if assessment.issue.severity == "warning" else "error",
    )


def _body_owns_notice(
    body: StepBodyPresentation,
    issue: InlineNoticePresentation | None,
) -> bool:
    if issue is None:
        return False
    if isinstance(body, SourceBodyPresentation):
        source_bodies = (body,)
    elif isinstance(body, CompositeBodyPresentation):
        source_bodies = tuple(
            part.body for part in body.parts if isinstance(part.body, SourceBodyPresentation)
        )
    else:
        source_bodies = ()
    return any(source.notice == issue for source in source_bodies)


def _folder_or_scans_method(
    backup_folder: Path | None,
    source_paths: list[Path],
) -> str | None:
    if backup_folder is not None and not source_paths:
        return "backup_folder"
    if source_paths and backup_folder is None:
        return "scanned_pages"
    return None


def _folder_or_scans_assessment(
    *,
    backup_folder: Path | None,
    source_paths: list[Path],
) -> SourceAssessmentPresentation | None:
    selected = _folder_or_scans_method(backup_folder, source_paths)
    if selected == "backup_folder":
        return SourceAssessmentPresentation(
            source_kind="backup_folder",
            source_label="Backup folder",
            source_summary=display_path(backup_folder or ""),
        )
    if selected == "scanned_pages":
        return SourceAssessmentPresentation(
            source_kind="scanned_pages",
            source_label="Scanned pages",
            source_summary=_paths_source_summary(source_paths),
        )
    return None


def _paths_source_summary(paths: Sequence[Path]) -> str:
    first_path = display_path(paths[0])
    if len(paths) == 1:
        return first_path
    return f"{format_count(len(paths), 'item')}: {first_path} and {len(paths) - 1} more"


def _step_severity(
    *,
    warning: bool,
    issue: InlineNoticePresentation | None,
) -> StepSeverity:
    if issue is not None and issue.tone == "error":
        return "error"
    if warning or (issue is not None and issue.tone == "warning"):
        return "warning"
    return "none"


def _step_issue(
    *,
    validation: TaskValidation,
    review_summary: SummaryPresentation,
    section_keys: tuple[str, ...],
    show_error: bool,
) -> InlineNoticePresentation | None:
    if show_error:
        error = next(
            (
                issue
                for issue in validation.issues
                if issue.severity == "error" and issue.section in section_keys
            ),
            None,
        )
        if error is not None:
            return InlineNoticePresentation(error.message, tone="error")
    warning = next(
        (
            issue
            for issue in review_summary.warnings
            if issue.section in section_keys and issue.code not in _RESTATED_WARNINGS
        ),
        None,
    )
    if warning is not None:
        return InlineNoticePresentation(warning.message, tone="warning")
    return None


def _only_restates_form(review_summary: SummaryPresentation, section_keys: tuple[str, ...]) -> bool:
    codes = {issue.code for issue in review_summary.warnings if issue.section in section_keys}
    return bool(codes) and codes <= _RESTATED_WARNINGS


def _sections_for_step(task: TaskKey, step_key: str) -> tuple[str, ...]:
    return dict(DOCUMENT_SECTIONS.get(task, ())).get(step_key, ())
