#!/usr/bin/env python3
# Copyright (C) 2026 Alex Stoyanov
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
# You should have received a copy of the GNU General Public License along with this program.
# If not, see <https://www.gnu.org/licenses/>.

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Literal

from textual.app import ComposeResult
from textual.containers import HorizontalGroup, Vertical, VerticalGroup, VerticalScroll
from textual.content import Content
from textual.message import Message
from textual.widget import Widget
from textual.widgets import Button, Label, OptionList, RichLog, Static
from textual.widgets.option_list import Option

from ethernity.app.output_paths import (
    common_output_folder,
    open_documents,
    open_folder,
    single_output_folder,
)
from ethernity.app.widgets.actions import ActionButton, action_grid, modal_action_row
from ethernity.app.widgets.collapsible import collapsible_panel
from ethernity.app.widgets.form import FormRow, FormSection
from ethernity.tasks.models import TaskExecutionPlan, TaskExecutionResult, TaskIssue
from ethernity.tasks.task_types import TaskKey

_DOCUMENT_FINGERPRINT_RE = re.compile(r"[0-9a-fA-F]{64}")
ResultContextAction = Literal["test_recovery"]


class TaskResult(Widget):
    """Post-run success or failure summary."""

    BINDINGS = [("escape", "close", "Close")]

    class CloseRequested(Message):
        def __init__(self, result: TaskResult, *, return_to_form: bool = False) -> None:
            super().__init__()
            self.result = result
            self.return_to_form = return_to_form
            self.task = result._task_key
            self.issues = result._recoverable_errors
            self.section = result._return_section

    class ContextActionRequested(Message):
        """Ask the app to test the backup represented by this completed result."""

        def __init__(self, view: TaskResult, action: ResultContextAction) -> None:
            super().__init__()
            self.view = view
            self.action = action
            self.task = view._task_key
            assert view._result is not None
            self.result = view._result

    class Closed(Message):
        """Notify the app when the user leaves this completed run."""

        def __init__(self, view: TaskResult) -> None:
            super().__init__()
            self.view = view
            self.task = view._task_key
            self.result = view._result

    def on_unmount(self) -> None:
        self.app.post_message(self.Closed(self))

    def __init__(
        self,
        *,
        task: TaskKey,
        title: str,
        result: TaskExecutionResult | None = None,
        error: str | None = None,
        error_detail: str | None = None,
        failed_stage: str | None = None,
        output_note: str | None = None,
        recoverable_errors: tuple[TaskIssue, ...] = (),
        reviewed_plan: TaskExecutionPlan | None = None,
        return_section: str | None = None,
        allow_return: bool = True,
        context_actions_enabled: bool = False,
    ) -> None:
        super().__init__()
        self._task_key = task
        self._title = title
        self._result = result
        self._error = error
        self._error_detail = error_detail
        self._failed_stage = failed_stage
        self._output_note = output_note
        self._recoverable_errors = recoverable_errors
        self._reviewed_plan = reviewed_plan
        self._return_section = return_section
        self._allow_return = allow_return
        self._context_actions_enabled = context_actions_enabled

    @property
    def task_key(self) -> TaskKey:
        return self._task_key

    @property
    def result(self) -> TaskExecutionResult | None:
        return self._result

    def compose(self) -> ComposeResult:
        success = self._result is not None and self._result.ok
        result_class = (
            "cancelled"
            if self._result is not None and self._result.status == "cancelled"
            else "partial"
            if self._result is not None and self._result.status == "partially_succeeded"
            else "success"
            if success
            else "failure"
        )
        with Vertical(id="result-document", classes=f"document {result_class}"):
            with Vertical(id="result-header", classes="document-header"):
                yield Static(
                    self._result_title(success),
                    id="result-title",
                    markup=False,
                    classes="screen-title",
                )
                if self._result is not None and self._result.status == "partially_succeeded":
                    yield Static(
                        "Files saved, but a follow-up step failed.",
                        id="result-status",
                        classes="warning",
                        markup=False,
                    )
                if self._failed_stage:
                    yield Static(
                        f"Stopped while: {self._failed_stage}", markup=False, classes="detail-text"
                    )
                if self._output_note:
                    yield Static(self._output_note, markup=False, classes="detail-text")
                if not success:
                    yield Static(
                        self._failure_message(),
                        id="result-status",
                        classes="failure",
                        markup=False,
                    )
            with VerticalScroll(id="result-body", classes="document-body"):
                if success:
                    yield from self._compose_success_body()
                else:
                    yield from self._compose_failure_body()

                if self._has_technical_details():
                    with collapsible_panel(
                        "result-details-panel",
                        "Technical details",
                        classes="result-details-panel",
                        title_classes="result-details-title",
                    ):
                        yield from self._compose_technical_details()

            yield self._footer_actions(success)

    def _footer_actions(self, success: bool) -> HorizontalGroup:
        action_buttons: list[ActionButton] = [ActionButton("Close", "result-close")]
        if not success and self._allow_return:
            action_buttons.append(
                ActionButton(self._return_action_label(), "result-return", variant="primary")
            )
        elif success:
            action_buttons[0] = ActionButton("Done", "result-close")
            if self._document_paths():
                action_buttons.append(
                    ActionButton("Open documents", "result-open-documents", variant="primary")
                )
            elif self._open_folder_path() is not None:
                action_buttons.append(
                    ActionButton("Open folder", "result-open-folder", variant="primary")
                )
        return modal_action_row("result-actions", *action_buttons, align_end=False)

    def on_mount(self) -> None:
        self.call_after_refresh(self._refresh_result_log)

    def focus_default(self) -> None:
        actions = self.query_one("#result-actions")
        primary = actions.query("Button.-primary")
        (primary.first(Button) if primary else actions.query_one("#result-close", Button)).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "result-open-documents":
            # The app owns these workers, so a failure is still reported after Done.
            self.app.run_worker(self._open_documents(), name="open-documents", group="viewer")
            return
        context_actions: dict[str, ResultContextAction] = {
            "result-test-recovery": "test_recovery",
        }
        context_action = context_actions.get(event.button.id or "")
        if context_action is not None and self._context_actions_enabled:
            self.post_message(self.ContextActionRequested(self, context_action))
            return
        if event.button.id == "result-copy-fingerprint":
            self._copy_fingerprint()
            return
        if event.button.id == "result-copy-paths":
            self._copy_paths()
            return
        if event.button.id == "result-open-folder":
            self.app.run_worker(self._open_folder(), name="open-folder", group="viewer")
            return
        if event.button.id == "result-return":
            self.post_message(self.CloseRequested(self, return_to_form=True))
            return
        if event.button.id == "result-close":
            self.action_close()

    def action_close(self) -> None:
        self.post_message(self.CloseRequested(self))

    def _compose_success_body(self) -> ComposeResult:
        result = self._result
        assert result is not None
        next_steps = self._success_next_steps()

        with FormSection(
            Label(_output_section_title(self._task_key), id="result-output-title", markup=False),
            id="result-outcome",
        ):
            with VerticalGroup(id="result-overview"):
                yield _summary_row("Destination", self._destination_summary())
                yield _summary_row("Files", _output_amount(self._task_key, result.output_paths))
                page_count = self._page_count()
                if page_count is not None:
                    yield _summary_row("PDF pages", str(page_count))

        if self._context_actions_enabled and self._document_paths():
            with FormSection("PDF recovery check", id="result-recovery-check"):
                with HorizontalGroup(id="result-check-row"):
                    yield action_grid(
                        ActionButton(
                            "Check PDFs",
                            "result-test-recovery",
                            disabled=not result.recovery_check_paths,
                        ),
                        id="result-next-actions",
                    )
                    with VerticalGroup(id="result-check-feedback"):
                        yield Static(
                            "Not checked" if result.recovery_check_paths else "No backup to check",
                            id="result-document-checks",
                            markup=False,
                        )
                        yield Static(
                            "Restored files are deleted after the check.",
                            id="result-test-guidance",
                            markup=False,
                        )

        if result.output_paths or self._context_actions():
            title = "Files" if result.output_paths else "Actions"
            with FormSection(title, id="result-files"):
                yield from self._compose_context_actions()
                with VerticalGroup(id="result-output"):
                    yield _result_path_list(
                        result.output_paths, base_dir=single_output_folder(result.output_paths)
                    )

        if next_steps:
            title = (
                "Before storing"
                if self._task_key != "restore" and self._document_paths()
                else "Next steps"
            )
            with FormSection(title, id="result-next-steps"):
                for index, step in enumerate(next_steps, start=1):
                    with HorizontalGroup(classes="result-next-step"):
                        yield Label(str(index), classes="result-step-number")
                        yield Static(step, classes="result-step-text", markup=False)

    def _compose_failure_body(self) -> ComposeResult:
        result = self._result

        if result is not None and result.status == "cancelled":
            yield Static("Your choices are saved in the form.", markup=False)
            return

        with VerticalGroup(id="result-remediation", classes="failure"):
            yield Static(
                self._remediation_title(),
                classes="section-title",
                markup=False,
            )
            if self._recoverable_errors:
                for issue in self._recoverable_errors:
                    yield Static(
                        issue.message,
                        classes="result-remediation-line detail-text",
                        markup=False,
                    )
            else:
                yield Static(
                    self._fallback_remediation(),
                    classes="result-remediation-line detail-text",
                    markup=False,
                )
            destination = self._reviewed_destination_summary()
            if destination is not None:
                yield Static(
                    f"Reviewed destination: {destination}",
                    id="result-reviewed-destination",
                    classes="result-remediation-line detail-text",
                    markup=False,
                )

        yield from self._compose_context_actions()

        if result is not None and result.output_paths:
            with VerticalGroup(id="result-output", classes="partial-output"):
                yield Static(
                    "Partial files may remain",
                    id="result-output-title",
                    markup=False,
                    classes="section-title",
                )
                yield Static(
                    f"Inspect {common_output_folder(result.output_paths)} before retrying.",
                    id="result-partial-warning",
                    markup=False,
                )
                yield Static(
                    _partial_output_amount(result.output_paths),
                    id="result-output-count",
                    markup=False,
                    classes="detail-label",
                )
                yield _result_path_list(result.output_paths)

    def _compose_context_actions(self) -> ComposeResult:
        actions = self._context_actions()
        if actions:
            yield action_grid(*actions, id="result-context-actions")

    def _compose_technical_details(self) -> ComposeResult:
        result = self._result
        if result is not None and result.details:
            with VerticalGroup(id="result-metadata"):
                yield Static("Run details", classes="detail-heading", markup=False)
                for detail in result.details:
                    yield Static(
                        f"{detail.label}: {_result_detail_value(detail.value)}",
                        classes="detail-line detail-text",
                        markup=False,
                    )

        if self._technical_detail_lines():
            yield Static("Error log", classes="detail-heading", markup=False)
            yield RichLog(
                id="result-log",
                classes="failure",
                highlight=False,
                markup=False,
                wrap=True,
            )

    def _result_title(self, success: bool) -> str:
        if self._result is not None and self._result.status == "cancelled":
            return "Cancelled"
        if success and self._result is not None and self._result.message.strip():
            return self._result.message.strip().removesuffix(".")
        if success:
            return _success_outcome_title(self._task_key)
        return _failure_title(self._task_key)

    def _is_success(self) -> bool:
        return self._result is not None and self._result.ok

    def _destination_summary(self) -> str:
        result = self._result
        if result is None or not result.output_paths:
            return "No output path"
        return common_output_folder(result.output_paths)

    def _page_count(self) -> int | None:
        result = self._result
        if result is None:
            return None
        for detail in result.details:
            if (
                detail.key in {"page_count", "pdf_page_count", "printed_pages"}
                and isinstance(detail.value, int)
                and not isinstance(detail.value, bool)
                and detail.value > 0
            ):
                return detail.value
        return None

    def _success_next_steps(self) -> tuple[str, ...]:
        if (
            self._result is not None
            and not self._result.output_paths
            and self._task_key != "settings"
        ):
            return tuple(
                dict.fromkeys(
                    (
                        "Check that the expected output exists before relying on it.",
                        *self._result.next_steps,
                    )
                )
            )
        return self._result.next_steps if self._result is not None else ()

    def _return_step_label(self) -> str:
        for issue in self._recoverable_errors:
            if issue.section:
                return _section_label(issue.section)
        if self._return_section is not None:
            return _section_label(self._return_section)
        return "workflow"

    def _return_action_label(self) -> str:
        step = self._return_step_label()
        return "Back to form" if step == "workflow" else f"Edit {step}"

    def _remediation_title(self) -> str:
        if self._recoverable_errors:
            return "Fix before retrying"
        if self._allow_return and self._return_step_label() != "workflow":
            return f"Check {self._return_step_label()}"
        return "Before retrying"

    def _fallback_remediation(self) -> str:
        if self._return_section == "output":
            return "Make sure the destination is writable and has enough free space."
        if self._allow_return:
            return "Check the inputs, then run the task again."
        return "Check the destination for partial files before retrying."

    def _context_actions(self) -> tuple[ActionButton, ...]:
        actions: list[ActionButton] = []
        if self._document_fingerprint() is not None:
            actions.append(ActionButton("Copy fingerprint", "result-copy-fingerprint"))
        if self._copy_paths_text() is not None:
            copy_label = "Copy paths" if self._reported_output_paths() else "Copy destination"
            actions.append(ActionButton(copy_label, "result-copy-paths"))
        if self._open_folder_path() is not None and (
            not self._is_success() or self._document_paths()
        ):
            actions.append(ActionButton("Open folder", "result-open-folder"))
        return tuple(actions)

    def _document_paths(self) -> tuple[Path, ...]:
        return tuple(
            path for path in self._reported_output_paths() if path.suffix.lower() == ".pdf"
        )

    def show_context_action_result(
        self, action: ResultContextAction, message: str, *, success: bool
    ) -> None:
        """Display the app's test outcome without implying that paper was verified."""

        checks = self.query_one("#result-document-checks", Static)
        checks.update(message)
        checks.set_class(success, "success")
        checks.set_class(not success, "failure")
        checks.display = True
        self._set_context_actions_disabled(False)
        checks.call_after_refresh(checks.scroll_visible, animate=False)

    def set_context_action_running(self, action: ResultContextAction) -> None:
        self._set_context_actions_disabled(True)
        checks = self.query_one("#result-document-checks", Static)
        checks.remove_class("success", "failure")
        checks.update("Checking PDFs...")
        checks.display = True
        checks.call_after_refresh(checks.scroll_visible, animate=False)

    def _set_context_actions_disabled(self, disabled: bool) -> None:
        for button in self.query("#result-next-actions Button").results(Button):
            button.disabled = disabled or (
                button.id == "result-test-recovery"
                and (self._result is None or not self._result.recovery_check_paths)
            )

    async def _open_documents(self) -> None:
        try:
            await asyncio.to_thread(open_documents, self._document_paths())
        except OSError as exc:
            self.app.notify(
                f"Ethernity could not open the documents: {exc}", severity="error", markup=False
            )
            return
        self.app.notify("Opening generated documents.")

    def _has_technical_details(self) -> bool:
        result = self._result
        return bool(
            (result is not None and result.details)
            or self._error_detail
            or any(issue.code for issue in self._recoverable_errors)
        )

    def _open_folder_path(self) -> Path | None:
        reported = self._reported_output_paths()
        if reported:
            return single_output_folder(reported)
        planned = self._planned_output_paths()
        if not planned:
            return None
        if self._task_key in {"backup", "restore", "rebuild", "replace_recovery_docs"}:
            return _nearest_existing_folder(planned[0])
        folder = single_output_folder(planned)
        return _nearest_existing_folder(folder) if folder is not None else None

    def _copy_paths_text(self) -> str | None:
        paths = self._reported_output_paths() or self._planned_output_paths()
        if not paths:
            return None
        return "\n".join(str(path) for path in paths)

    def _reported_output_paths(self) -> tuple[Path, ...]:
        result = self._result
        return result.output_paths if result is not None else ()

    def _planned_output_paths(self) -> tuple[Path, ...]:
        if self._is_success() or self._reviewed_plan is None:
            return ()
        return self._reviewed_plan.output_paths

    def _reviewed_destination_summary(self) -> str | None:
        paths = self._planned_output_paths()
        if not paths:
            return None
        return "\n".join(str(path) for path in paths)

    def _document_fingerprint(self) -> str | None:
        result = self._result
        if result is None or not result.ok:
            return None
        for detail in result.details:
            value = detail.value
            if (
                detail.key == "doc_hash"
                and isinstance(value, str)
                and _DOCUMENT_FINGERPRINT_RE.fullmatch(value) is not None
            ):
                return value
        return None

    def _copy_fingerprint(self) -> None:
        fingerprint = self._document_fingerprint()
        if fingerprint is None:
            return
        self.app.copy_to_clipboard(fingerprint)
        self.app.notify("Document fingerprint copied.")

    def _copy_paths(self) -> None:
        paths_text = self._copy_paths_text()
        if paths_text is None:
            return
        self.app.copy_to_clipboard(paths_text)
        message = "Output paths copied." if self._reported_output_paths() else "Destination copied."
        self.app.notify(message)

    async def _open_folder(self) -> None:
        folder = self._open_folder_path()
        if folder is None:
            return
        try:
            await asyncio.to_thread(open_folder, folder)
        except OSError as exc:
            self.app.notify(
                f"Ethernity could not open the folder: {exc}", severity="error", markup=False
            )
            return
        self.app.notify("Opening output folder.")

    def _technical_detail_lines(self) -> tuple[str, ...]:
        lines = [self._error_detail] if self._error_detail else []
        lines.extend(
            f"{issue.code}: {issue.message}" for issue in self._recoverable_errors if issue.code
        )
        return tuple(lines)

    def _refresh_result_log(self) -> None:
        result_logs = list(self.query("#result-log").results(RichLog))
        if not result_logs:
            return
        log = result_logs[0]
        log.clear()
        for line in self._technical_detail_lines():
            log.write(line)

    def _failure_message(self) -> str:
        if self._error:
            return self._error
        if self._result is not None and self._result.message:
            return self._result.message
        return "The task stopped before it completed."


