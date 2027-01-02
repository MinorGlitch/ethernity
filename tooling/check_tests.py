"""Run the same Python test selections and coverage gates locally and in CI."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from coverage import Coverage, CoverageData, CoverageException

from tooling import release_resources

if sys.platform != "win32":
    import fcntl

ROOT = Path(__file__).resolve().parents[1]
# One file for all checkouts and worktrees of a user. Not in the temporary folder, which can
# differ from one shell to the next.
LOCK = Path.home() / ".cache/ethernity/check-tests.lock"
OPENED = "tests/ui/desk/opened"
UI_SUITES = ("ui-opened", "ui-other")
SUITES = {
    "fast": ("tests/unit", "-m", "not slow"),
    "core": ("tests/unit", "tests/integration"),
    "rendering": ("tests/rendering",),
    "ui-opened": (OPENED,),
    "ui-other": ("tests/ui", f"--ignore={OPENED}"),
    "visual": ("tests/visual",),
    "e2e": ("tests/e2e",),
    "portability": ("tests/unit", "tests/ui", "tests/integration", "-m", "portability"),
}
# UI tests mount a fresh app per case. Let idle workers take cases from busy files.
# Keep shared PDF samples and E2E pairs using the same issued sheets on one worker.
DISTRIBUTION = {
    "core": "worksteal",
    "rendering": "loadgroup",
    "ui-opened": "worksteal",
    "ui-other": "worksteal",
    "visual": "load",
    "e2e": "loadgroup",
}
WORKER_LIMITS = {"fast": 4, "e2e": 5, "portability": 2}
COVERAGE_SUITES = ("core", "rendering", *UI_SUITES)
COVERAGE_GATES = {
    "src/ethernity/*": 85,
    "src/ethernity/app/desk/*": 85,
    "tooling/document_inspector_app/*": 45,
}


@contextmanager
def one_run_at_a_time(suite: str) -> Iterator[None]:
    """Wait until no other test run of this user is at work on this machine.

    Runs that overlap take several times as long, and tests that wait for the app time out. The
    system frees the lock when a run ends in any way, so a file that is left over blocks nobody.
    """
    # An else, not a return: the type check for Windows leaves out a branch, but reads on
    # after a return.
    if sys.platform == "win32":
        yield
    else:
        LOCK.parent.mkdir(parents=True, exist_ok=True)
        with LOCK.open("a+", encoding="utf-8") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                lock.seek(0)
                print(f"Waiting for another test run to end: {lock.read().strip()}", flush=True)
                fcntl.flock(lock, fcntl.LOCK_EX)
            lock.truncate(0)
            lock.write(f"{suite} in {ROOT}, process {os.getpid()}\n")
            lock.flush()
            yield


def run_module(module: str, *args: str, env: dict[str, str] | None = None) -> int:
    command = [sys.executable, "-m", module, *args]
    print(f"\n$ {shlex.join(command)}", flush=True)
    return subprocess.run(command, cwd=ROOT, env=env, check=False).returncode


def run_suite(suite: str, results: Path, *, coverage: bool = False) -> int:
    workers = WORKER_LIMITS.get(suite, 6)
    args = [
        *SUITES[suite],
        "-n",
        "logical",
        f"--maxprocesses={workers}",
        f"--dist={DISTRIBUTION.get(suite, 'loadfile')}",
        "--durations=30",
        f"--junitxml={results / (suite + '.xml')}",
    ]
    env = os.environ.copy()
    env.pop("COVERAGE_FILE", None)
    env.pop("PYTEST_ADDOPTS", None)
    # Even a run without measurement supersedes the last result for that suite.
    target = results / f".coverage.{suite}"
    if suite in COVERAGE_SUITES:
        target.unlink(missing_ok=True)
    if not coverage:
        return run_module("pytest", *args, env=env)
    with tempfile.TemporaryDirectory(dir=results) as folder:
        fresh = Path(folder) / target.name
        env["COVERAGE_FILE"] = str(fresh)
        args.extend(("--cov=ethernity", "--cov=tooling.document_inspector_app", "--cov-report="))
        status = run_module("pytest", *args, env=env)
        if status:
            return status
        if not fresh.is_file():
            print(f"Coverage incomplete: missing {target.name}.", file=sys.stderr)
            return 1
        fresh.replace(target)
        return 0


def check_coverage(results: Path) -> int:
    files = [results / f".coverage.{suite}" for suite in COVERAGE_SUITES]
    missing = [path.name for path in files if not path.is_file()]
    if missing:
        print(f"Coverage incomplete: missing {', '.join(missing)}.", file=sys.stderr)
        return 1
    # combine(strict=True) tolerates a broken input if another one is usable.
    with tempfile.TemporaryDirectory(dir=results) as folder:
        combined = Coverage(data_file=str(Path(folder) / ".coverage"))
        for path in files:
            data = CoverageData(basename=str(path))
            try:
                data.read()
                if not data.has_arcs() or not any(data.arcs(f) for f in data.measured_files()):
                    print(f"Coverage incomplete: no branch data in {path.name}", file=sys.stderr)
                    return 1
                combined.get_data().update(data)
            except CoverageException as exc:
                print(f"Coverage incomplete: {path.name}: {exc}", file=sys.stderr)
                return 1
            finally:
                data.close()
        return check_gates(combined, results)


def check_gates(combined: Coverage, results: Path) -> int:
    failed = False
    for pattern, minimum in COVERAGE_GATES.items():
        name = Path(pattern).parent.name
        report = results / f"coverage-{name}.json"
        combined.json_report(include=[pattern], outfile=str(report))
        totals = json.loads(report.read_text(encoding="utf-8"))["totals"]
        covered, total = totals["covered_branches"], totals["num_branches"]
        overall = totals["percent_covered"]
        passed = total > 0 and covered * 100 >= minimum * total and overall >= minimum
        print(
            f"{pattern} branches {covered}/{total} ({totals['percent_branches_covered']:.2f}%), "
            f"overall {overall:.2f}%, minimum {minimum}%: {'passed' if passed else 'FAILED'}"
        )
        if not passed:
            combined.report(include=[pattern])
            failed = True
    return int(failed)


def check_setup() -> bool:
    """Do not call a run complete if optional local tools would silently skip checks."""
    missing = [tool for tool in ("node", "pdftoppm", "pdfinfo") if shutil.which(tool) is None]
    if not (ROOT / "kit/node_modules").is_dir():
        missing.append("kit/node_modules")
    try:
        release_resources.require_kit_bundles(
            ROOT / "src/ethernity" / release_resources.KIT_RESOURCE_PATH
        )
    except ValueError as exc:
        missing.append(str(exc))
    for name in sorted(release_resources.REQUIRED_KIT_NAMES):
        if name.endswith(".bundle.html"):
            packed = ROOT / "kit/dist" / name.replace(".html", ".packed.html")
            if not packed.is_file() or not packed.stat().st_size:
                missing.append(str(packed.relative_to(ROOT)))
    if missing:
        print(
            f"Missing or invalid test prerequisites: {', '.join(missing)}. See CONTRIBUTING.md.",
            file=sys.stderr,
        )
    return not missing


def run_all(results: Path) -> int:
    if not check_setup():
        return 1
    outcomes = {suite: run_suite(suite, results, coverage=True) for suite in COVERAGE_SUITES}
    if any(outcomes.values()):
        print("Coverage gates not checked because a contributing test suite failed.")
        outcomes["coverage"] = 1
    else:
        outcomes["coverage"] = check_coverage(results)
    for suite in ("e2e", "visual"):
        outcomes[suite] = run_suite(suite, results)
    print("\nFull local Python check:")
    for suite, status in outcomes.items():
        print(f"  {suite}: {'FAILED' if status else 'passed'}")
    print("CI still checks other platforms, JavaScript/browser tests, packaging and audits.")
    return int(any(outcomes.values()))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "suite", nargs="?", default="all", choices=("all", "ui", *SUITES, "coverage")
    )
    parser.add_argument("--coverage", action="store_true", help="Collect coverage for one CI group")
    parser.add_argument("--results-dir", type=Path, default=ROOT / "test-results")
    args = parser.parse_args(argv)
    if args.coverage and args.suite not in (*COVERAGE_SUITES, "ui"):
        parser.error("--coverage is only for core, rendering and ui; all includes it")
    results = args.results_dir.resolve()
    results.mkdir(parents=True, exist_ok=True)
    with one_run_at_a_time(args.suite):
        if args.suite == "coverage":
            return check_coverage(results)
        if args.suite == "all":
            return run_all(results)
        print(f"Partial check: {args.suite} only. Run without a suite name for the full check.")
        if args.suite == "ui":
            outcomes = [run_suite(suite, results, coverage=args.coverage) for suite in UI_SUITES]
            return int(any(outcomes))
        return run_suite(args.suite, results, coverage=args.coverage)


if __name__ == "__main__":
    raise SystemExit(main())
