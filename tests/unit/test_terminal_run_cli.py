from __future__ import annotations

import subprocess
import sys
import webbrowser
from pathlib import Path

import pytest

import ethernity.main as root_entrypoint
from ethernity import desktop
from ethernity.app.desk.app import DeskApp
from ethernity.app.desk.first_setup import NO_SETUP_ENV
from ethernity.app.desk.update_check import NO_UPDATE_CHECK_ENV
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.core.app_paths import user_config_file_path
from ethernity.jobs.backup import service as backup_service
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.kit import service as kit_service
from ethernity.jobs.rebuild import service as rebuild_service
from ethernity.jobs.replace import service as replace_service
from ethernity.jobs.restore import service as restore_service
from ethernity.jobs.shared.backup_facts import BackupResult
from ethernity.jobs.shared.documents import CreatedDocument
from ethernity.main import main
from ethernity.run.commands.backup import _details
from tests.support.commands import asked_of_the_task, run_command


def test_root_help_points_to_new_terminal_app_and_runner(capsys) -> None:
    result = main(["--help"])

    captured = capsys.readouterr()
    assert result == 0
    assert "Launch the Ethernity terminal app" in captured.out
    assert "ethernity run backup" in captured.out
    assert "ethernity --web" in captured.out


def test_the_terminal_app_is_the_desk(monkeypatch) -> None:
    started = []
    monkeypatch.setattr(root_entrypoint.bootstrap, "run_app", started.append)
    assert main([]) == 0
    (app,) = started
    assert isinstance(app, DeskApp)


@pytest.mark.parametrize(
    ("switched_off", "expected"),
    [
        pytest.param(None, {"updates": True, "setup": True}, id="nothing-off"),
        pytest.param(NO_UPDATE_CHECK_ENV, {"updates": False, "setup": True}, id="updates-off"),
        pytest.param(NO_SETUP_ENV, {"updates": True, "setup": False}, id="setup-off"),
    ],
)
def test_the_app_looks_for_updates_and_offers_the_first_setup_unless_switched_off(
    monkeypatch, switched_off, expected
) -> None:
    started = []
    monkeypatch.setattr(
        root_entrypoint,
        "DeskApp",
        lambda *, updates, setup, terminal: started.append(
            {"updates": updates is not None, "setup": setup}
        ),
    )
    monkeypatch.setattr(root_entrypoint.bootstrap, "run_app", lambda _app: None)
    monkeypatch.delenv(NO_UPDATE_CHECK_ENV)
    monkeypatch.delenv(NO_SETUP_ENV)
    if switched_off is not None:
        monkeypatch.setenv(switched_off, "1")
    config = user_config_file_path()
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text('[page]\nsize = "A5"\n', encoding="utf-8")

    assert main([]) == 0

    assert started == [expected]
    # The option is in the file from the first start of the new version on.
    assert "[updates]" in config.read_text(encoding="utf-8")


def test_nothing_the_command_starts_loads_the_old_app() -> None:
    # Other tests load it, so only a fresh process can tell. The desktop app comes along here.
    script = (
        "import sys, ethernity.main, ethernity.desktop\n"
        "print(*sorted(name for name in sys.modules if name.startswith('ethernity.app.')))\n"
    )
    loaded = subprocess.run(
        [sys.executable, "-c", script], check=True, capture_output=True, text=True
    ).stdout.split()
    assert "ethernity.app.desk.app" in loaded
    shell = ("bootstrap", "browser", "desktop_session", "desktop_tray", "terminal_colours")
    shared = ("desk", "output_paths", "path_selection")
    kept = {f"ethernity.app.{name}" for name in (*shell, *shared)}
    assert [
        name for name in loaded if name not in kept and not name.startswith("ethernity.app.desk.")
    ] == []


@pytest.mark.parametrize(
    "name, expected", [("ethernity", "terminal"), ("ethernity-desktop", "desktop")]
)
def test_windows_packaged_entrypoints_use_windowless_workers(monkeypatch, tmp_path, name, expected):
    executable = tmp_path / f"{name}.exe"
    calls = []
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "executable", str(executable))
    monkeypatch.setattr(root_entrypoint.multiprocessing, "set_executable", calls.append)
    monkeypatch.setattr(root_entrypoint, "run_app", lambda: calls.append("terminal"))
    monkeypatch.setattr(desktop, "main", lambda: calls.append("desktop") or 0)
    assert main([]) == 0
    assert calls == [str(tmp_path / "ethernity-desktop.exe"), expected]


