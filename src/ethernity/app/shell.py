from __future__ import annotations

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.reactive import Reactive
from textual.screen import Screen
from textual.widget import Widget
from textual.widgets import Button, Label, ListView

from ethernity.app.navigation import NAV_LABELS, SIDEBAR_TASKS, app_version_label, nav_items
from ethernity.app.widgets.navigation import NavigationBar, SidebarItems
from ethernity.app.widgets.task_canvas import TaskCanvas


class WorkspaceScreen(Screen[None]):
    """Focus and blur repaint their controls. Avoid repainting the entire terminal too."""

    focused: Reactive[Widget | None] = Reactive(None, repaint=False)


def compose_app_shell() -> ComposeResult:
    with Vertical(id="app-shell"):
        with Vertical(id="workbench-frame"):
            yield from _compose_workbench()


def _compose_workbench() -> ComposeResult:
    with Horizontal(id="app-header"):
        yield Label("ETHERNITY", id="app-header-brand")
        yield Label(app_version_label(), id="app-header-status")
    with NavigationBar(id="workbench-navigation"):
        yield Button(
            "Backup",
            id="nav-create",
            tooltip="Backup (1)",
        )
        yield Button(
            "Restore",
            id="nav-restore",
            tooltip="Restore (2)",
        )
        yield Button(
            "Manage",
            id="nav-manage",
        )
        yield Button(
            "Recovery Kit",
            id="nav-kit",
        )
        yield Button(
            NAV_LABELS["settings"],
            id="nav-settings",
        )
        yield Button(
            "Help", id="nav-help", action="app.help", tooltip="Help and keyboard shortcuts (?)"
        )
    with Horizontal(id="shell"):
        with Vertical(id="task-sidebar"):
            yield Label("ethernity", classes="pane-heading")
            with SidebarItems(id="sidebar-items"):
                for key, task in SIDEBAR_TASKS.items():
                    heading = {"backup": "TASKS", "add_files": "MAINTENANCE", "kit": "TOOLS"}.get(
                        task
                    )
                    if heading:
                        yield Label(heading, classes="sidebar-group")
                    yield Button(NAV_LABELS[task], id=key)
                yield Button("Help   ?", id="side-help", action="app.help")
            yield Label(app_version_label(), id="sidebar-version")
        with Vertical(id="nav-menu-anchor"):
            with Vertical(id="nav-menu", classes="popup-menu"):
                yield ListView(
                    *nav_items(),
                    id="nav-list",
                )
        with Vertical(id="workspace"):
            yield TaskCanvas(id="task-canvas")
