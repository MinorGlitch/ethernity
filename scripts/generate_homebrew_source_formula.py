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
#
# You should have received a copy of the GNU General Public License along with this program.
# If not, see <https://www.gnu.org/licenses/>.

from __future__ import annotations

import argparse
import ast
import hashlib
import operator
import re
import tomllib
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

_ROOT_LOCK_PACKAGE_NAME = "ethernity-backup"
_HOMEBREW_PYTHON_MINOR = 13
_HOMEBREW_PYTHON_TAG = f"cp3{_HOMEBREW_PYTHON_MINOR}"
_RESOURCE_PLACEHOLDER = "  # @locked-python-resources@"


class HomebrewTarget(NamedTuple):
    system: str
    architecture: str
    minimum_version: tuple[int, int]
    condition: str


# Keep wheel requirements within the existing macOS 13 / glibc 2.35 package
# baselines, even when the bottle builders run newer operating systems.
_HOMEBREW_TARGETS = (
    HomebrewTarget("darwin", "arm64", (13, 0), "OS.mac? && Hardware::CPU.arm?"),
    HomebrewTarget("darwin", "x86_64", (13, 0), "OS.mac? && Hardware::CPU.intel?"),
    HomebrewTarget("linux", "x86_64", (2, 35), "OS.linux? && Hardware::CPU.intel?"),
    HomebrewTarget("linux", "aarch64", (2, 35), "OS.linux? && Hardware::CPU.arm?"),
)

# The formula uses ordinary CPython, not a free-threaded or debug interpreter.
_HOMEBREW_WHEEL_PYTHON_ABIS = (
    {(_HOMEBREW_PYTHON_TAG, _HOMEBREW_PYTHON_TAG), (_HOMEBREW_PYTHON_TAG, "none")}
    | {(f"cp3{minor}", "abi3") for minor in range(2, _HOMEBREW_PYTHON_MINOR + 1)}
    | {(f"py3{minor}", "none") for minor in range(_HOMEBREW_PYTHON_MINOR + 1)}
    | {("py3", "none")}
)
_VERSION_MARKER_NAMES = frozenset(
    {"python_full_version", "python_version", "implementation_version"}
)
_HOMEBREW_MARKER_ENVIRONMENTS = tuple(
    {
        "sys_platform": target.system,
        "platform_system": "Darwin" if target.system == "darwin" else "Linux",
        "os_name": "posix",
        "platform_machine": target.architecture,
        "platform_python_implementation": "CPython",
        "implementation_name": "cpython",
        "python_full_version": f"3.{_HOMEBREW_PYTHON_MINOR}.0",
        "python_version": f"3.{_HOMEBREW_PYTHON_MINOR}",
    }
    for target in _HOMEBREW_TARGETS
)


def _normalize_tag(tag: str) -> str:
    value = tag.strip()
    if not value:
        raise ValueError("tag must be non-empty")
    if value.startswith("refs/tags/"):
        return value.removeprefix("refs/tags/")
    return value


def _sha256_from_url(url: str) -> str:
    hasher = hashlib.sha256()
    request = urllib.request.Request(
        url, headers={"User-Agent": "ethernity-homebrew-source-formula-generator"}
    )
    with urllib.request.urlopen(request) as response:  # nosec: B310 - fixed GitHub release URL
        while True:
            chunk = response.read(1024 * 1024)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest()


def _render_formula(template: str, source_url: str, source_sha: str) -> str:
    lines = template.splitlines(keepends=True)
    replaced = False
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith('url "') and "/archive/refs/tags/" in stripped:
            lines[index] = f'  url "{source_url}"\n'
            next_index = index + 1
            while next_index < len(lines) and not lines[next_index].strip():
                next_index += 1
            if next_index >= len(lines) or not lines[next_index].strip().startswith('sha256 "'):
                raise ValueError("template does not contain a top-level sha256 line after url")
            lines[next_index] = f'  sha256 "{source_sha}"\n'
            replaced = True
            break
    if not replaced:
        raise ValueError("template does not contain a top-level source url line")
    return "".join(lines)


