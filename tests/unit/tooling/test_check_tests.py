"""A partial or failed local test run must not masquerade as a complete CI check."""

import asyncio
import subprocess
import sys
from pathlib import Path

import pytest
from coverage import CoverageData
from tooling import check_tests, release_resources


@pytest.fixture(autouse=True)
def own_lock(monkeypatch, tmp_path_factory):
    """These tests run inside a test run, which holds the real lock: waiting for it never ends."""
    path = tmp_path_factory.mktemp("lock") / "new" / "check-tests.lock"
    monkeypatch.setattr(check_tests, "LOCK", path)
    return path


@pytest.fixture
def commands(monkeypatch, tmp_path):
    calls = []
    example = tmp_path / "example.py"
    example.write_text("if condition:\n    value = 1\nvalue = 2\n", encoding="utf-8")
    monkeypatch.setattr(check_tests, "COVERAGE_GATES", {str(example): 85})

    def run(command, *, cwd, env, check):
        calls.append((command, env))
        if env and "COVERAGE_FILE" in env:
            data = CoverageData(basename=env["COVERAGE_FILE"])
            data.add_arcs({str(example): [(-1, 1), (1, 2), (1, 3), (2, 3), (3, -1)]})
            data.write()
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(check_tests.subprocess, "run", run)
    monkeypatch.setattr(check_tests, "check_setup", lambda: True)
    return calls


def test_default_includes_every_suite_and_ignores_shell_filters(
    commands, tmp_path, capsys, monkeypatch
):
    monkeypatch.setenv("PYTEST_ADDOPTS", "-m 'not slow'")
    assert check_tests.main(["--results-dir", str(tmp_path)]) == 0
    pytest_runs = [(cmd, env) for cmd, env in commands if cmd[2] == "pytest"]
    paths = {arg for cmd, _ in pytest_runs for arg in cmd if arg.startswith("tests/")}
    assert paths == {
        "tests/unit",
        "tests/integration",
        "tests/ui",
        "tests/ui/desk/opened",
        "tests/rendering",
        "tests/e2e",
        "tests/visual",
    }
    [other] = [cmd for cmd, _ in pytest_runs if "tests/ui" in cmd]
    assert "--ignore=tests/ui/desk/opened" in other
    assert sum("tests/ui/desk/opened" in cmd for cmd, _ in pytest_runs) == 1
    assert {
        Path(env["COVERAGE_FILE"]).name for _, env in pytest_runs if "COVERAGE_FILE" in env
    } == {".coverage.core", ".coverage.rendering", ".coverage.ui-opened", ".coverage.ui-other"}
    assert all("PYTEST_ADDOPTS" not in env for _, env in pytest_runs)
    output = capsys.readouterr().out
    assert "branches 2/2" in output
    assert "Full local Python check:" in output


def test_core_selection_includes_integration_and_identifies_partial_run(commands, tmp_path, capsys):
    previous = tmp_path / ".coverage.core"
    previous.touch()
    assert check_tests.main(["core", "--results-dir", str(tmp_path)]) == 0
    assert not previous.exists()
    assert len(commands) == 1
    command, _ = commands[0]
    assert "tests/unit" in command and "tests/integration" in command
    assert "Partial check: core only." in capsys.readouterr().out


def test_failed_core_does_not_run_coverage_or_hide_other_suites(commands, monkeypatch, tmp_path):
    monkeypatch.setattr(check_tests, "check_coverage", lambda _: pytest.fail("partial data"))
    successful_run = check_tests.subprocess.run

    def fail_core(command, **kwargs):
        result = successful_run(command, **kwargs)
        result.returncode = 1 if "tests/integration" in command else 0
        return result

    monkeypatch.setattr(check_tests.subprocess, "run", fail_core)
    assert check_tests.main(["--results-dir", str(tmp_path)]) == 1
    assert any("tests/visual" in cmd for cmd, _ in commands)
    assert any("tests/e2e" in cmd for cmd, _ in commands)


def test_each_branch_gate_ignores_stale_data_and_preserves_its_inputs(
    monkeypatch, tmp_path, capsys
):
    assert check_tests.COVERAGE_GATES == {
        "src/ethernity/*": 85,
        "src/ethernity/app/desk/*": 85,
        "tooling/document_inspector_app/*": 45,
    }
    # All lines execute, but only one branch is taken. Combined coverage is 87.5%.
    example = tmp_path / "branch.py"
    example.write_text("x = 1\n" * 3 + "if x:\n    x = 2\nx = 3\n", encoding="utf-8")
    monkeypatch.setattr(check_tests, "COVERAGE_GATES", {str(example): 85})
    for suite in (*check_tests.COVERAGE_SUITES, "stale"):
        data = CoverageData(basename=str(tmp_path / f".coverage.{suite}"))
        arcs = (
            [(4, 6)]
            if suite == "stale"
            else [(-1, 1), (1, 2), (2, 3), (3, 4), (4, 5), (5, 6), (6, -1)]
        )
        data.add_arcs({str(example): arcs})
        data.write()

    def inputs():
        return {path.name: path.read_bytes() for path in tmp_path.glob(".coverage.*")}

    original = inputs()
    for _ in range(2):
        assert check_tests.check_coverage(tmp_path) == 1
        assert "branches 1/2 (50.00%), overall 87.50%" in capsys.readouterr().out
        assert inputs() == original
    (tmp_path / ".coverage.stale").replace(tmp_path / ".coverage.ui-other")
    assert check_tests.check_coverage(tmp_path) == 0
    assert "branches 2/2" in capsys.readouterr().out


