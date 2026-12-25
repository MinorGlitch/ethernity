from __future__ import annotations

import asyncio
from collections.abc import Iterable
from functools import partial
from pathlib import Path

import rich
from rich.traceback import Traceback
from textual.app import ComposeResult, SystemCommand
from textual.screen import Screen
from textual.theme import Theme

from ethernity.app.app_state import (
    InitialTaskStates,
    apply_settings_defaults,
    build_initial_task_states,
)
from ethernity.app.backup_context import LoadedBackupContext
from ethernity.app.backup_estimate_controller import BackupEstimateController
from ethernity.app.bindings import APP_BINDINGS, APP_SUB_TITLE, APP_TITLE
from ethernity.app.desktop_session import DesktopDriver, DesktopShutdownRequested
from ethernity.app.editing.actions import TaskEditingActions
from ethernity.app.events import AppEventHandlers
from ethernity.app.execution import ReviewedTask
from ethernity.app.execution_controller import ExecutionController
from ethernity.app.mutations.actions import TaskMutationActions
from ethernity.app.output_paths import open_folder, single_output_folder
from ethernity.app.recovery_check_controller import RecoveryCheckController
from ethernity.app.settings_controller import SettingsController
from ethernity.app.shell import WorkspaceScreen, compose_app_shell
from ethernity.app.source_assessment_controller import SourceAssessmentController
from ethernity.app.task_catalog import review_label
from ethernity.app.task_view import TaskViewActions
from ethernity.app.widgets.settings_form import SettingsForm
from ethernity.app.widgets.task_canvas import TaskCanvas
from ethernity.app.workflow_presenter import initial_workflow_ui_states
from ethernity.app.workflow_registry import WORKFLOWS
from ethernity.security import prepare_disposable_worker_runtime
from ethernity.tasks.add_files import AddFilesTaskState
from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.kit import PrintKitTaskState
from ethernity.tasks.models import TaskExecutionResult
from ethernity.tasks.rebuild import RebuildTaskState
from ethernity.tasks.replace_recovery_docs import ReplaceRecoveryDocsTaskState
from ethernity.tasks.restore import RestoreTaskState
from ethernity.tasks.settings import SettingsTaskState
from ethernity.tasks.task_types import TaskKey

_TASK_COMMAND_DESCRIPTIONS: dict[TaskKey, str] = {
    "backup": "Create paper backup documents for selected files",
    "restore": "Recover files from backup documents",
    "add_files": "Add or replace files in an existing backup",
    "rebuild": "Create a standalone backup from the loaded history",
    "replace_recovery_docs": "Create new recovery sheets for an existing backup",
    "kit": "Print the reusable offline recovery tool",
    "settings": "Change saved defaults",
}

ETHERNITY_DARK_THEME = Theme(
    name="ethernity-dark",
    primary="#ACD0E6",
    secondary="#A7BCCA",
    accent="#B4D3E5",
    foreground="#E6E8E9",
    background="#131517",
    surface="#191C1F",
    panel="#25343E",
    warning="#F0A06A",
    error="#EB879B",
    success="#8CCBAD",
    variables={
        "text": "#E6E8E9",
        "text-muted": "#A4AEB7",
        "text-disabled": "#828B94",
        "text-primary": "#ACD0E6",
        "text-warning": "#F0A06A",
        "text-error": "#EB879B",
        "text-success": "#8CCBAD",
        "button-foreground": "#E6E8E9",
        "block-cursor-foreground": "#141B20",
        "block-cursor-text-style": "none",
        "border": "#778692",
        "border-blurred": "#343A40",
        "button-color-foreground": "#141B20",
        "button-focus-text-style": "bold",
        "input-selection-background": "#ACD0E6 35%",
    },
)

ETHERNITY_LIGHT_THEME = Theme(
    name="ethernity-light",
    primary="#805818",
    secondary="#74694D",
    accent="#805818",
    foreground="#2C3028",
    background="#F4F0E6",
    surface="#EAE5D9",
    panel="#DDD6C7",
    warning="#A64719",
    error="#AD2F49",
    success="#25694D",
    dark=False,
    variables={
        "text": "#2C3028",
        "text-muted": "#656959",
        "text-disabled": "#959889",
        "text-primary": "#805818",
        "text-warning": "#A64719",
        "text-error": "#AD2F49",
        "text-success": "#25694D",
        "button-foreground": "#2C3028",
        "block-cursor-foreground": "#FFFAF0",
        "block-cursor-text-style": "none",
        "border": "#797A69",
        "border-blurred": "#CDC6B6",
        "button-color-foreground": "#FFFAF0",
        "button-focus-text-style": "bold",
        "input-selection-background": "#805818 25%",
    },
)


