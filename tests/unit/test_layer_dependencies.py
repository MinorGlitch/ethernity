"""The frontends depend on the jobs and the core. Neither frontend imports the other."""

import ast
from collections.abc import Iterator
from graphlib import TopologicalSorter
from importlib.util import resolve_name
from pathlib import Path

import pytest

from tests import PROJECT_ROOT

PACKAGE_ROOT = PROJECT_ROOT / "src" / "ethernity"
STARTERS = ("ethernity.main", "ethernity.desktop", "ethernity.__main__")
FRONTENDS = (
    *STARTERS,
    "ethernity.app",
    "ethernity.run",
    "ethernity.cli",
    "click",
    "rich",
    "textual",
)
ABOVE_THE_CORE = (*FRONTENDS, "ethernity.jobs")
CORE = (
    "formats",
    "crypto",
    "encoding",
    "qr",
    "extensions",
    "security",
    "render",
    "config",
    "core",
    "publication.py",
    "page_sizes.py",
    "version.py",
)
# Everything that may stand directly below src/ethernity. A new name here is a new part of the
# program, and that is a decision of the owner, not a place to put code that has no home.
KNOWN_PARTS = {
    *CORE,
    "__init__.py",
    "__main__.py",
    "main.py",
    "desktop.py",
    "app",
    "run",
    "jobs",
    "resources",
}

# Where a part stands below src/ethernity, and what it must not import.
MUST_NOT_IMPORT = {
    **{part: ABOVE_THE_CORE for part in CORE},
    "jobs": FRONTENDS,
    "run": (*STARTERS, "ethernity.app", "ethernity.cli", "textual"),
    "app": (*STARTERS, "ethernity.run", "ethernity.cli", "click"),
}
MAY_SHOW_NO_IMPORTS = ("page_sizes.py", "version.py", "publication.py")
# What the desk may use of the package around it. The rest of ethernity.app starts the desk.
DESK_MAY_IMPORT = tuple(
    f"ethernity.app.{module}"
    for module in ("bootstrap", "desk", "desktop_session", "output_paths", "path_selection")
)


def _imports(folder: Path) -> Iterator[tuple[str, str]]:
    """Yield where each import below a folder stands, and the full name of what it imports."""

    for path in [folder] if folder.is_file() else sorted(folder.rglob("*.py")):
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
    assert imports or part in MAY_SHOW_NO_IMPORTS, f"no imports were read below {part}"
    violations = [
        f"{place}: {module}"
        for place, module in imports
        if _is_within(module, MUST_NOT_IMPORT[part])
    ]
    assert not violations, f"{part} imports what it must not:\n" + "\n".join(violations)


def test_jobs_only_import_themselves_and_shared_code_within_jobs() -> None:
    for package in (PACKAGE_ROOT / "jobs").iterdir():
        if not (package / "__init__.py").is_file():
            continue
        allowed = (f"ethernity.jobs.{package.name}", "ethernity.jobs.shared")
        assert not [
            (place, module)
            for place, module in _imports(package)
            if _is_within(module, ("ethernity.jobs",)) and not _is_within(module, allowed)
        ]


def test_nothing_new_stands_beside_the_known_parts() -> None:
    present = {path.relative_to(PACKAGE_ROOT).parts[0] for path in PACKAGE_ROOT.rglob("*.py")}
    assert present <= KNOWN_PARTS, (
        f"not a known part of the program: {sorted(present - KNOWN_PARTS)}"
    )


def test_the_desk_does_not_import_what_starts_it() -> None:
    imports = list(_imports(PACKAGE_ROOT / "app" / "desk"))
    assert imports
    violations = [f"{place}: {module}" for place, module in imports if _starts_the_desk(module)]
    assert not violations, "the desk imports what starts it:\n" + "\n".join(violations)


@pytest.mark.parametrize("part", ["widgets", "execution"])
def test_shared_desk_code_is_independent_of_task_screens(part: str) -> None:
    screens = ("ethernity.app.desk.screens", "ethernity.app.desk.panels")
    imports = list(_imports(PACKAGE_ROOT / "app" / "desk" / part))
    assert imports
    assert not [(place, module) for place, module in imports if _is_within(module, screens)]


def test_pictures_use_facts_without_running_jobs() -> None:
    allowed = ("ethernity.jobs.shared.documents", "ethernity.jobs.shared.file_summary")
    imports = list(_imports(PACKAGE_ROOT / "app" / "desk" / "pictures"))
    assert imports
    assert not [
        (place, module)
        for place, module in imports
        if _is_within(module, ("ethernity.jobs",)) and not _is_within(module, allowed)
    ]


def test_shared_helpers_are_acyclic_and_do_not_import_test_suites() -> None:
    support = PROJECT_ROOT / "tests" / "support"
    dependencies: TopologicalSorter[str] = TopologicalSorter()
    for path in support.rglob("*.py"):
        package = ".".join(path.parent.relative_to(PROJECT_ROOT).parts)
        helper = path.relative_to(support).with_suffix("").parts[0]
        for place, module in _imports_of(path.read_text(encoding="utf-8"), package, path.name):
            if module.split(".")[0] != "tests":
                continue
            assert module.startswith("tests.support."), f"{place} imports {module}"
            imported = module.split(".")[2]
            if imported != helper:
                dependencies.add(helper, imported)
    dependencies.prepare()  # Raises CycleError with the offending imports.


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
        "from ethernity.jobs.shared.issues import JobIssue",
    }
    imported = {
        source: [module for _, module in _imports_of(source, "ethernity.app.desk", "example.py")]
        for source in refused | allowed
    }
    # A line whose import is not found would not be refused either.
    not_read = {source: modules for source, modules in imported.items() if len(modules) != 1}
    assert not not_read
    assert {source for source, (module,) in imported.items() if _starts_the_desk(module)} == refused
