"""Imports go down only: the desk and the command, then the jobs, then the core.

The two older packages, tasks and workflows, are being taken apart. Until they are gone they
may not get a new module, may not grow, and stay free of both frontends. Nothing new may stand
beside the known parts either: that is how a layer nobody planned would come back.
"""

import ast
from collections.abc import Iterator
from importlib.util import resolve_name
from pathlib import Path

import pytest

PACKAGE_ROOT = Path(__file__).parents[2] / "src" / "ethernity"
LEGACY_MODULES = Path(__file__).with_name("legacy_modules.txt")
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
LEGACY = ("ethernity.tasks", "ethernity.workflows")
ABOVE_THE_CORE = (*FRONTENDS, "ethernity.jobs", *LEGACY)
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
    "tasks",
    "workflows",
    "resources",
}

# Where a part stands below src/ethernity, and what it must not import.
MUST_NOT_IMPORT = {
    **{part: ABOVE_THE_CORE for part in CORE},
    "jobs": FRONTENDS,
    "tasks": FRONTENDS,
    "workflows": (*FRONTENDS, "ethernity.tasks"),
    "run": (*STARTERS, "ethernity.app", "ethernity.cli", "textual"),
    "app": (*STARTERS, "ethernity.run", "ethernity.cli", "click"),
}
# A part that is not there yet has nothing to read, and these three files import nothing of
# ethernity at all. Every other part must show imports. Take "jobs" out with the first job.
MAY_SHOW_NO_IMPORTS = ("jobs", "page_sizes.py", "version.py", "publication.py")
# The legacy modules a job may still import until what they hold has moved. The migration of a
# job adds what that job needs, by full name, and takes it out again when it has moved.
JOBS_MAY_STILL_IMPORT: tuple[str, ...] = ()
# Lines of Python in each legacy package. They only go down: lower them when code leaves.
LEGACY_CEILING = {"tasks": 20142, "workflows": 10723}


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


def test_a_job_imports_only_the_legacy_modules_listed_for_it() -> None:
    violations = [
        f"{place}: {module}"
        for place, module in _imports(PACKAGE_ROOT / "jobs")
        if _is_within(module, LEGACY) and not _is_within(module, JOBS_MAY_STILL_IMPORT)
    ]
    assert not violations, "a job leans on legacy code that is not listed:\n" + "\n".join(
        violations
    )


def test_nothing_new_stands_beside_the_known_parts() -> None:
    present = {
        path.name
        for path in PACKAGE_ROOT.iterdir()
        if path.suffix == ".py" or (path / "__init__.py").exists() or path.name == "resources"
    }
    assert present <= KNOWN_PARTS, (
        f"not a known part of the program: {sorted(present - KNOWN_PARTS)}"
    )


@pytest.mark.parametrize("package", sorted(LEGACY_CEILING))
def test_the_older_packages_do_not_grow(package) -> None:
    lines = sum(
        len(path.read_text(encoding="utf-8").splitlines())
        for path in (PACKAGE_ROOT / package).rglob("*.py")
    )
    ceiling = LEGACY_CEILING[package]
    assert lines <= ceiling, f"{package} has {lines} lines of Python, its ceiling is {ceiling}"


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
