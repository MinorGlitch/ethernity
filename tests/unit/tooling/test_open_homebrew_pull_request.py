"""The tap receives one pull request per release, however often the workflow runs."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests import PROJECT_ROOT

SCRIPT = PROJECT_ROOT / "scripts/open_homebrew_pull_request.sh"
FAKE_GH = """#!/bin/sh
echo "$1 $2" >> "$GH_LOG"
[ "$2" = list ] && cat "$GH_OPEN"
exit 0
"""

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="runs on Linux in the workflow")


def git(*args: str, cwd: Path) -> str:
    return subprocess.check_output(["git", *args], cwd=cwd, text=True).strip()


def formula(version: str) -> str:
    return f'url "https://github.com/MinorGlitch/ethernity/releases/download/v{version}/source"\n'


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    git("init", "-q", "--bare", "--initial-branch=master", "tap.git", cwd=tmp_path)
    git("clone", "-q", "tap.git", "seed", cwd=tmp_path)
    seed = tmp_path / "seed"
    git("switch", "-qc", "master", cwd=seed)
    (seed / "Formula").mkdir()
    (seed / "Formula/ethernity.rb").write_text(formula("1.1.0"))
    git("add", ".", cwd=seed)
    identity = ("-c", "user.name=Test", "-c", "user.email=test@example.com")
    git(*identity, "commit", "-qm", "ethernity 1.1.0", cwd=seed)
    git("push", "-q", "origin", "master", cwd=seed)

    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "gh").write_text(FAKE_GH)
    (tools / "gh").chmod(0o755)
    (tmp_path / "open").write_text("")
    monkeypatch.setenv("PATH", str(tools), prepend=os.pathsep)
    monkeypatch.setenv("GH_LOG", str(tmp_path / "log"))
    monkeypatch.setenv("GH_OPEN", str(tmp_path / "open"))
    monkeypatch.setenv("TAP_REPO", "MinorGlitch/homebrew-tap")
    monkeypatch.setenv("GITHUB_REPOSITORY", "MinorGlitch/ethernity")
    return tmp_path


def propose(workspace: Path, name: str, version: str) -> list[str]:
    log = workspace / "log"
    log.unlink(missing_ok=True)
    git("clone", "-q", "tap.git", name, cwd=workspace)
    generated = workspace / "generated.rb"
    generated.write_text(formula(version))
    environment = {**os.environ, "RELEASE_TAG": f"v{version}"}
    subprocess.run(
        ["bash", str(SCRIPT), str(generated), str(workspace / name)], check=True, env=environment
    )
    return log.read_text().splitlines() if log.exists() else []


def test_release_is_proposed_on_its_own_branch_without_changing_master(workspace):
    assert propose(workspace, "first", "1.2.0") == ["pr list", "pr create"]
    remote = workspace / "tap.git"
    assert (
        git("show", "ethernity-1.2.0:Formula/ethernity.rb", cwd=remote) == formula("1.2.0").strip()
    )
    assert git("log", "-1", "--format=%s", "ethernity-1.2.0", cwd=remote) == "ethernity 1.2.0"
    assert git("log", "-1", "--format=%s", "master", cwd=remote) == "ethernity 1.1.0"


def test_second_run_updates_the_open_pull_request(workspace):
    propose(workspace, "first", "1.2.0")
    (workspace / "open").write_text("https://github.com/MinorGlitch/homebrew-tap/pull/1\n")
    assert propose(workspace, "second", "1.2.0") == ["pr list"]


def test_older_release_is_refused(workspace):
    with pytest.raises(subprocess.CalledProcessError):
        propose(workspace, "first", "1.0.9")
    assert git("branch", "--list", cwd=workspace / "tap.git") == "* master"


def test_formula_from_a_tag_archive_can_be_replaced(workspace):
    seed = workspace / "seed"
    (seed / "Formula/ethernity.rb").write_text(
        '  url "https://github.com/MinorGlitch/ethernity/archive/refs/tags/v1.0.1.tar.gz"\n'
    )
    identity = ("-c", "user.name=Test", "-c", "user.email=test@example.com")
    git(*identity, "commit", "-qam", "ethernity 1.0.1", cwd=seed)
    git("push", "-q", "origin", "master", cwd=seed)
    assert propose(workspace, "first", "1.2.0") == ["pr list", "pr create"]


def test_published_version_is_left_alone(workspace):
    assert propose(workspace, "first", "1.1.0") == []
    assert git("branch", "--list", cwd=workspace / "tap.git") == "* master"