@pytest.mark.parametrize("error", [OSError("cannot bind socket"), webbrowser.Error("no browser")])
def test_desktop_reports_startup_failure_without_a_terminal(monkeypatch, tmp_path, error):
    messages = []
    monkeypatch.chdir(tmp_path)

    def fail():
        raise error

    monkeypatch.setattr(desktop, "run_desktop", fail)
    monkeypatch.setattr(desktop, "show_error", messages.append)
    assert desktop.main() == 1
    assert messages == [str(error)]


@pytest.mark.parametrize("args, open_browser", [(["--web"], True), (["--web", "--no-open"], False)])
def test_root_browser_mode(monkeypatch, args, open_browser) -> None:
    calls = []
    monkeypatch.setattr(root_entrypoint, "run_browser", lambda **options: calls.append(options))
    assert main(args) == 0
    assert calls == [{"open_browser": open_browser}]


def test_root_browser_mode_rejects_unknown_options() -> None:
    with pytest.raises(SystemExit) as error:
        main(["--web", "--host", "0.0.0.0"])
    assert error.value.code == 2


def test_root_browser_startup_failure_is_reported(monkeypatch, capsys) -> None:
    def fail(**options):
        raise OSError("cannot bind socket")

    monkeypatch.setattr(root_entrypoint, "run_browser", fail)
    assert main(["--web"]) == 1
    assert "Could not start browser mode: cannot bind socket" in capsys.readouterr().err


def test_root_version_prints_package_version(capsys, monkeypatch) -> None:
    monkeypatch.setattr(root_entrypoint, "get_ethernity_version", lambda: "9.8.7")

    result = main(["--version"])

    captured = capsys.readouterr()
    assert result == 0
    assert captured.out == "ethernity 9.8.7\n"


def test_root_rejects_old_top_level_commands(capsys) -> None:
    result = main(["backup"])

    captured = capsys.readouterr()
    assert result == 2
    assert "unknown command 'backup'" in captured.err


def test_run_backup_preview_lists_the_documents_without_writing(
    tmp_path: Path, monkeypatch
) -> None:
    folder = tmp_path / "work"
    folder.mkdir()
    monkeypatch.chdir(folder)
    result = run_command(
        [
            "backup",
            "--input",
            "secrets.txt",
            "--output-dir",
            "backup-out",
            "--preview",
        ]
    )

    assert "Files" in result.output
    assert "Documents to create" in result.output
    assert "3 shards" in result.output
    assert list(folder.iterdir()) == []


def test_run_shard_count_options_reject_values_above_shamir_limit() -> None:
    cases = (
        ["backup", "--recovery-count", "256"],
        ["add-files", "--recovery-count", "256"],
        ["replace-recovery-docs", "--recovery-count", "256"],
    )

    for args in cases:
        result = run_command(args, expect=2)

        assert "255" in result.output


@pytest.mark.parametrize(
    ("options", "refusal"),
    [
        (["--recovery-threshold", "4"], "recovery threshold cannot exceed shard count"),
        (
            ["--new-recovery-sheets", "--recovery-threshold", "4", "--recovery-count", "3"],
            "recovery threshold cannot exceed shard count",
        ),
        (["--design", "unknown", "--paper", "A4"], "unknown renderer design: unknown"),
    ],
)
def test_add_files_refuses_options_that_contradict_in_one_line(
    options: list[str], refusal: str
) -> None:
    result = run_command(
        ["add-files", "--scan", "pages", "--input", "new.txt", "--passphrase", "s3cret", *options],
        expect=1,
    )

    assert result.output == f"Error: {refusal}\n"


@pytest.fixture
def backup_requests(monkeypatch):
    calls = []

    def create_backup(request: BackupRequest) -> BackupResult:
        calls.append(request)
        return BackupResult(
            doc_id=b"D" * 8,
            qr_path=Path("backup-out/main.pdf"),
            recovery_path=Path("backup-out/guide.pdf"),
            shard_paths=(),
            signing_key_shard_paths=(),
            doc_hash=b"X" * 32,
        )

    monkeypatch.setattr(backup_service, "create_backup", create_backup)
    return calls


def test_run_backup_yes_executes_the_job(backup_requests) -> None:
    result = run_command(
        [
            "backup",
            "--input",
            "secrets.txt",
            "--output-dir",
            "backup-out",
            "--qr-chunk-size",
            "384",
            "--passphrase-words",
            "18",
            "--yes",
        ]
    )

    (request,) = backup_requests
    assert request.input_paths == [Path("secrets.txt")]
    assert request.qr_chunk_size == 384
    assert request.passphrase_words == 18
    assert "Backup documents created." in result.output
    assert str(Path("backup-out/main.pdf")) in result.output


