from __future__ import annotations

import sys
import webbrowser
from pathlib import Path
from unittest.mock import patch

import pytest

import ethernity.main as root_entrypoint
from ethernity import desktop
from ethernity.app.desk.first_setup import NO_SETUP_ENV
from ethernity.app.desk.update_check import NO_UPDATE_CHECK_ENV
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.core.app_paths import user_config_file_path
from ethernity.jobs.backup import service as backup_service
from ethernity.jobs.kit import service as kit_service
from ethernity.jobs.shared.documents import CreatedDocument
from ethernity.main import main
from ethernity.run.commands.backup import _details
from tests.support.commands import capture_request, run_command


def test_root_help_points_to_new_terminal_app_and_runner(capsys) -> None:
    result = main(["--help"])

    captured = capsys.readouterr()
    assert result == 0
    assert "Launch the Ethernity terminal app" in captured.out
    assert "ethernity run backup" in captured.out
    assert "ethernity --web" in captured.out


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


def test_run_backup_preview_lists_the_documents_without_writing(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(
        backup_service, "create_backup", lambda _: pytest.fail("Preview reached execution")
    )
    monkeypatch.chdir(tmp_path)
    result = run_command(
        ["backup", "--input", "secrets.txt", "--output-dir", "backup-out", "--preview"]
    )

    assert "Error:" not in result.output
    assert "Files" in result.output
    assert "Documents to create" in result.output
    assert "3 shards" in result.output
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("command", ["backup", "add-files", "replace-recovery-docs"])
def test_run_shard_count_options_reject_values_above_shamir_limit(command) -> None:
    result = run_command([command, "--recovery-count", "256"], expect=2)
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


def test_restore_preview_shows_unsigned_policy_and_signature_text() -> None:
    preview = run_command(
        "restore --scan pages --auth-text auth.txt --allow-unsigned "
        "--passphrase secret --output restored --preview".split()
    )
    assert "Signature text: auth.txt" in preview.output
    assert "Unsigned legacy backups allowed" in preview.output


def test_run_add_files_keeps_mixed_sources_and_print_choices() -> None:
    args = (
        "add-files --scan renamed-root.pdf --scan scanned-update.png "
        "--recovery-text transcribed.txt --payloads-file payloads.txt "
        "--input new-file.txt --passphrase secret --output-dir update-out "
        "--auth-text signature.txt --qr-chunk-size 384 --new-recovery-sheets "
        "--recovery-threshold 3 --recovery-count 5 --yes"
    )
    _, request = capture_request(*args.split(), "--expected-head", "ab" * 32)

    assert request.expected_head_doc_hash == "ab" * 32
    assert request.inputs.passphrase == "secret"
    assert request.inputs.source_paths == [Path("renamed-root.pdf"), Path("scanned-update.png")]
    assert request.inputs.recovery_text_file == Path("transcribed.txt")
    assert request.inputs.payloads_file == Path("payloads.txt")

    assert request.inputs.auth_text_file == Path("signature.txt")
    assert request.output_dir == Path("update-out")
    assert request.qr_chunk_size == 384
    assert request.create_recovery_sheets
    assert (request.recovery_threshold, request.recovery_sheet_count) == (3, 5)


def test_run_rebuild_keeps_the_print_settings_and_auth_payloads() -> None:
    args = (
        "rebuild --backup-folder backup-out --allow-stale-head --passphrase secret "
        "--auth-payloads-file auth-payloads.json --qr-chunk-size 384 "
        "--paper LETTER --design forge --output-dir rebuilt --yes"
    )
    _, request = capture_request(*args.split())

    assert request.allow_stale_head
    assert request.inputs.passphrase == "secret"
    assert request.output_dir == Path("rebuilt")
    assert request.inputs.auth_payloads_file == Path("auth-payloads.json")
    assert request.qr_chunk_size == 384
    assert request.paper_size == "LETTER"
    assert request.design == "forge"


def test_run_print_kit_yes_passes_the_request_and_prints_the_result() -> None:
    kit = kit_service.KitResult(output_path=Path("kit.pdf"), chunk_count=2, bytes_total=9, pages=1)
    args = "print-kit --output kit.pdf --qr-chunk-size 512 --yes".split()
    with patch.object(kit_service, "create_kit", return_value=kit) as create:
        result = run_command(["--quiet", "--config", DEFAULT_CONFIG_PATH, *args])

    create.assert_called_once()
    (request,) = create.call_args.args
    assert request.config_path == DEFAULT_CONFIG_PATH
    assert request.output_path == kit.output_path
    assert request.chunk_size == 512
    assert request.may_replace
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