def _normalize_package_name(name: str) -> str:
    return name.strip().lower().replace("_", "-")


def _sha256_from_lock_hash(value: str) -> str:
    prefix = "sha256:"
    if not value.startswith(prefix):
        raise ValueError(f"lockfile hash is not SHA-256: {value!r}")
    digest = value[len(prefix) :]
    if re.fullmatch(r"[0-9a-f]{64}", digest) is None:
        raise ValueError(f"locked package file has invalid SHA-256 digest: {value!r}")
    return digest


def _wheel_filename(wheel: dict[str, object]) -> str:
    url = str(wheel["url"])
    return url.rsplit("/", 1)[-1]


def _supports_homebrew_python(filename: str) -> bool:
    _, python_tags, abi_tags, _ = filename.removesuffix(".whl").rsplit("-", 3)
    return any(
        (python_tag, abi_tag) in _HOMEBREW_WHEEL_PYTHON_ABIS
        for python_tag in python_tags.split(".")
        for abi_tag in abi_tags.split(".")
    )


def _supports_platform(tag: str, target: HomebrewTarget) -> bool:
    if tag == "any":
        return True
    if target.system == "darwin":
        match = re.fullmatch(r"macosx_(\d+)_(\d+)_(arm64|x86_64|universal2)", tag)
        return bool(
            match
            and match[3] in (target.architecture, "universal2")
            and (int(match[1]), int(match[2])) <= target.minimum_version
        )
    match = re.fullmatch(r"manylinux_(\d+)_(\d+)_(x86_64|aarch64)", tag)
    if match:
        return (
            match[3] == target.architecture
            and (int(match[1]), int(match[2])) <= target.minimum_version
        )
    legacy = re.fullmatch(r"manylinux(1|2010|2014)_(x86_64|aarch64)", tag)
    return bool(
        legacy
        and legacy[2] == target.architecture
        and (legacy[1] == "2014" or target.architecture == "x86_64")
    )


def _choose_wheel(package: dict[str, object], target: HomebrewTarget) -> dict[str, object] | None:
    # cbor2's macOS wheels lack the Mach-O header space Homebrew needs to
    # relocate their dylib IDs. Build from the locked source with Homebrew's
    # linker flags; ABI/platform compatibility alone does not make a bottle safe.
    if target.system == "darwin" and package.get("name") == "cbor2":
        return None
    wheels = package.get("wheels", [])
    if not isinstance(wheels, list):
        return None
    matches: list[dict[str, object]] = []
    for wheel in wheels:
        if not isinstance(wheel, dict):
            continue
        filename = _wheel_filename(wheel)
        platform_tags = filename.removesuffix(".whl").rsplit("-", 1)[-1].split(".")
        if _supports_homebrew_python(filename) and any(
            _supports_platform(tag, target) for tag in platform_tags
        ):
            matches.append(wheel)
    if not matches:
        return None
    matches.sort(
        key=lambda wheel: (
            _wheel_filename(wheel).endswith("-any.whl"),
            _HOMEBREW_PYTHON_TAG not in _wheel_filename(wheel),
            _wheel_filename(wheel),
        )
    )
    return matches[0]


def _choose_package_file_for_resource(
    package: dict[str, object], target: HomebrewTarget
) -> tuple[str, str] | None:
    selected = _choose_wheel(package, target)
    if selected is None:
        selected = package.get("sdist")
    if isinstance(selected, dict):
        url = str(selected["url"])
        if not url.startswith("https://"):
            raise ValueError(f"locked package URL is not HTTPS: {url}")
        return url, _sha256_from_lock_hash(str(selected["hash"]))
    return None