class EthernityApp(
    AppEventHandlers,
    TaskEditingActions,
    TaskMutationActions,
    TaskViewActions,
):
    """Terminal-first Ethernity application shell."""

    BINDINGS = APP_BINDINGS
    TITLE = APP_TITLE
    SUB_TITLE = APP_SUB_TITLE
    HORIZONTAL_BREAKPOINTS = [
        (0, "-ethernity-narrow"),
        (110, "-ethernity-standard"),
        (150, "-ethernity-wide"),
    ]
    VERTICAL_BREAKPOINTS = [
        (0, "-ethernity-short"),
        (28, "-ethernity-tall"),
    ]

    def __init__(
        self,
        backup_state: BackupTaskState | None = None,
        restore_state: RestoreTaskState | None = None,
        add_files_state: AddFilesTaskState | None = None,
        rebuild_state: RebuildTaskState | None = None,
        replace_recovery_docs_state: ReplaceRecoveryDocsTaskState | None = None,
        kit_state: PrintKitTaskState | None = None,
        settings_state: SettingsTaskState | None = None,
    ) -> None:
        prepare_disposable_worker_runtime()
        super().__init__()
        self.register_theme(ETHERNITY_DARK_THEME)
        self.register_theme(ETHERNITY_LIGHT_THEME)
        if self.theme == "textual-dark":
            self.theme = ETHERNITY_DARK_THEME.name
        elif self.theme in {ETHERNITY_DARK_THEME.name, ETHERNITY_LIGHT_THEME.name}:
            requested_theme = self.theme
            self.theme = "textual-dark"
            self.theme = requested_theme
        self.active_task: TaskKey = "backup"
        self._install_task_states(
            build_initial_task_states(
                backup_state=backup_state,
                restore_state=restore_state,
                add_files_state=add_files_state,
                rebuild_state=rebuild_state,
                replace_recovery_docs_state=replace_recovery_docs_state,
                kit_state=kit_state,
                settings_state=settings_state,
            )
        )
        self._default_animation_level = self.animation_level
        self._apply_interface_settings()
        self._initial_task_payloads = self._task_payloads()
        self._last_validation = {}
        self.execution_controller = ExecutionController(self)
        self.settings_controller = SettingsController(self)
        self._last_execution_result: TaskExecutionResult | None = None
        self._last_reviewed_task: ReviewedTask | None = None
        self._review_edit_task: TaskKey | None = None
        self._preparing_review_task: TaskKey | None = None
        self._desktop_shutdown_requested = False
        self.workflow_ui_states = initial_workflow_ui_states()
        self.source_assessment_controller = SourceAssessmentController(self)
        self.backup_estimate_controller = BackupEstimateController(self)
        self.recovery_check_controller = RecoveryCheckController(self)
        self._nav_menu_open = False
        self._loaded_backup_context: LoadedBackupContext | None = None

    def _task_payloads(self) -> dict[TaskKey, str]:
        return {
            workflow.key: getattr(self, workflow.state_attribute).model_dump_json()
            for workflow in WORKFLOWS
        }

    @property
    def running_task(self) -> TaskKey | None:
        """Task whose reviewed snapshot currently owns the execution worker."""
        return self.execution_controller.running_task

    def get_default_screen(self) -> WorkspaceScreen:
        return WorkspaceScreen(id="_default")

    def compose(self) -> ComposeResult:
        yield from compose_app_shell()

    def _fatal_error(self) -> None:
        """Report an unhandled error without printing local variables.

        Textual's default crash report shows each frame's locals, which can hold a passphrase.
        """
        self.bell()
        self.panic(Traceback(show_locals=False, width=None, suppress=[rich]))

    def on_unmount(self) -> None:
        self.source_assessment_controller.close()
        self.backup_estimate_controller.close()
        self.recovery_check_controller.close()

    def on_desktop_shutdown_requested(self, _event: DesktopShutdownRequested) -> None:
        if self._desktop_shutdown_requested:
            return
        self._desktop_shutdown_requested = True
        self.screen.disabled = True
        self._finish_desktop_shutdown()

    def _finish_desktop_shutdown(self) -> None:
        # The execution controller owns the write/commit boundary. Never kill its worker.
        if (
            self._desktop_shutdown_requested
            and self.running_task is None
            and self._preparing_review_task is None
        ):
            # Let an already-started screen mount finish before tearing down its widgets.
            self.call_after_refresh(self.exit)

    def _publish_desktop_status(self, text: str, *, busy: bool) -> None:
        if isinstance(self._driver, DesktopDriver):
            self._driver.publish_status(text, busy=busy)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if self._desktop_shutdown_requested:
            return False
        if self.running_task is not None and action in {
            "command_palette",
            "help",
            "diagnostics",
            "open_navigation",
            "show_task",
            "review",
        }:
            return False
        if action == "back":
            return (
                self._preparing_review_task is not None
                or self._nav_menu_open
                or any(
                    canvas.preview_open or canvas.document is not None
                    for canvas in self.query(TaskCanvas)
                )
            )
        if action == "toggle_preview":
            return any(canvas.has_preview for canvas in self.query(TaskCanvas))
        if action == "open_navigation":
            return True if self.screen is self.screen_stack[0] else None
        return super().check_action(action, parameters)

    def action_toggle_preview(self) -> None:
        if self.screen is self.screen_stack[0] and self.running_task is None:
            self.query_one(TaskCanvas).toggle_preview()

    def action_open_navigation(self) -> None:
        if self.screen is not self.screen_stack[0]:
            return
        self._close_nav_menu(restore_focus=False)
        self._focus_top_navigation()

    def _focus_top_navigation(self) -> None:
        if not self._nav_menu_open and self.screen is self.screen_stack[0]:
            nav = (
                "#task-sidebar"
                if self.query_one("#task-sidebar").display
                else "#workbench-navigation"
            )
            self.screen.set_focus(self.query_one(f"{nav} Button.active-task"))

    def action_focus_next(self) -> None:
        """Keep Tab from moving focus underneath an open menu."""

        if self._nav_menu_open and self.screen is self.screen_stack[0]:
            self._close_nav_menu()
            return
        self.screen.focus_next()

    def action_focus_previous(self) -> None:
        """Keep Shift+Tab symmetric with forward traversal around the menu."""

        if self._nav_menu_open and self.screen is self.screen_stack[0]:
            self._close_nav_menu()
            return
        self.screen.focus_previous()

    def get_system_commands(self, screen: Screen[object]) -> Iterable[SystemCommand]:
        del screen
        yield SystemCommand(
            "Quit Ethernity",
            "Close the application",
            self.action_quit,
        )
        for workflow in WORKFLOWS:
            yield SystemCommand(
                workflow.title,
                _TASK_COMMAND_DESCRIPTIONS[workflow.key],
                partial(self._show_task, workflow.key),
            )
        yield from self._workflow_system_commands()

    def _workflow_system_commands(self) -> Iterable[SystemCommand]:
        yield SystemCommand(
            "Help for this screen",
            "Guidance and keyboard shortcuts",
            self.action_help,
        )
        if self._last_output_folder() is not None:
            yield SystemCommand(
                "Open output folder",
                "Open the folder from the last completed task",
                self.action_open_output_folder,
            )
        if self._internals_button_enabled() and self._diagnostics_available(self._current_state()):
            yield SystemCommand(
                "Show backup diagnostics",
                "View redacted details for the current backup",
                self.action_diagnostics,
            )
        if any(canvas.document is not None for canvas in self.query(TaskCanvas)):
            return
        if self.active_task == "settings":
            yield from self._settings_system_commands()
            return
        # The palette asks again on every keystroke; validating here would read source files.
        validation = self._last_validation.get(self.active_task)
        if validation is not None and validation.ready:
            yield SystemCommand(
                review_label(self.active_task),
                "Review changes before files are written",
                self.action_review,
            )
        else:
            yield SystemCommand(
                "Go to first problem",
                "Focus the first missing or invalid field",
                self.action_review,
            )

        yield from self._task_edit_system_commands()

    def _task_edit_system_commands(self) -> Iterable[SystemCommand]:
        if self.active_task == "backup":
            yield SystemCommand(
                "Add backup files",
                "Select files or folders",
                self.action_edit_primary,
            )
            yield SystemCommand(
                "Set output folder",
                "Override the automatic folder named for the backup ID",
                self.action_edit_output,
            )
        elif self.active_task == "restore":
            yield SystemCommand(
                "Load backup pages",
                "Use a backup folder, or scanned pages from PDFs, images, or folders",
                self.action_edit_primary,
            )
            yield SystemCommand(
                "Paste recovery text",
                "Use the MAIN block from a recovery sheet",
                self._edit_restore_recovery_text_source,
            )
            yield SystemCommand(
                "Load backup payload",
                "Use a payload exported from backup documents",
                self._edit_restore_payloads_source,
            )
            yield SystemCommand(
                "Change unlock method",
                "Use a passphrase, recovery sheets, or recovery payload files",
                self._edit_current_unlock,
            )
            yield SystemCommand(
                "Set latest fingerprint",
                "Check the latest loaded version against a trusted fingerprint",
                self._edit_expected_head_fingerprint,
            )
            yield SystemCommand(
                "Set restore folder",
                "Recovered files will be written here",
                self.action_edit_output,
            )
        elif self.active_task == "add_files":
            yield SystemCommand(
                "Add or replace files",
                "Select files or folders for this update",
                self.action_edit_primary,
            )
            yield SystemCommand(
                "Load backup documents",
                "Use PDFs, scans, images, or folders of documents",
                self._edit_add_files_source,
            )
            yield SystemCommand(
                "Paste recovery text",
                "Use recovery blocks for the original backup and required updates",
                self._edit_add_files_recovery_text_source,
            )
            yield SystemCommand(
                "Load backup payload",
                "Use payloads exported from the backup documents",
                self._edit_add_files_payloads_source,
            )
            yield SystemCommand(
                "Set update output folder",
                "Save new update documents to a separate folder",
                self.action_edit_output,
            )
            yield SystemCommand(
                "Change unlock method",
                "Use a passphrase, recovery sheets, or recovery payload files",
                self._edit_current_unlock,
            )
            yield SystemCommand(
                "Set latest fingerprint",
                "Check the latest loaded version against a trusted fingerprint",
                self._edit_expected_head_fingerprint,
            )
        elif self.active_task in {"rebuild", "replace_recovery_docs"}:
            yield SystemCommand(
                "Load existing backup",
                "Use a backup folder, or scanned pages from PDFs, images, or folders",
                self.action_edit_primary,
            )
            if self.active_task == "replace_recovery_docs":
                yield SystemCommand(
                    "Paste recovery text",
                    "Use the MAIN block from an existing recovery sheet",
                    self._edit_replace_recovery_text_source,
                )
                yield SystemCommand(
                    "Load backup payload",
                    "Use a payload exported from the existing backup documents",
                    self._edit_replace_payloads_source,
                )
            yield SystemCommand(
                "Change unlock method",
                "Use a passphrase, recovery sheets, or recovery payload files",
                self._edit_current_unlock,
            )
            yield SystemCommand(
                "Set latest fingerprint",
                "Check the latest loaded version against a trusted fingerprint",
                self._edit_expected_head_fingerprint,
            )
            yield SystemCommand(
                "Set output folder",
                "New documents will be written here",
                self.action_edit_output,
            )
        elif self.active_task == "kit":
            yield SystemCommand(
                "Set PDF output",
                "Choose the filename and folder",
                self.action_edit_output,
            )

    def _settings_system_commands(self) -> Iterable[SystemCommand]:
        group = self.query_one(SettingsForm).active_group
        if group != "Config file":
            yield SystemCommand(
                "Reset current section",
                "Restore defaults for this settings category",
                partial(self.settings_controller.reset_group, group),
            )
        yield SystemCommand(
            "Reset all settings",
            "Return every setting to its default value",
            self.settings_controller.request_reset_all,
        )
        return

    def action_open_output_folder(self) -> None:
        folder = self._last_output_folder()
        if folder is None:
            self.notify("No output folder is available.", severity="warning")
            return
        self.run_worker(self._open_output_folder(folder), name="open-folder", group="viewer")

    async def _open_output_folder(self, folder: Path) -> None:
        try:
            await asyncio.to_thread(open_folder, folder)
        except OSError as exc:
            self.notify(f"Could not open folder: {exc}", severity="error", markup=False)
            return
        self.notify("Opening output folder.")

    def _last_output_folder(self) -> Path | None:
        result = self._last_execution_result
        if result is None or not result.ok or not result.output_paths:
            return None
        return single_output_folder(result.output_paths)

    def _install_task_states(self, states: InitialTaskStates) -> None:
        for workflow in WORKFLOWS:
            setattr(self, workflow.state_attribute, getattr(states, workflow.key))

    def _apply_interface_settings(self) -> None:
        """Apply saved settings that change how the app itself behaves."""

        animations_off = self.settings_state.setting_value("ui_no_animations") is True
        self.animation_level = "none" if animations_off else self._default_animation_level

    def _rehydrate_workflow_defaults(self) -> None:
        self._apply_interface_settings()
        self._install_task_states(
            apply_settings_defaults(
                InitialTaskStates(
                    backup=self.backup_state,
                    restore=self.restore_state,
                    add_files=self.add_files_state,
                    rebuild=self.rebuild_state,
                    replace_recovery_docs=self.replace_recovery_docs_state,
                    kit=self.kit_state,
                    settings=self.settings_state,
                )
            )
        )
        # Compare every task with an empty one under the current defaults. A baseline kept from
        # older defaults would mark a cleared task as started.
        empty = build_initial_task_states(
            backup_state=None,
            restore_state=None,
            add_files_state=None,
            rebuild_state=None,
            replace_recovery_docs_state=None,
            kit_state=None,
            settings_state=self.settings_state,
        )
        self._initial_task_payloads = {
            workflow.key: getattr(empty, workflow.key).model_dump_json() for workflow in WORKFLOWS
        }
