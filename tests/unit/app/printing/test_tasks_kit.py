"""What the desk asks of a recovery kit: its choices, its pages, its file and whether it can go."""

from __future__ import annotations

import os
import sys
from importlib.resources import files
from pathlib import Path

import pytest
from click.testing import CliRunner
from pypdf import PdfReader

from ethernity.app.desk.execution.review import ReviewedTask
from ethernity.app.desk.held_work import held_work
from ethernity.app.desk.preferences import SettingsTaskState
from ethernity.app.desk.printing.choices import step_print_choice
from ethernity.app.desk.printing.page_plan import PagePlan
from ethernity.app.desk.screens import kit
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.core.execution_control import ExecutionControl, OperationCancelled, execution_session
from ethernity.jobs.defaults import saved_default_values
from ethernity.jobs.kit.service import (
    KitCount,
    KitPlace,
    KitRequest,
    KitVariant,
    check_kit,
    count_kit,
    create_kit,
    look_at_kit_place,
)
from ethernity.jobs.shared.issues import JobIssue, JobValidationError
from ethernity.page_sizes import paper_size_names
from ethernity.run.cli import cli

SETTINGS = SettingsTaskState(
    options={"render_styles": ("archive", "forge", "ledger", "maritime", "sentinel")}
)


@pytest.fixture(autouse=True)
def _in_a_folder_of_its_own(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)


def _free(state: KitRequest) -> KitPlace:
    return KitPlace(path=state.destination, found="free")


def _counted(state: KitRequest, pages: int = 5) -> KitCount:
    return KitCount(key=state.count_key(), pages=pages)


# The choices


def test_both_kinds_say_what_they_are_for() -> None:
    assert [(kind.variant, kind.name) for kind in kit.KIT_KINDS] == [
        ("lean", "Paste text"),
        ("scanner", "Paste text and scan QR codes"),
    ]
    assert all(kind.words.endswith(".") for kind in kit.KIT_KINDS)


def test_density_steps_from_automatic_to_the_minimum_and_back() -> None:
    state = KitRequest()
    (row,) = kit.option_rows(state)
    assert (row.label, row.value, row.changed) == ("QR code density", "automatic", False)
    assert (row.can_go_down, row.can_go_up) == (True, False)

    assert kit.step_option(state, row.key, -1) is None
    (row,) = kit.option_rows(state)
    assert (row.value, row.changed, row.can_go_up) == ("1792 bytes", True, True)
    assert row.hint == "Test a scan of your own size"

    while kit.option_rows(state)[0].can_go_down:
        kit.step_option(state, "chunk_size", -1)
    assert state.chunk_size == 512
    assert kit.step_option(state, "chunk_size", -1) is not None
    while kit.option_rows(state)[0].can_go_up:
        kit.step_option(state, "chunk_size", 1)
    assert state.chunk_size is None


def test_an_option_that_does_not_exist_can_not_be_stepped() -> None:
    assert kit.step_option(KitRequest(), "base_dir", 1) is not None


def test_the_design_goes_round_and_back() -> None:
    state = KitRequest(design="sentinel")
    step_print_choice(state, SETTINGS, "design", 1)
    assert state.design == "archive"
    step_print_choice(state, SETTINGS, "design", -1)
    assert state.design == "sentinel"


def test_the_paper_goes_through_every_size_and_back() -> None:
    state = KitRequest()
    seen = []
    for _ in paper_size_names():
        step_print_choice(state, SETTINGS, "paper_size", 1)
        seen.append(state.paper_size)
    assert sorted(seen) == sorted(paper_size_names())


def test_naming_the_usual_file_in_full_is_not_a_changed_choice(tmp_path: Path) -> None:
    settings = SettingsTaskState()
    state = KitRequest(output_path=tmp_path / "recovery_kit_qr.pdf")
    assert held_work({"kit": state}, settings) == ()
    state.output_path = tmp_path / "other.pdf"
    assert held_work({"kit": state}, settings)[0].things == ("changed choices",)


# The place


def test_approval_of_a_free_place_never_allows_replacing_a_later_file(tmp_path: Path) -> None:
    output = tmp_path / "kit.pdf"
    state = KitRequest(output_path=Path("kit.pdf"))
    assert look_at_kit_place(state) == KitPlace(path=output, found="free")

    output.write_bytes(b"from somebody else")
    place = look_at_kit_place(state)
    assert (place.found, place.problem) == ("taken", None)
    with pytest.raises(JobValidationError, match="There is now a file"):
        create_kit(state)
    assert output.read_bytes() == b"from somebody else"


