"""Install Replace in a temporary source tree and exercise it against the working tree."""

import argparse
import difflib
import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
BASE = ROOT / "src"
DESK = Path("ethernity/app/desk")
TESTS = (
    "tests/unit/test_replace_facts.py",
    "tests/unit/test_endings_replace.py",
    "tests/unit/test_open_backup_scans.py",
    "tests/ui/desk/test_replace_sheets.py",
    "tests/ui/desk/test_replace_going_on.py",
    "tests/ui/desk/test_open_socket.py",
    "tests/ui/desk/test_add_run.py::test_sheets_that_were_not_made_are_made_alone",
    "tests/visual/test_desk_replace.py",
    "tests/integration/test_desk_replace.py",
)


def install(src: Path) -> None:
    shutil.copytree(BASE, src, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"))
    for file in ("replace.py", "replace_facts.py"):
        shutil.copyfile(HERE / file, src / DESK / "panels" / file)
    subprocess.run(["git", "apply", "--no-index", HERE / "host.patch"], cwd=src, check=True)


def run(src: Path, *args: str | Path, capture: bool = False) -> str:
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(map(str, (src, ROOT))))
    result = subprocess.run(
        [sys.executable, *args],
        cwd=ROOT,
        env=env,
        check=True,
        text=True,
        stdout=subprocess.PIPE if capture else None,
    )
    return result.stdout or ""


def compare(src: Path, file: str, expected: int) -> list[str]:
    original, experiment = (
        run(tree, HERE / file, capture=True).splitlines(keepends=True) for tree in (BASE, src)
    )
    if original != experiment:
        diff = difflib.unified_diff(original, experiment, "original", "experiment")
        raise SystemExit("".join(diff))
    if len(original) != expected:
        raise SystemExit(f"{file} produced {len(original)} of {expected} observations")
    return original


def size(src: Path) -> None:
    def lines(tree: Path) -> dict[Path, int]:
        desk = tree / DESK
        return {p.relative_to(desk): len(p.read_text().splitlines()) for p in desk.rglob("*.py")}

    old, new = lines(BASE), lines(src)
    for file in sorted(old.keys() | new.keys()):
        a, b = old.get(file, 0), new.get(file, 0)
        if a != b:
            print(f"{str(file):30} {a:6} {b:6} {b - a:+5}")
    a, b = sum(old.values()), sum(new.values())
    print(f"{'All desk Python':30} {a:6} {b:6} {b - a:+5}")

    def dependencies(tree: Path) -> set[Path]:
        files = run(tree, HERE / "imports.py", tree, capture=True)
        return {Path(file) for file in files.splitlines()}

    before, after = dependencies(BASE), dependencies(src)
    print(f"Desk files loaded in isolation: {len(before)} -> {len(after)}")
    print("No longer imported:", *sorted(before - after))
    if after - before:
        print("New imports:", *sorted(after - before))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("desk", "test", "compare", "size"))
    action = parser.parse_args().action
    with TemporaryDirectory(prefix="replace-test-") as directory:
        source = Path(directory) / "src"
        install(source)
        if action == "desk":
            run(source, "-m", "ethernity")
        elif action == "test":
            run(source, HERE / "standalone.py")
            run(source, "-m", "pytest", "-n", "3", "-q", *TESTS)
        elif action == "compare":
            changes = compare(source, "transitions.py", 3500)
            print(f"{len(changes)} matching edits", flush=True)
            frames = compare(source, "capture.py", 36)
            cells = sum(int(frame.split()[2]) for frame in frames)
            print(f"{len(frames)} matching frames and SVGs covering {cells:,} terminal cells")
        else:
            size(source)