def _load_lock_packages(lock_path: Path) -> dict[str, dict[str, object]]:
    data = tomllib.loads(lock_path.read_text(encoding="utf-8"))
    packages = data.get("package")
    if not isinstance(packages, list):
        raise ValueError("uv.lock does not contain a package list")
    by_name: dict[str, dict[str, object]] = {}
    for package in packages:
        if not isinstance(package, dict):
            continue
        name_value = package.get("name")
        if not isinstance(name_value, str):
            continue
        by_name[_normalize_package_name(name_value)] = package
    return by_name


def _formula_dependency_names(formula: str) -> set[str]:
    return {
        _normalize_package_name(match.group(1))
        for match in re.finditer(r'^\s*depends_on "([^"]+)"', formula, flags=re.MULTILINE)
    }


def _is_version_string(value: str) -> bool:
    return bool(value) and all(part.isdigit() for part in value.split("."))


def _version_key(value: str) -> tuple[int, ...]:
    return tuple(int(part) for part in value.split("."))


def _compare_marker_values(left: str, right: str, op: ast.cmpop, *, left_name: str | None) -> bool:
    if isinstance(op, ast.In):
        return left in right
    if isinstance(op, ast.NotIn):
        return left not in right
    comparisons: dict[type[ast.cmpop], Callable[..., bool]] = {
        ast.Eq: operator.eq,
        ast.NotEq: operator.ne,
        ast.Lt: operator.lt,
        ast.LtE: operator.le,
        ast.Gt: operator.gt,
        ast.GtE: operator.ge,
    }
    compare = comparisons.get(type(op))
    if compare is None:
        raise ValueError(f"unsupported marker operator: {ast.dump(op)}")
    if (
        left_name in _VERSION_MARKER_NAMES
        and _is_version_string(left)
        and _is_version_string(right)
    ):
        return compare(_version_key(left), _version_key(right))
    return compare(left, right)


def _evaluate_marker_comparison(node: ast.Compare, environment: dict[str, str]) -> bool:
    left = _evaluate_marker_node(node.left, environment)
    left_name = node.left.id if isinstance(node.left, ast.Name) else None
    if not isinstance(left, str):
        raise ValueError("marker comparison left operand must be a string value")
    for op, comparator in zip(node.ops, node.comparators, strict=True):
        right = _evaluate_marker_node(comparator, environment)
        if not isinstance(right, str):
            raise ValueError("marker comparison right operand must be a string value")
        if not _compare_marker_values(left, right, op, left_name=left_name):
            return False
        left = right
        left_name = comparator.id if isinstance(comparator, ast.Name) else None
    return True


def _evaluate_marker_boolean(node: ast.BoolOp, environment: dict[str, str]) -> bool:
    values = [_evaluate_marker_node(value, environment) for value in node.values]
    if not all(isinstance(value, bool) for value in values):
        raise ValueError("marker boolean expressions must compare boolean values")
    if isinstance(node.op, ast.And):
        return all(values)
    if isinstance(node.op, ast.Or):
        return any(values)
    raise ValueError(f"unsupported marker boolean operator: {ast.dump(node.op)}")


def _evaluate_marker_node(node: ast.AST, environment: dict[str, str]) -> bool | str:
    if isinstance(node, ast.BoolOp):
        return _evaluate_marker_boolean(node, environment)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        value = _evaluate_marker_node(node.operand, environment)
        if not isinstance(value, bool):
            raise ValueError("marker 'not' operand must be boolean")
        return not value
    if isinstance(node, ast.Compare):
        return _evaluate_marker_comparison(node, environment)
    if isinstance(node, ast.Name):
        if node.id not in environment:
            raise ValueError(f"unsupported marker variable: {node.id}")
        return environment[node.id]
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    raise ValueError(f"unsupported marker expression: {ast.dump(node)}")