def _summary_row(label: str, value: str) -> FormRow:
    return FormRow(
        Label(label, classes="detail-label", markup=False),
        Static(value, classes="detail-value", markup=False),
    )


def _result_path_list(paths: tuple[Path, ...], *, base_dir: Path | None = None) -> OptionList:
    displayed = (path.relative_to(base_dir) if base_dir is not None else path for path in paths)
    return OptionList(
        *(Option(Content.from_text(str(path), markup=False)) for path in displayed),
        id="result-output-paths",
        compact=True,
    )


def _nearest_existing_folder(path: Path | None) -> Path | None:
    if path is None:
        return None
    candidate = path if path.is_dir() else path.parent
    for folder in (candidate, *candidate.parents):
        if folder.exists() and folder.is_dir():
            return folder
    return None


def _success_outcome_title(task: TaskKey) -> str:
    return {
        "backup": "Backup created",
        "restore": "Files restored",
        "add_files": "Backup update created",
        "rebuild": "Backup rebuilt",
        "replace_recovery_docs": "Replacement recovery sheets created",
        "kit": "Offline recovery kit created",
        "settings": "Settings saved",
    }[task]


def _failure_title(task: TaskKey) -> str:
    return {
        "backup": "Backup failed",
        "restore": "Restore failed",
        "add_files": "Backup update failed",
        "rebuild": "Rebuild failed",
        "replace_recovery_docs": "Recovery sheet replacement failed",
        "kit": "Offline recovery kit failed",
        "settings": "Settings save failed",
    }[task]