@pytest.mark.skipif(sys.platform == "win32", reason="links need rights on Windows")
def test_a_link_that_leads_nowhere_counts_as_a_file(tmp_path: Path) -> None:
    (tmp_path / "kit.pdf").symlink_to(tmp_path / "gone.pdf")
    assert look_at_kit_place(KitRequest(output_path=Path("kit.pdf"))).found == "taken"


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("kit.pdf", "Choose a PDF file, not a folder."),
        ("kit.txt", "Use a .pdf file name."),
    ],
)
def test_invalid_pdf_destination(tmp_path: Path, name: str, message: str) -> None:
    (tmp_path / "kit.pdf").mkdir()
    place = look_at_kit_place(KitRequest(output_path=Path(name)))
    assert place.problem is not None
    assert place.problem.message == message


def test_an_empty_name_and_a_file_in_place_of_the_folder_are_refused(tmp_path: Path) -> None:
    (tmp_path / "not-a-folder").write_text("occupied", encoding="utf-8")
    with_a_web_page = KitRequest(output_path=Path(""), save_html=True)
    cases = (
        (KitRequest(output_path=Path("")), "KIT_OUTPUT_REQUIRED"),
        (with_a_web_page, "KIT_OUTPUT_REQUIRED"),
        (
            KitRequest(output_path=tmp_path / "not-a-folder" / "kit.pdf"),
            "KIT_OUTPUT_PARENT_INVALID",
        ),
    )
    for state, code in cases:
        issue = check_kit(state)
        assert issue is not None and issue.code == code, state
        with pytest.raises(JobValidationError, match=issue.message):
            create_kit(state)


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="needs folder rights")
@pytest.mark.parametrize("permissions", [0o500, 0o000], ids=["read-only", "inaccessible"])
def test_a_folder_with_insufficient_permissions(tmp_path: Path, permissions: int) -> None:
    folder = tmp_path / "locked"
    folder.mkdir()
    folder.chmod(permissions)
    try:
        place = look_at_kit_place(KitRequest(output_path=folder / "kit.pdf"))
    finally:
        folder.chmod(0o700)
    assert place.problem is not None
    if permissions:
        assert place.problem.message == "this folder is read-only"
    else:
        assert place.found == "unknown"


# Whether it can go on


@pytest.mark.parametrize("change", ({"variant": "scanner"}, {"design": "forge"}))
def test_pages_of_another_kit_do_not_count(change: dict[str, str]) -> None:
    counted = _counted(KitRequest())
    state = KitRequest(**change)
    readiness = kit.kit_readiness(state, counted, _free(state))
    assert (readiness.words, readiness.kind) == ("1 PDF, counting pages", "counting")


def test_a_place_with_a_problem_blocks_and_offers_another_one() -> None:
    state = KitRequest()
    issue = JobIssue(code="SAVE_FOLDER_READ_ONLY", message="this folder is read-only")
    place = KitPlace(path=state.destination, found="free", problem=issue)
    readiness = kit.kit_readiness(state, _counted(state), place)
    assert (readiness.words, readiness.blocks) == ("Can't save here", True)
    assert readiness.detail == "this folder is read-only"
    assert readiness.way_out is not None
    assert readiness.way_out.key == "change_folder"


def test_a_counting_error_blocks_until_the_count_succeeds() -> None:
    state = KitRequest()
    issue = JobIssue(code="KIT_CODES_TOO_LARGE", message="Choose less.")
    count = KitCount(key=state.count_key(), problem=issue)
    readiness = kit.kit_readiness(state, count, _free(state))
    assert (readiness.kind, readiness.blocks, readiness.detail) == ("wrong", True, "Choose less.")
    ready = kit.kit_readiness(state, _counted(state), _free(state))
    assert (ready.words, ready.kind, ready.blocks) == ("1 PDF, 5 pages", "ready", False)


# Counting


@pytest.mark.slow
@pytest.mark.parametrize("level", ("Q", "H"))
def test_a_kit_with_high_qr_correction_is_counted(tmp_path: Path, level: str) -> None:
    settings = tmp_path / "config.toml"
    words = DEFAULT_CONFIG_PATH.read_text(encoding="utf-8")
    assert 'error = "M"' in words
    settings.write_text(words.replace('error = "M"', f'error = "{level}"'), encoding="utf-8")
    count = count_kit(KitRequest(config_path=settings))
    assert count.problem is None
    assert count.pages is not None
    assert count.pages > 0