def _marker_applies_to_environment(marker: str, environment: dict[str, str]) -> bool:
    expression = ast.parse(marker, mode="eval")
    result = _evaluate_marker_node(expression.body, environment)
    if not isinstance(result, bool):
        raise ValueError("marker did not evaluate to a boolean")
    return result


def _dependency_applies_to_homebrew(
    dependency: dict[str, object], targets: tuple[HomebrewTarget, ...]
) -> bool:
    marker = dependency.get("marker")
    if not isinstance(marker, str):
        return True
    return any(
        _marker_applies_to_environment(marker, environment)
        for target, environment in zip(
            _HOMEBREW_TARGETS, _HOMEBREW_MARKER_ENVIRONMENTS, strict=True
        )
        if target in targets
    )


def _package_dependency_names(
    package: dict[str, object], targets: tuple[HomebrewTarget, ...]
) -> list[str]:
    dependencies = package.get("dependencies", [])
    if not isinstance(dependencies, list):
        return []
    names: list[str] = []
    for dependency in dependencies:
        if not isinstance(dependency, dict):
            continue
        if not _dependency_applies_to_homebrew(dependency, targets):
            continue
        name_value = dependency.get("name")
        if isinstance(name_value, str):
            names.append(_normalize_package_name(name_value))
    return names


def _required_runtime_resource_names(
    lock_packages: dict[str, dict[str, object]],
    *,
    formula_dependency_names: set[str] | None = None,
    targets: tuple[HomebrewTarget, ...] = _HOMEBREW_TARGETS,
) -> set[str]:
    root_package = lock_packages.get(_ROOT_LOCK_PACKAGE_NAME)
    if root_package is None:
        raise ValueError(f"uv.lock does not contain root package {_ROOT_LOCK_PACKAGE_NAME!r}")

    formula_dependencies = formula_dependency_names or set()
    pending = list(_package_dependency_names(root_package, targets))
    required: set[str] = set()
    while pending:
        package_name = pending.pop()
        if package_name in required:
            continue
        if package_name in formula_dependencies:
            continue
        package = lock_packages.get(package_name)
        if package is None:
            raise ValueError(f"uv.lock is missing runtime package {package_name!r}")
        required.add(package_name)
        pending.extend(_package_dependency_names(package, targets))
    return required


def _resource_block(package_name: str, selected: tuple[str, str], indent: str) -> str:
    url, sha = selected
    return (
        f'{indent}resource "{package_name}" do\n'
        f'{indent}  url "{url}"\n'
        f'{indent}  sha256 "{sha}"\n'
        f"{indent}end\n"
    )


def _render_resource(
    package_name: str,
    package: dict[str, object],
    targets: tuple[HomebrewTarget, ...] = _HOMEBREW_TARGETS,
) -> str:
    choices: dict[tuple[str, str], list[str]] = {}
    for target in targets:
        selected = _choose_package_file_for_resource(package, target)
        if selected is None:
            raise ValueError(
                f"no locked package file matches {package_name} on "
                f"{target.system}/{target.architecture}"
            )
        choices.setdefault(selected, []).append(target.condition)
    if len(choices) == 1 and targets == _HOMEBREW_TARGETS:
        return _resource_block(package_name, next(iter(choices)), "  ")

    blocks = []
    for index, (selected, conditions) in enumerate(choices.items()):
        keyword = "if" if index == 0 else "elsif"
        condition = (
            conditions[0]
            if len(conditions) == 1
            else " || ".join(f"({value})" for value in conditions)
        )
        blocks.append(f"  {keyword} {condition}\n")
        blocks.append(_resource_block(package_name, selected, "    "))
    blocks.append("  end\n")
    return "".join(blocks)