def _output_amount(task: TaskKey, paths: tuple[Path, ...]) -> str:
    pdf_count = sum(path.suffix.lower() == ".pdf" for path in paths)
    if pdf_count:
        documents = f"{pdf_count} {'PDF' if pdf_count == 1 else 'PDFs'}"
        other_count = len(paths) - pdf_count
        if other_count:
            documents += f", {other_count} other {'file' if other_count == 1 else 'files'}"
        return documents
    count = len(paths)
    singular, plural = {
        "backup": ("backup file", "backup files"),
        "restore": ("restored path", "restored paths"),
        "add_files": ("PDF", "PDFs"),
        "rebuild": ("rebuilt backup file", "rebuilt backup files"),
        "replace_recovery_docs": ("replacement file", "replacement files"),
        "kit": ("offline recovery kit PDF", "offline recovery kit PDFs"),
        "settings": ("output", "outputs"),
    }[task]
    return f"{count} {singular if count == 1 else plural}"


def _partial_output_amount(paths: tuple[Path, ...]) -> str:
    noun = "path" if len(paths) == 1 else "paths"
    return f"The task reported {len(paths)} {noun} before it failed."


def _section_label(section: str) -> str:
    return {
        "advanced": "advanced options",
        "authentication": "signature check",
        "backup": "backup source",
        "files": "files",
        "freshness": "backup version",
        "output": "destination",
        "qr": "QR setup",
        "recovery": "recovery setup",
        "signature": "signing-key recovery",
        "source": "source",
        "target": "backup version",
        "unlock": "unlock method",
    }.get(section, section.replace("_", " "))


def _output_section_title(task: TaskKey) -> str:
    if task == "restore":
        return "Files restored"
    return "Files created"


def _result_detail_value(value: str | int | bool | None | tuple[str, ...]) -> str:
    if isinstance(value, tuple):
        return ", ".join(value) if value else "none"
    return "none" if value is None else str(value)