def test_failed_gate_fails_the_whole_run(commands, monkeypatch, tmp_path):
    monkeypatch.setattr(check_tests, "check_coverage", lambda _results: 1)
    assert check_tests.main(["--results-dir", str(tmp_path)]) == 1
    assert any("tests/visual" in cmd for cmd, _ in commands)


def test_failed_unmeasured_run_invalidates_standalone_coverage(
    commands, tmp_path, monkeypatch, capsys
):
    for suite in check_tests.COVERAGE_SUITES:
        assert check_tests.run_suite(suite, tmp_path, coverage=True) == 0
    (tmp_path / ".coverage").touch()
    commands.clear()
    with monkeypatch.context() as patch:
        patch.setattr(check_tests, "run_module", lambda *args, **kwargs: 1)
        assert check_tests.main(["ui", "--results-dir", str(tmp_path)]) == 1
    assert check_tests.main(["coverage", "--results-dir", str(tmp_path)]) == 1
    assert not commands
    assert "missing .coverage.ui-opened, .coverage.ui-other" in capsys.readouterr().err


@pytest.mark.parametrize("problem", ["corrupt", "lines", "empty", "no-arcs"])
def test_each_suite_must_supply_readable_branch_data(commands, tmp_path, capsys, problem):
    for suite in ("core", "rendering", "ui-opened"):
        assert check_tests.run_suite(suite, tmp_path, coverage=True) == 0
    ui = tmp_path / ".coverage.ui-other"
    if problem == "corrupt":
        ui.write_bytes(b"broken")
    elif problem == "empty":
        ui.touch()
    else:
        data = CoverageData(basename=str(ui))
        if problem == "lines":
            data.add_lines({"example.py": [1]})
        else:
            data.add_arcs({})
            data.touch_file("example.py")
        data.write()
    assert check_tests.check_coverage(tmp_path) == 1
    assert ".coverage.ui-other" in capsys.readouterr().err


def test_old_data_cannot_supply_a_missing_result(commands, tmp_path, monkeypatch):
    assert check_tests.run_suite("ui-other", tmp_path, coverage=True) == 0
    monkeypatch.setattr(check_tests, "run_module", lambda *args, **kwargs: 0)
    assert check_tests.run_suite("ui-other", tmp_path, coverage=True) == 1
    assert not (tmp_path / ".coverage.ui-other").exists()


def test_full_check_stops_if_prerequisites_are_missing(commands, monkeypatch, tmp_path):
    monkeypatch.setattr(check_tests, "check_setup", lambda: False)
    assert check_tests.main(["--results-dir", str(tmp_path)]) == 1
    assert not commands


def test_setup_requires_generated_bundles_packed_references_and_tools(
    monkeypatch, tmp_path, capsys
):
    monkeypatch.setattr(check_tests, "ROOT", tmp_path)
    monkeypatch.setattr(check_tests.shutil, "which", lambda tool: f"/tools/{tool}")
    bundles = tmp_path / "src/ethernity/resources/kit"
    bundles.mkdir(parents=True)
    (bundles / "recovery_kit.bundle.html").touch()
    references = tmp_path / "kit/dist"
    references.mkdir(parents=True)
    lean = references / "recovery_kit.bundle.packed.html"
    scanner = references / "recovery_kit.scanner.bundle.packed.html"
    lean.touch()
    assert not check_tests.check_setup()
    message = capsys.readouterr().err
    assert "kit/node_modules" in message and "kit bundle too small" in message
    assert lean.name in message and scanner.name in message

    (tmp_path / "kit/node_modules").mkdir()
    for name in release_resources.REQUIRED_KIT_NAMES:
        (bundles / name).write_bytes(b"x" * release_resources.MIN_BUNDLE_BYTES)
    lean.write_text("lean")
    scanner.write_text("scanner")
    assert check_tests.check_setup()
    monkeypatch.setattr(
        check_tests.shutil, "which", lambda tool: None if tool == "node" else f"/tools/{tool}"
    )
    assert not check_tests.check_setup()
    assert "node" in capsys.readouterr().err


def test_snapshot_tests_cannot_contribute_to_coverage(commands, tmp_path):
    with pytest.raises(SystemExit) as error:
        check_tests.main(["visual", "--coverage", "--results-dir", str(tmp_path)])
    assert error.value.code == 2
    assert not commands


_SECOND_RUN = """
import sys
from pathlib import Path
from tooling import check_tests
check_tests.LOCK = Path(sys.argv[1])
with check_tests.one_run_at_a_time("core"):
    print("started", flush=True)
"""


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no lock")
async def test_a_waiting_run_starts_when_the_first_run_fails(own_lock):
    second = None
    try:
        with (
            pytest.raises(RuntimeError, match="first run failed"),
            check_tests.one_run_at_a_time("rendering"),
        ):
            second = await asyncio.create_subprocess_exec(
                sys.executable,
                "-c",
                _SECOND_RUN,
                str(own_lock),
                cwd=check_tests.ROOT,
                stdout=asyncio.subprocess.PIPE,
            )
            assert second.stdout is not None
            waiting = await asyncio.wait_for(second.stdout.readline(), 15)
            assert waiting.startswith(b"Waiting for another test run to end: rendering in ")
            assert second.returncode is None
            raise RuntimeError("first run failed")

        assert second is not None
        rest, _ = await asyncio.wait_for(second.communicate(), 15)
        assert rest == b"started\n"
        assert second.returncode == 0
        assert own_lock.read_text(encoding="utf-8").startswith("core in ")
    finally:
        if second is not None and second.returncode is None:
            second.kill()
            await second.wait()
