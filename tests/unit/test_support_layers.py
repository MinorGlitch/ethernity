"""The test helpers build on each other in one direction, and on no suite of tests."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from importlib.util import resolve_name
from pathlib import Path

SUPPORT = Path(__file__).parents[1] / "support"
PACKAGE = "tests.support"

# The helpers of the app, the lowest first. Each may import from the layers below its own.
LAYERS = (
    ("samples", "waiting"),
    ("desk",),
    ("cells",),
    ("screens", "opened_backup", "runs"),
    ("update_tasks", "new_place_tasks"),
    ("pictures",),
)
# The one step to the side: a run takes the made-up count of New backup.
WITHIN_A_LAYER = {"runs": {"screens"}}
# The helpers beside the layers, and all that each may import.
BESIDE = {
    "__init__": set(),
    "backups": set(),
    "commands": set(),
    "counting": {"desk", "waiting"},
    "documents": {"samples"},
    "terminal_session": {"commands"},
    # The small programs that tests start. They find each other by the name of the file.
    "apps": set(),
}
# What every layer may import too.
FOR_EVERY_LAYER = {"backups"}


def _may_import() -> dict[str, set[str]]:
    allowed = dict(BESIDE)
    below = set(FOR_EVERY_LAYER)
    for layer in LAYERS:
        allowed |= {helper: below | WITHIN_A_LAYER.get(helper, set()) for helper in layer}
        below = below | set(layer)
    return allowed


def _helper_of(path: Path) -> str:
    return path.relative_to(SUPPORT).with_suffix("").parts[0]


def _imports_of(source: str, package: str = PACKAGE) -> Iterator[tuple[int, str]]:
    """Yield the line of each import, inside functions too, and the full name of what it imports."""

    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            yield from ((node.lineno, alias.name) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level:
                module = resolve_name("." * node.level + module, package)
            yield from ((node.lineno, f"{module}.{alias.name}") for alias in node.names)


def _refused(helper: str, module: str) -> bool:
    """Whether this helper may not import this. ``module`` is the full name of what it imports."""

    parts = module.split(".")
    if parts[0] != "tests":
        return False
    if parts[1:2] != ["support"] or len(parts) < 3:
        return True
    return parts[2] != helper and parts[2] not in _may_import()[helper]


def test_every_helper_has_its_place() -> None:
    there = {_helper_of(path) for path in SUPPORT.rglob("*.py")}
    assert there == set(_may_import())


def test_helpers_import_only_from_the_layers_below() -> None:
    faults = [
        f"{path.relative_to(SUPPORT.parent)}:{line} imports {module}"
        for path in sorted(SUPPORT.rglob("*.py"))
        for line, module in _imports_of(
            path.read_text(encoding="utf-8"),
            ".".join((PACKAGE, *path.relative_to(SUPPORT).parent.parts)),
        )
        if _refused(_helper_of(path), module)
    ]
    assert not faults, "test helpers import what is not below them:\n" + "\n".join(faults)


def test_the_rule_tells_the_helpers_apart() -> None:
    wanted = {
        ("samples", "from tests.unit import test_page_sketch"): True,
        ("pictures", "from tests.visual.conftest import pytest_addoption"): True,
        ("pictures", "from tests import visual"): True,
        ("pictures", "import tests.visual.conftest"): True,
        ("pictures", "from ..visual import conftest"): True,
        ("pictures", "def later():\n    from tests.ui import desk"): True,
        ("screens", "from tests.support.runs import open_run"): True,
        ("runs", "from tests.support.screens import made_up_backup_count"): False,
        ("desk", "from tests.support import cells"): True,
        ("desk", "from .waiting import PATIENCE"): False,
        ("opened_backup", "from tests.support.backups import PASSPHRASE"): False,
        ("backups", "from tests.support.waiting import PATIENCE"): True,
        ("pictures", "from tests.support.terminal_session import wait_until"): True,
        ("samples", "from ethernity.page_sizes import PAPER_SIZES"): False,
    }
    found = {
        (helper, source): _refused(helper, module)
        for helper, source in wanted
        for _, module in _imports_of(source)
    }
    assert found == wanted