@pytest.mark.parametrize("guide_pages", [3, None])
def test_backup_reports_page_totals_only_when_all_pdfs_were_counted(guide_pages) -> None:
    docs = (
        CreatedDocument(Path("backup-out/main.pdf"), "backup", 2),
        CreatedDocument(Path("backup-out/guide.pdf"), "guide", guide_pages),
    )
    fingerprint = b"X" * 32
    expected = [("Full fingerprint", fingerprint.hex())]
    if guide_pages is not None:
        expected.extend(
            [("Backup pages", "2"), ("Total printed pages", "5"), ("PDF documents", "2")]
        )
    assert _details(docs, fingerprint) == expected
    assert _details(docs, None) == expected[1:]


def test_run_backup_zero_recovery_count_disables_passphrase_shards(backup_requests) -> None:
    run_command(
        [
            "backup",
            "--input",
            "secrets.txt",
            "--recovery-count",
            "0",
            "--yes",
        ]
    )

    (request,) = backup_requests
    assert request.recovery_method == "single_phrase"
    assert request.shard_count == 0
    assert request.facts().recovery is None


def test_run_restore_yes_executes_the_job(monkeypatch) -> None:
    calls = []

    def restore(request: restore_service.RestoreRequest) -> restore_service.RestoreResult:
        calls.append(request)
        return restore_service.RestoreResult(
            output_paths=(Path("recovered/data.txt"),),
            trust_basis="matched_expected_head",
            signing_key_verified=True,
        )

    monkeypatch.setattr(restore_service, "restore", restore)
    result = run_command(
        [
            "restore",
            "--scan",
            "scans",
            "--auth-text",
            "auth.txt",
            "--passphrase",
            "secret",
            "--output",
            "recovered",
            "--yes",
        ]
    )

    assert len(calls) == 1
    assert calls[0].source_paths
    assert calls[0].auth_text_file == Path("auth.txt")
    assert calls[0].passphrase == "secret"
    assert "Files restored." in result.output
    assert "Verified against the trusted full fingerprint" in result.output
    assert str(Path("recovered/data.txt")) in result.output


def test_restore_preview_shows_unsigned_policy_and_signature_text() -> None:
    preview = run_command(
        [
            "restore",
            "--scan",
            "pages",
            "--auth-text",
            "auth.txt",
            "--allow-unsigned",
            "--passphrase",
            "secret",
            "--output",
            "restored",
            "--preview",
        ]
    )
    assert "Signature text: auth.txt" in preview.output
    assert "Unsigned legacy backups allowed" in preview.output


def test_run_add_files_keeps_print_and_recovery_choices(monkeypatch) -> None:
    _, request = asked_of_the_task(
        monkeypatch,
        "add_files",
        [
            "add-files",
            "--scan",
            "backup-out",
            "--output-dir",
            "update-out",
            "--allow-stale-head",
            "--input",
            "new-file.txt",
            "--passphrase",
            "secret",
            "--qr-chunk-size",
            "384",
            "--new-recovery-sheets",
            "--auth-text",
            "signature.txt",
            "--recovery-threshold",
            "3",
            "--recovery-count",
            "5",
            "--yes",
        ],
    )

    assert request.source_paths == [Path("backup-out")]
    assert request.output_dir == Path("update-out")
    assert request.allow_stale_head
    assert request.auth_text_file == Path("signature.txt")
    assert request.qr_chunk_size == 384
    assert request.create_recovery_sheets
    assert request.recovery_threshold == 3
    assert request.recovery_sheet_count == 5


def test_run_add_files_preserves_mixed_document_sources(monkeypatch) -> None:
    _, request = asked_of_the_task(
        monkeypatch,
        "add_files",
        [
            "add-files",
            "--scan",
            "renamed-root.pdf",
            "--scan",
            "scanned-update.png",
            "--recovery-text",
            "transcribed.txt",
            "--payloads-file",
            "payloads.txt",
            "--input",
            "new-file.txt",
            "--passphrase",
            "secret",
            "--output-dir",
            "update-out",
            "--expected-head",
            "ab" * 32,
            "--yes",
        ],
    )

    assert request.source_paths == [Path("renamed-root.pdf"), Path("scanned-update.png")]
    assert request.recovery_text_file == Path("transcribed.txt")
    assert request.payloads_file == Path("payloads.txt")


