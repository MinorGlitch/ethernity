"""Task and workflow logic must remain usable without either user interface."""

import ast
from collections.abc import Iterator
from importlib.util import resolve_name
from pathlib import Path

import pytest

PACKAGE_ROOT = Path(__file__).parents[2] / "src" / "ethernity"
ADAPTER_MODULES = ("ethernity.app", "ethernity.run", "ethernity.cli", "click", "rich", "textual")


# What the desk may use of the package around it. The rest of ethernity.app starts the desk.
DESK_MAY_IMPORT = tuple(
    f"ethernity.app.{module}"
    for module in ("bootstrap", "desk", "desktop_session", "output_paths", "path_selection")
)


def _imports(folder: Path) -> Iterator[tuple[str, str]]:
    """Yield where each import below a folder stands, and the full name of what it imports."""

    for path in sorted(folder.rglob("*.py")):
        package = ".".join(("ethernity", *path.relative_to(PACKAGE_ROOT).parent.parts))
        yield from _imports_of(path.read_text(encoding="utf-8"), package, path.name)


def _imports_of(source: str, package: str, name: str) -> Iterator[tuple[str, str]]:
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level:
                module = resolve_name("." * node.level + module, package)
            modules = [f"{module}.{alias.name}" for alias in node.names]
        else:
            continue
        for module in modules:
            yield f"{package}/{name}:{node.lineno}", module


def _is_within(module: str, prefixes: tuple[str, ...]) -> bool:
    return any(module == prefix or module.startswith(f"{prefix}.") for prefix in prefixes)


def _starts_the_desk(module: str) -> bool:
    return _is_within(module, ("ethernity.app",)) and not _is_within(module, DESK_MAY_IMPORT)


@pytest.mark.parametrize(
    "layer,forbidden",
    [("tasks", ADAPTER_MODULES), ("workflows", (*ADAPTER_MODULES, "ethernity.tasks"))],
)
def test_domain_layers_do_not_import_ui_or_command_adapters(layer, forbidden) -> None:
    violations = [
        f"{place}: {module}"
        for place, module in _imports(PACKAGE_ROOT / layer)
        if _is_within(module, forbidden)
    ]
    assert not violations, "adapter imports in shared logic:\n" + "\n".join(violations)


def test_the_desk_does_not_import_what_starts_it() -> None:
    imports = list(_imports(PACKAGE_ROOT / "app" / "desk"))
    assert imports
    violations = [f"{place}: {module}" for place, module in imports if _starts_the_desk(module)]
    assert not violations, "the desk imports what starts it:\n" + "\n".join(violations)


def test_the_desk_rule_tells_the_launchers_apart() -> None:
    refused = {
        "from ethernity.app.browser import run_browser",
        "from ethernity.app import desktop_tray",
        "from ..browser import LocalServer",
        "import ethernity.app.browser",
        "from ethernity.app.desktop_tray import run_desktop",
    }
    allowed = {
        "from ethernity.app.desktop_session import publish_activity",
        "from ethernity.app import output_paths",
        "from .look import DESK_THEME",
        "from ethernity.tasks.models import TaskIssue",
    }
    imported = {
        source: [module for _, module in _imports_of(source, "ethernity.app.desk", "example.py")]
        for source in refused | allowed
    }
    # A line whose import is not found would not be refused either.
    not_read = {source: modules for source, modules in imported.items() if len(modules) != 1}
    assert not not_read
    assert {source for source, (module,) in imported.items() if _starts_the_desk(module)} == refused
