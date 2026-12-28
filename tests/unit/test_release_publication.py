"""Release failures and retries must never replace an existing public artifact."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from tooling.release import checksums, cli, github, inventory, precheck, smoke
from tooling.release.publish import highlights, publish

TAG = "v1.2.0"
SHA = "a" * 40


class FakeGitHub(github.GitHub):
    def __init__(self, *, exists=True, draft=True, prerelease=False, assets=None):
        super().__init__("example/repo")
        self.exists = exists
        self.draft = draft
        self.prerelease = prerelease
        self.assets = assets or {}
        self.sha = SHA
        self.commands = []
        self.omit_upload = False

    def tag_sha(self, tag):
        return self.sha

    def release(self, tag):
        if not self.exists:
            return None
        return {
            "draft": self.draft,
            "prerelease": self.prerelease,
            "assets": [{"name": name} for name in self.assets],
        }

    def download(self, tag, name, directory):
        path = directory / name
        path.write_bytes(self.assets[name])
        return path

    def command(self, *args):
        self.commands.append(args)
        if args[0] == "create":
            self.exists = True
        if args[0] == "upload" and not self.omit_upload:
            for value in args[2:]:
                path = Path(value)
                self.assets[path.name] = path.read_bytes()
        if args[0] == "edit":
            self.draft = "--draft=true" in args
            self.prerelease = "--prerelease=true" in args
        return ""


@pytest.fixture
def files(tmp_path):
    paths = [tmp_path / "archive.zip", tmp_path / "archive.zip.sigstore.json"]
    for path in paths:
        path.write_bytes(path.name.encode())
    return paths


def test_new_release_is_completed_before_publication(files):
    remote = FakeGitHub(exists=False)
    publish(remote, TAG, files, sha=SHA)
    assert [cmd[0] for cmd in remote.commands] == ["create", "upload", "edit"]
    assert remote.assets == {path.name: path.read_bytes() for path in files}
    assert not remote.draft
    # The highlights come before the notes that GitHub makes.
    create = remote.commands[0]
    assert "--generate-notes" in create
    assert create[create.index("--notes") + 1].startswith("## Highlights\n\n- **")


def test_a_release_without_highlights_has_only_the_notes_of_github(files):
    remote = FakeGitHub(exists=False)
    publish(remote, "v0.0.1", files, sha=SHA)
    assert "--notes" not in remote.commands[0]


def test_highlights_end_at_the_next_heading(tmp_path):
    (tmp_path / "1.0.0.md").write_text("# 1\n\n## Highlights\n\n- **A**: b\n\n## More\n\nc\n")
    (tmp_path / "1.0.1.md").write_text("# 1\n\n## More\n\nc\n")
    assert highlights("v1.0.0", tmp_path) == "## Highlights\n\n- **A**: b"
    assert highlights("v1.0.1", tmp_path) == highlights("v1.0.2", tmp_path) == ""


def test_partial_draft_uploads_only_missing_files(files):
    remote = FakeGitHub(assets={files[0].name: files[0].read_bytes()})
    publish(remote, TAG, files, sha=SHA, draft=True)
    assert remote.commands[0] == ("upload", TAG, str(files[1]))
    assert remote.draft


def test_complete_published_retry_has_no_mutations(files):
    remote = FakeGitHub(draft=False, assets={path.name: path.read_bytes() for path in files})
    publish(remote, TAG, files, sha=SHA)
    assert remote.commands == []


@pytest.mark.parametrize("draft", [True, False])
def test_mismatched_existing_bytes_are_never_replaced(files, draft):
    remote = FakeGitHub(draft=draft, assets={path.name: b"different" for path in files})
    with pytest.raises(ValueError, match="mismatched"):
        publish(remote, TAG, files, sha=SHA)
    assert remote.commands == []


@pytest.mark.parametrize("state", ["unexpected", "incomplete", "prerelease", "draft-request"])
def test_invalid_published_release_is_not_modified(files, state):
    assets = {path.name: path.read_bytes() for path in files}
    if state == "unexpected":
        assets["surprise"] = b"data"
    if state == "incomplete":
        assets.pop(files[1].name)
    remote = FakeGitHub(draft=False, prerelease=state == "prerelease", assets=assets)
    with pytest.raises(ValueError):
        publish(remote, TAG, files, sha=SHA, draft=state == "draft-request")
    assert remote.commands == []


def test_incomplete_upload_never_publishes(files):
    remote = FakeGitHub()
    remote.omit_upload = True
    with pytest.raises(ValueError, match="incomplete after upload"):
        publish(remote, TAG, files, sha=SHA)
    assert not any(command[0] == "edit" for command in remote.commands)


def test_tag_moving_during_upload_never_publishes(files):
    remote = FakeGitHub()

    def recheck():
        if remote.assets:
            remote.sha = "b" * 40

    # The recheck catches branch/tag changes before the final publish.
    def move_tag(tag, name, directory):
        remote.sha = "b" * 40
        return FakeGitHub.download(remote, tag, name, directory)

    remote.assets = {files[0].name: files[0].read_bytes()}
    remote.download = move_tag
    with pytest.raises(ValueError, match="tag .*changed"):
        publish(remote, TAG, files, sha=SHA, recheck=recheck)
    assert not any(command[0] == "edit" for command in remote.commands)


@pytest.mark.parametrize(
    "version,prerelease",
    [
        ("1.2.0rc1", True),
        ("1.3.0.dev1", True),
        ("1.2.0.post1", False),
    ],
)
def test_python_version_classification(version, prerelease):
    assert inventory.validate_tag(f"v{version}", version).is_prerelease is prerelease


@pytest.mark.parametrize(
    "tag,version",
    [
        pytest.param("v1.3.0", "1.2.0", id="another-version"),
        pytest.param("v1.2.0\nextra", "1.2.0\nextra", id="malformed"),
    ],
)
def test_release_tag_must_match_project_version(tag, version):
    with pytest.raises(ValueError, match="does not match project version"):
        inventory.validate_tag(tag, version)


def test_inventory_rejects_extra_missing_and_empty_files(tmp_path):
    names = inventory.release_files(TAG)
    assert len(names) == 16
    assert f"ethernity-{TAG}-windows-x64-setup.exe" in names
    assert f"ethernity-{TAG}-macos-arm64.dmg" in names
    for arch in ("x64", "arm64"):
        assert {f"ethernity-{TAG}-linux-{arch}.{kind}" for kind in ("deb", "rpm")} <= set(names)
    assert not any("macos-x64" in name for name in names)
    for name in names:
        (tmp_path / name).write_bytes(b"contents")
    assert len(inventory.validate_files(tmp_path, names)) == len(names)
    extra = tmp_path / f"ethernity-{TAG}-macos-x64.tar.gz"
    extra.write_bytes(b"contents")
    with pytest.raises(ValueError, match="mismatch"):
        inventory.validate_files(tmp_path, names)
    extra.unlink()
    (tmp_path / names[0]).write_bytes(b"")
    with pytest.raises(ValueError, match="empty"):
        inventory.validate_files(tmp_path, names)
    (tmp_path / names[0]).unlink()
    with pytest.raises(ValueError, match="mismatch"):
        inventory.validate_files(tmp_path, names)


def test_latest_exact_master_push_is_required():
    good = {
        "event": "push",
        "head_branch": "master",
        "head_sha": SHA,
        "status": "completed",
        "conclusion": "success",
        "run_number": 1,
    }
    assert precheck.ci_success([good], SHA)
    for field, value in [
        ("event", "pull_request"),
        ("head_branch", "dev"),
        ("head_sha", "other"),
        ("status", "in_progress"),
    ]:
        assert not precheck.ci_success([{**good, field: value}], SHA)
    with pytest.raises(ValueError, match="latest master CI failed"):
        precheck.ci_success([good, {**good, "run_number": 2, "conclusion": "failure"}], SHA)


@pytest.mark.parametrize(
    "stderr,absent",
    [
        ("gh: Not Found (HTTP 404)", True),
        ("HTTP 403 rate limit", False),
        ("connection failed", False),
    ],
)
def test_only_confirmed_not_found_can_create_a_release(monkeypatch, stderr, absent):
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess(a, 1, "", stderr)
    )
    monkeypatch.setattr(github, "run", lambda *args: "[[]]")
    remote = github.GitHub("example/repo")
    if absent:
        assert remote.release(TAG) is None
    else:
        with pytest.raises(RuntimeError):
            remote.release(TAG)


def github_with_releases(monkeypatch, releases):
    """Answer like GitHub: a lookup by tag never returns a draft."""

    def gh(args, **_options):
        assert args[:2] == ["gh", "api"]
        path = args[-1].removeprefix("repos/example/repo/releases")
        if path == "?per_page=100":
            return subprocess.CompletedProcess(args, 0, json.dumps([releases[:1], releases[1:]]))
        for release in releases:
            published = f"/tags/{release['tag_name']}" == path and not release["draft"]
            if published or path == f"/{release['id']}":
                return subprocess.CompletedProcess(args, 0, json.dumps(release), "")
        return subprocess.CompletedProcess(args, 1, "", "gh: Not Found (HTTP 404)")

    monkeypatch.setattr(subprocess, "run", gh)
    monkeypatch.setattr(github, "run", lambda *args: gh(list(args)).stdout)
    return github.GitHub("example/repo")


def test_drafts_are_found_although_the_tag_lookup_hides_them(monkeypatch):
    draft = {"id": 2, "tag_name": TAG, "draft": True, "assets": []}
    other = {"id": 1, "tag_name": "v1.1.0", "draft": True, "assets": []}
    assert github_with_releases(monkeypatch, [other, draft]).release(TAG) == draft
    assert github_with_releases(monkeypatch, [other]).release(TAG) is None


def test_published_release_wins_over_a_leftover_draft(monkeypatch):
    draft = {"id": 1, "tag_name": TAG, "draft": True, "assets": []}
    published = {"id": 2, "tag_name": TAG, "draft": False, "assets": []}
    assert github_with_releases(monkeypatch, [draft, published]).release(TAG) == published


def test_several_drafts_for_one_tag_are_rejected(monkeypatch):
    drafts = [{"id": index, "tag_name": TAG, "draft": True, "assets": []} for index in (1, 2)]
    with pytest.raises(ValueError, match="several draft"):
        github_with_releases(monkeypatch, drafts).release(TAG)


@pytest.mark.parametrize("lookups", [2, None])
def test_new_draft_may_appear_late_but_must_appear(monkeypatch, files, lookups):
    remote = FakeGitHub(exists=False)
    calls = []

    def late_release(tag):
        calls.append(tag)
        if lookups is None or len(calls) <= lookups:
            return None
        return FakeGitHub.release(remote, tag)

    monkeypatch.setattr(remote, "release", late_release)
    monkeypatch.setattr("time.sleep", lambda delay: None)
    if lookups is None:
        with pytest.raises(RuntimeError, match="did not appear"):
            publish(remote, TAG, files, sha=SHA)
        assert [command[0] for command in remote.commands] == ["create"]
    else:
        publish(remote, TAG, files, sha=SHA)
        assert not remote.draft


def test_linux_baseline_rejects_newer_native_library(monkeypatch, tmp_path):
    (tmp_path / "libexample.so").write_bytes(b"\x7fELFpayload")
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: "GLIBC_2.17 GLIBC_2.35")
    smoke.check_glibc(tmp_path)
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: "GLIBC_2.36")
    with pytest.raises(ValueError, match="newer than 2.35"):
        smoke.check_glibc(tmp_path)


def test_published_precheck_requires_complete_inventory():
    remote = FakeGitHub(
        draft=False, assets={name: b"data" for name in inventory.release_files(TAG)}
    )
    assert precheck.published_release(remote, TAG, draft=False, prerelease=False)
    remote.assets.pop(next(iter(remote.assets)))
    with pytest.raises(ValueError, match="asset set"):
        precheck.published_release(remote, TAG, draft=False, prerelease=False)


def test_signing_verifies_exact_workflow_identity_and_issuer(monkeypatch, tmp_path):
    workflow = "https://github.com/example/repo/.github/workflows/pyinstaller.yml@refs/tags/v1.2.0"
    commands = []
    monkeypatch.setattr(checksums, "run", lambda *args: commands.append(args))
    checksums.sign(tmp_path, workflow)
    signing, verification = commands
    assert signing[:3] == ("cosign", "sign-blob", "--yes")
    assert verification[:2] == ("cosign", "verify-blob")
    for command in commands:
        assert command[command.index("--bundle") + 1] == str(tmp_path / "SHA256SUMS.sigstore.json")
        assert command[-1] == str(tmp_path / "SHA256SUMS")
    assert verification[verification.index("--certificate-identity") + 1] == workflow
    assert (
        verification[verification.index("--certificate-oidc-issuer") + 1]
        == "https://token.actions.githubusercontent.com"
    )


@pytest.fixture
def release_directory(tmp_path):
    """Every file of a release, with the right checksums."""
    listed = [name for name in inventory.release_files(TAG) if not name.startswith("SHA256SUMS")]
    for name in listed:
        (tmp_path / name).write_bytes(name.encode())
    (tmp_path / inventory.SIGNATURE).write_bytes(b"signature")
    checksums.write(tmp_path, [tmp_path / name for name in listed])
    return tmp_path


@pytest.fixture
def published(monkeypatch, release_directory):
    remote = FakeGitHub(
        draft=False, assets={path.name: path.read_bytes() for path in release_directory.iterdir()}
    )
    monkeypatch.setenv("GITHUB_REPOSITORY", remote.repo)
    monkeypatch.setenv("RELEASE_COMMIT_SHA", SHA)
    monkeypatch.setattr(cli, "GitHub", lambda repo: remote)
    monkeypatch.setattr(cli, "check_master", lambda *args: None)
    monkeypatch.setattr(checksums, "run", lambda *args: "")
    return remote


def test_existing_release_retry_verifies_everything_before_success(monkeypatch, published):
    checked, commands = [], []
    monkeypatch.setattr(cli, "check_master", lambda tag, sha: checked.append((tag, sha)))
    monkeypatch.setattr(checksums, "run", lambda *args: commands.append(args))
    cli.verify_published(TAG)
    assert checked == [(TAG, SHA), (TAG, SHA)]
    (command,) = commands
    assert command[:2] == ("cosign", "verify-blob")
    assert Path(command[-1]).name == "SHA256SUMS"
    assert published.commands == []


def test_existing_release_signature_failure_aborts_retry(monkeypatch, published):
    def invalid_signature(*args):
        raise subprocess.CalledProcessError(1, args)

    monkeypatch.setattr(checksums, "run", invalid_signature)
    with pytest.raises(subprocess.CalledProcessError):
        cli.verify_published(TAG)


def test_the_signed_list_covers_every_file_of_a_release(published):
    released = dict(published.assets)
    names = [name for name in released if not name.startswith("SHA256SUMS")]
    refused = {}
    for name in names:
        published.assets = released | {name: b"replaced"}
        try:
            cli.verify_published(TAG)
        except ValueError as error:
            refused[name] = str(error)
    assert len(names) == 14
    assert refused == {name: f"checksum mismatch: {name}" for name in names}


def test_a_file_that_is_not_the_signed_one_is_not_published(monkeypatch, release_directory):
    monkeypatch.setenv("RELEASE_COMMIT_SHA", SHA)
    monkeypatch.setattr(cli, "publish", lambda *a, **kw: pytest.fail("published"))
    (release_directory / "install.sh").write_bytes(b"built again")
    with pytest.raises(ValueError, match="checksum mismatch: install.sh"):
        cli.publish_release(release_directory, TAG)
