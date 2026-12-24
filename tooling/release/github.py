"""Small gh adapter for release publication."""

from __future__ import annotations

import json
import os
import subprocess
import urllib.parse
from pathlib import Path
from typing import Any


def run(*args: str, cwd: Path | None = None) -> str:
    return subprocess.check_output(args, cwd=cwd, text=True).strip()


def output(**values: str) -> None:
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as stream:
        for name, value in values.items():
            if "\n" in value or "\r" in value:
                raise ValueError("multiline workflow output")
            stream.write(f"{name}={value}\n")


class GitHub:
    def __init__(self, repo: str) -> None:
        self.repo = repo

    def api(self, path: str) -> Any:
        return json.loads(run("gh", "api", f"repos/{self.repo}/{path}") or "null")

    def release(self, tag: str) -> dict[str, Any] | None:
        # Only a confirmed 404 means absent. Auth, rate-limit and network errors must fail.
        result = subprocess.run(
            ["gh", "api", f"repos/{self.repo}/releases/tags/{urllib.parse.quote(tag, safe='')}"],
            text=True,
            capture_output=True,
            check=False,
        )
        if result.returncode == 0:
            return json.loads(result.stdout)
        if "(HTTP 404)" in result.stderr:
            return self.draft_release(tag)
        raise RuntimeError(result.stderr)

    def draft_release(self, tag: str) -> dict[str, Any] | None:
        # Looking up a release by tag never returns drafts, even with write access.
        pages = json.loads(
            run("gh", "api", "--paginate", "--slurp", f"repos/{self.repo}/releases?per_page=100")
        )
        drafts = [
            release["id"]
            for page in pages
            for release in page
            if release["draft"] and release["tag_name"] == tag
        ]
        if len(drafts) > 1:
            raise ValueError(f"several draft releases exist for {tag}; delete the extra ones")
        # The list can lag behind uploads, so read the release itself.
        return self.api(f"releases/{drafts[0]}") if drafts else None

    def tag_sha(self, tag: str) -> str | None:
        lines = run(
            "git",
            "ls-remote",
            f"https://github.com/{self.repo}.git",
            f"refs/tags/{tag}",
            f"refs/tags/{tag}^{{}}",
        )
        refs = dict(line.split()[::-1] for line in lines.splitlines())
        return refs.get(f"refs/tags/{tag}^{{}}", refs.get(f"refs/tags/{tag}"))

    def ensure_tag(self, tag: str, sha: str) -> None:
        current = self.tag_sha(tag)
        if current != sha:
            raise ValueError(f"tag {tag} changed or is missing: expected {sha}, found {current}")

    def download(self, tag: str, name: str, directory: Path) -> Path:
        if Path(name).name != name or name in {".", ".."}:
            raise ValueError(f"invalid asset name: {name}")
        run(
            "gh",
            "release",
            "download",
            tag,
            "--repo",
            self.repo,
            "--pattern",
            name,
            "--dir",
            str(directory),
        )
        return directory / name

    def command(self, *args: str) -> str:
        return run("gh", "release", *args, "--repo", self.repo)