@pytest.mark.parametrize(
    ("preserved", "words"),
    [
        (True, "The signing key is preserved."),
        (False, "A new signing key was created."),
    ],
)
def test_run_rebuild_uses_the_print_settings_and_reports_the_signing_key(
    monkeypatch, preserved: bool, words: str
) -> None:
    calls = []

    def rebuild(request) -> BackupResult:
        calls.append(request)
        return BackupResult(
            doc_id=b"D" * 8,
            qr_path=Path("rebuilt/qr.pdf"),
            recovery_path=Path("rebuilt/recovery.pdf"),
            shard_paths=(),
            signing_key_shard_paths=(),
            signing_key_preserved=preserved,
            doc_hash=b"D" * 32,
        )

    monkeypatch.setattr(rebuild_service, "rebuild", rebuild)
    result = run_command(
        [
            "rebuild",
            "--backup-folder",
            "backup-out",
            "--allow-stale-head",
            "--passphrase",
            "secret",
            "--auth-payloads-file",
            "auth-payloads.json",
            "--qr-chunk-size",
            "384",
            "--paper",
            "LETTER",
            "--design",
            "forge",
            "--output-dir",
            "rebuilt",
            "--yes",
        ]
    )

    (request,) = calls
    assert request.output_dir == Path("rebuilt")
    assert request.auth_payloads_file == Path("auth-payloads.json")
    assert request.qr_chunk_size == 384
    assert request.paper_size == "LETTER"
    assert request.design == "forge"
    assert "Backup rebuilt." in result.output
    assert " ".join(result.output.split()).endswith(
        "Print every new PDF at 100% (actual size). "
        "Test recovery from scans of the new backup and shards before retiring the old documents. "
        "Keep the shards with the matching backup version. "
        f"The rebuilt backup uses the same passphrase. {words} "
        "Use Create backup when you need a new passphrase or signing key."
    )


def test_run_replace_recovery_docs_says_how_to_retire_the_old_set(monkeypatch) -> None:
    calls = []

    def replace(request):
        calls.append(request)
        return replace_service.ReplacementResult(
            doc_id=b"D" * 8,
            doc_hash=b"D" * 32,
            output_dir=request.output_dir,
            shard_paths=(request.output_dir / "sheet.pdf",),
            signing_key_shard_paths=(),
            signing_key_source="embedded signing seed",
        )

    monkeypatch.setattr(replace_service, "replace_recovery_docs", replace)
    result = run_command(
        [
            "replace-recovery-docs",
            "--scan",
            "scans",
            "--passphrase",
            "secret",
            "--output-dir",
            "replacement-docs",
            "--allow-stale-head",
            "--yes",
        ]
    )

    assert len(calls) == 1
    assert str(calls[0].output_dir) == "replacement-docs"
    assert calls[0].allow_stale_head
    assert "Replacement shards created." in result.output
    assert str(Path("replacement-docs/sheet.pdf")) in result.output
    words = " ".join(result.output.split())
    assert words.endswith(
        "Print every replacement shard at 100% (actual size). "
        "Test recovery with scans of the required number of matching replacement shards. "
        "Store the new shards before retiring the old set."
    )


def test_run_print_kit_yes_passes_the_request_and_prints_the_result(monkeypatch) -> None:
    calls = []

    def create_kit(request: kit_service.KitRequest) -> kit_service.KitResult:
        calls.append(request)
        return kit_service.KitResult(
            output_path=request.output_path, chunk_count=2, bytes_total=9, pages=1
        )

    monkeypatch.setattr(kit_service, "create_kit", create_kit)
    result = run_command(
        [
            "--quiet",
            "--config",
            DEFAULT_CONFIG_PATH,
            "print-kit",
            "--output",
            "kit.pdf",
            "--qr-chunk-size",
            "512",
            "--yes",
        ]
    )

    assert len(calls) == 1
    assert calls[0].config_path == DEFAULT_CONFIG_PATH
    assert str(calls[0].output_path) == "kit.pdf"
    assert calls[0].chunk_size == 512
    assert calls[0].may_replace
    words = " ".join(result.output.split())
    assert "Custom sizing can change page count" in words
    assert "Save PDF as" not in words
    assert "Offline recovery kit created with 2 QR codes from 9 bytes." in words
    assert words.endswith(
        "Print the PDF at 100% (actual size). "
        "Keep the latest backup fingerprint separately to check for missing updates."
    )


@pytest.mark.parametrize(
    ("command", "option"),
    [
        ("backup", "--json"),
        ("add-files", "--backup-folder"),
        ("restore", "--resource-intensive-compatibility-recovery"),
    ],
)
def test_a_command_refuses_an_option_that_was_removed(command: str, option: str) -> None:
    result = run_command([command, option], expect=2)

    assert f"No such option '{option}'" in result.output


def test_run_backup_requires_confirmation(monkeypatch) -> None:
    def unexpected_execute(_self):
        pytest.fail("Backup must not execute without --yes.")

    monkeypatch.setattr(backup_service, "create_backup", unexpected_execute)
    result = run_command(["backup", "--input", "secret.txt"], expect=1)

    assert "Use --preview to inspect the task or --yes to execute." in result.output