def _render_resources_from_lock(formula: str, lock_packages: dict[str, dict[str, object]]) -> str:
    if formula.splitlines().count(_RESOURCE_PLACEHOLDER) != 1:
        raise ValueError("formula template must contain exactly one locked resource placeholder")
    required = {
        target: _required_runtime_resource_names(
            lock_packages,
            formula_dependency_names=_formula_dependency_names(formula),
            targets=(target,),
        )
        for target in _HOMEBREW_TARGETS
    }
    names = set().union(*required.values())
    resources = "\n".join(
        _render_resource(
            name,
            lock_packages[name],
            tuple(target for target, packages in required.items() if name in packages),
        )
        for name in sorted(names)
    )
    build_dependencies = _render_build_dependencies(lock_packages, required)
    return formula.replace(_RESOURCE_PLACEHOLDER + "\n", build_dependencies + resources)


def _render_build_dependencies(
    lock_packages: dict[str, dict[str, object]], required: dict[HomebrewTarget, set[str]]
) -> str:
    # Keep the existing source-build toolchain for every target that needs it,
    # including future wheel-to-source fallbacks. Wheel-only targets need neither.
    source_targets = [
        target
        for target in _HOMEBREW_TARGETS
        if any(_choose_wheel(lock_packages[name], target) is None for name in required[target])
    ]
    # Pillow's Linux wheels use the system zlib. The formula links them to Homebrew's instead.
    needs_zlib = any(
        "pillow" in required[target] and _choose_wheel(lock_packages["pillow"], target) is not None
        for target in _HOMEBREW_TARGETS
        if target.system == "linux"
    )
    zlib = (
        '  on_linux do\n    depends_on "patchelf" => :build\n    depends_on "zlib-ng-compat"\n'
        "  end\n\n"
        if needs_zlib
        else ""
    )
    if not source_targets:
        return zlib
    dependencies = ['depends_on "pkgconf" => :build', 'depends_on "rust" => :build']
    if len(source_targets) == len(_HOMEBREW_TARGETS):
        return "".join(f"  {line}\n" for line in dependencies) + "\n" + zlib
    blocks = []
    for system, block in (("darwin", "on_macos"), ("linux", "on_linux")):
        targets = [target for target in source_targets if target.system == system]
        if not targets:
            continue
        lines = [f"  {block} do"]
        indent = "    "
        if len(targets) == 1:
            arch = "intel" if targets[0].architecture == "x86_64" else "arm"
            lines.append(f"    on_{arch} do")
            indent += "  "
        lines.extend(f"{indent}{line}" for line in dependencies)
        if len(targets) == 1:
            lines.append("    end")
        lines.append("  end\n\n")
        blocks.append("\n".join(lines))
    return "".join(blocks) + zlib


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate source-based Homebrew formula from template."
    )
    parser.add_argument("--repo", required=True, help="GitHub repository slug (owner/name).")
    parser.add_argument("--tag", required=True, help="Release tag (e.g. v0.2.1).")
    parser.add_argument("--template", required=True, help="Path to formula template file.")
    parser.add_argument("--output", required=True, help="Output formula file path.")
    parser.add_argument("--lock", default="uv.lock", help="Path to uv.lock dependency lockfile.")
    parser.add_argument(
        "--source-archive",
        type=Path,
        help="Install from this local archive instead of the release.",
    )
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    tag = _normalize_tag(args.tag)
    template_path = Path(args.template)
    output_path = Path(args.output)
    lock_path = Path(args.lock)
    source_url = (
        f"https://github.com/{args.repo}/releases/download/{tag}/ethernity-source-{tag}.tar.gz"
    )
    if args.source_archive:
        source_url = args.source_archive.resolve().as_uri()
        with args.source_archive.open("rb") as stream:
            source_sha = hashlib.file_digest(stream, "sha256").hexdigest()
    else:
        source_sha = _sha256_from_url(source_url)

    template = template_path.read_text(encoding="utf-8")
    rendered = _render_formula(template, source_url, source_sha)
    rendered = _render_resources_from_lock(rendered, _load_lock_packages(lock_path))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(rendered, encoding="utf-8")
    print(f"Wrote source formula to {output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