def test_a_density_that_no_code_holds_is_named_as_the_reason() -> None:
    count = count_kit(KitRequest(chunk_size=8000))
    assert count.problem is not None
    assert "More options" in count.problem.message


def test_a_settings_file_that_can_not_be_used_is_named_as_the_reason(tmp_path: Path) -> None:
    broken = tmp_path / "config.toml"
    broken.write_text("[", encoding="utf-8")
    count = count_kit(KitRequest(config_path=broken))
    assert count.problem is not None
    assert count.problem.message == "Your settings file can't be used"


def test_counting_can_be_stopped() -> None:
    control = ExecutionControl()
    control.request_cancel()
    with execution_session(control), pytest.raises(OperationCancelled):
        count_kit(KitRequest())


# The approved kit


def test_the_last_look_leaves_the_words_about_the_old_file_to_the_story(tmp_path: Path) -> None:
    (tmp_path / "kit.pdf").write_bytes(b"old")
    state = KitRequest(
        output_path=Path("kit.pdf"), chunk_size=1024, config_path=DEFAULT_CONFIG_PATH
    )
    place = look_at_kit_place(state)
    job = kit.kit_job(state, PagePlan(documents=(), exact=True), place, tmp_path)
    assert isinstance(job.state, KitRequest) and job.state.may_replace
    assert job.state.output_path == tmp_path / "kit.pdf"
    assert not state.may_replace
    reviewed = ReviewedTask.capture(job.state)
    codes = [warning.code for warning in reviewed.issues if warning.code not in job.told]
    assert codes == ["KIT_CUSTOM_QR_SIZING"]


# The kit as a web page


@pytest.mark.slow
@pytest.mark.parametrize(
    ("variant", "save_html"), [("lean", False), ("lean", True), ("scanner", True)]
)
def test_counted_kit_matches_the_files_created(
    tmp_path: Path, variant: KitVariant, save_html: bool
) -> None:
    pdf = tmp_path / "new" / "my.kit.pdf"
    state = KitRequest(output_path=pdf, save_html=save_html)
    count = count_kit(state, variant)
    assert count.problem is None
    assert count.pages is not None and count.pages > 0
    assert count.key.variant == variant
    assert state.variant == "lean"
    assert list(tmp_path.iterdir()) == []

    state.variant = variant
    assert count.key == state.count_key()

    result = create_kit(state)
    assert result.documents[0].path == pdf
    assert result.documents[0].pages == len(PdfReader(pdf).pages) == count.pages
    assert set(pdf.parent.iterdir()) == set(result.output_paths)
    if not save_html:
        assert result.output_paths == (pdf,)
        assert len(result.documents) == 1
        return

    html = pdf.with_suffix(".html")
    assert result.output_paths == (pdf, html)
    assert state.html_path == html
    name = "recovery_kit.bundle.html" if variant == "lean" else "recovery_kit.scanner.bundle.html"
    assert html.read_bytes() == files("ethernity.resources").joinpath("kit", name).read_bytes()


def test_a_web_page_that_is_there_is_named_before_it_is_replaced(tmp_path: Path) -> None:
    (tmp_path / "kit.html").write_bytes(b"old")
    state = KitRequest(output_path=tmp_path / "kit.pdf")
    assert state.output_warnings(check_kit(state)) == ()
    state.save_html = True
    assert [warning.code for warning in state.output_warnings(check_kit(state))] == [
        "KIT_HTML_EXISTS"
    ]
    assert check_kit(state) is None


def test_a_folder_in_the_way_of_the_web_page_is_refused(tmp_path: Path) -> None:
    (tmp_path / "kit.html").mkdir()
    state = KitRequest(output_path=tmp_path / "kit.pdf")
    assert check_kit(state) is None
    state.save_html = True
    with pytest.raises(JobValidationError, match="A folder is in the way"):
        create_kit(state)
    assert list(tmp_path.iterdir()) == [tmp_path / "kit.html"]


def test_the_command_asks_for_the_web_page(tmp_path: Path) -> None:
    command = ["print-kit", "--output", "kit.pdf", "--preview"]
    assert "kit.html" not in CliRunner().invoke(cli, command).output
    result = CliRunner().invoke(cli, [*command, "--save-html"])
    assert result.exit_code == 0
    assert "kit.html" in result.output
    assert list(tmp_path.iterdir()) == []


def test_the_app_never_asks_for_a_web_page() -> None:
    # Its last look asks about the PDF only, so an HTML file would be replaced without a word.
    state = KitRequest()
    assert "save_html" not in {row.key for row in kit.option_rows(state)}
    assert "save_html" not in saved_default_values(KitRequest, {}, None)
