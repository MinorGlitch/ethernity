"""Imports go down only: the desk and the command, then the jobs, then the core.

The two older packages, tasks and workflows, are being taken apart. Until they are gone they
may not get a new module, and they stay free of both frontends.
"""

import ast
from collections.abc import Iterator
from importlib.util import resolve_name
from pathlib import Path

import pytest

PACKAGE_ROOT = Path(__file__).parents[2] / "src" / "ethernity"
LEGACY_MODULES = Path(__file__).with_name("legacy_modules.txt")
FRONTENDS = ("ethernity.app", "ethernity.run", "ethernity.cli", "click", "rich", "textual")
ABOVE_THE_CORE = (*FRONTENDS, "ethernity.jobs", "ethernity.tasks", "ethernity.workflows")
CORE = ("formats", "crypto", "encoding", "qr", "extensions", "security", "render", "config", "core")

# Where a part stands below src/ethernity, and what it must not import.
MUST_NOT_IMPORT = {
    **{part: ABOVE_THE_CORE for part in CORE},
    "jobs": FRONTENDS,
    "tasks": FRONTENDS,
    "workflows": (*FRONTENDS, "ethernity.tasks"),
    "run": ("ethernity.app", "textual"),
    "app": ("ethernity.run", "click"),
}
# A part that is not there yet has nothing to read. Every other part must show imports.
NOT_THERE_YET = ("jobs",)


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


@pytest.mark.parametrize("part", sorted(MUST_NOT_IMPORT))
def test_no_part_imports_what_stands_above_or_beside_it(part) -> None:
    imports = list(_imports(PACKAGE_ROOT / part))
    assert imports or part in NOT_THERE_YET, f"no imports were read below {part}"
    violations = [
        f"{place}: {module}"
        for place, module in imports
        if _is_within(module, MUST_NOT_IMPORT[part])
    ]
    assert not violations, f"{part} imports what it must not:\n" + "\n".join(violations)


def test_the_older_packages_get_no_new_module() -> None:
    listed = set(LEGACY_MODULES.read_text(encoding="utf-8").split())
    present = {
        path.relative_to(PACKAGE_ROOT).as_posix()
        for package in ("tasks", "workflows")
        for path in (PACKAGE_ROOT / package).rglob("*.py")
    }
    added = sorted(present - listed)
    assert not added, "new code belongs to jobs, the desk or the command, not here:\n" + "\n".join(
        added
    )
    gone = sorted(listed - present)
    assert not gone, "take these out of legacy_modules.txt, they are gone:\n" + "\n".join(gone)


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
