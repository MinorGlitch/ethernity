"""What the desk asks of a recovery kit: its choices, its pages, its file and whether it can go."""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from importlib.resources import files
from pathlib import Path

import pytest
from click.testing import CliRunner
from pypdf import PdfReader

from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.core.execution_control import ExecutionControl, OperationCancelled, execution_session
from ethernity.page_sizes import paper_size_names
from ethernity.run.cli import cli
from ethernity.tasks.held_work import held_work
from ethernity.tasks.kit import (
    KIT_KINDS,
    ApprovedKit,
    KitCount,
    KitPlace,
    PrintKitTaskState,
    count_kit,
    kit_readiness,
    look_at_kit_place,
)
from ethernity.tasks.models import TaskIssue, TaskValidationError
from ethernity.tasks.saved_defaults import saved_default_values
from ethernity.tasks.settings import SettingsTaskState

DESIGNS = ("archive", "forge", "ledger", "maritime", "sentinel")


@pytest.fixture(autouse=True)
def _in_a_folder_of_its_own(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.chdir(tmp_path)
    yield


def _free(state: PrintKitTaskState) -> KitPlace:
    return KitPlace(path=state.destination, found="free")


def _counted(state: PrintKitTaskState, pages: int = 5) -> KitCount:
    return KitCount(key=state.count_key(), pages=pages)


# The choices


def test_both_kinds_say_what_they_are_for() -> None:
    assert [(kind.variant, kind.name) for kind in KIT_KINDS] == [
        ("lean", "Paste text"),
        ("scanner", "Paste text and scan QR codes"),
    ]
    assert all(kind.words.endswith(".") for kind in KIT_KINDS)


def test_the_density_is_automatic_until_the_user_lowers_it() -> None:
    state = PrintKitTaskState()
    (row,) = state.option_rows()
    assert (row.label, row.value, row.changed) == ("QR code density", "automatic", False)
    assert (row.can_go_down, row.can_go_up) == (True, False)

    assert state.step_option(row.key, -1) is None
    (row,) = state.option_rows()
    assert (row.value, row.changed, row.can_go_up) == ("1792 bytes", True, True)
    assert row.hint == "Test a scan of your own size"


def test_the_density_goes_down_to_512_bytes_and_back_to_automatic() -> None:
    state = PrintKitTaskState()
    while state.option_rows()[0].can_go_down:
        state.step_option("chunk_size", -1)
    assert state.chunk_size == 512
    assert state.step_option("chunk_size", -1) is not None
    while state.option_rows()[0].can_go_up:
        state.step_option("chunk_size", 1)
    assert state.chunk_size is None


def test_an_option_that_does_not_exist_can_not_be_stepped() -> None:
    assert PrintKitTaskState().step_option("base_dir", 1) is not None


def test_the_design_goes_round_and_back() -> None:
    state = PrintKitTaskState(design="sentinel")
    state.step_design(DESIGNS, 1)
    assert state.design == "archive"
    state.step_design(DESIGNS, -1)
    assert state.design == "sentinel"


def test_the_paper_goes_through_every_size_and_back() -> None:
    state = PrintKitTaskState()
    seen = []
    for _ in paper_size_names():
        state.next_paper()
        seen.append(state.paper_size)
    assert sorted(seen) == sorted(paper_size_names())


def test_naming_the_usual_file_in_full_is_not_a_changed_choice(tmp_path: Path) -> None:
    settings = SettingsTaskState()
    state = PrintKitTaskState(output_path=tmp_path / "recovery_kit_qr.pdf")
    assert held_work({"kit": state}, settings) == ()
    state.output_path = tmp_path / "other.pdf"
    assert held_work({"kit": state}, settings)[0].things == ("changed choices",)


# The place


def test_a_free_place_has_no_problem(tmp_path: Path) -> None:
    place = look_at_kit_place(PrintKitTaskState(output_path=Path("kit.pdf")))
    assert place == KitPlace(path=tmp_path / "kit.pdf", found="free")


def test_a_file_that_is_there_is_noticed(tmp_path: Path) -> None:
    (tmp_path / "kit.pdf").write_bytes(b"old")
    place = look_at_kit_place(PrintKitTaskState(output_path=Path("kit.pdf")))
    assert (place.found, place.problem) == ("taken", None)


@pytest.mark.skipif(sys.platform == "win32", reason="links need rights on Windows")
def test_a_link_that_leads_nowhere_counts_as_a_file(tmp_path: Path) -> None:
    (tmp_path / "kit.pdf").symlink_to(tmp_path / "gone.pdf")
    assert look_at_kit_place(PrintKitTaskState(output_path=Path("kit.pdf"))).found == "taken"


def test_a_folder_with_the_name_of_the_file_is_a_problem(tmp_path: Path) -> None:
    (tmp_path / "kit.pdf").mkdir()
    place = look_at_kit_place(PrintKitTaskState(output_path=Path("kit.pdf")))
    assert place.problem is not None
    assert place.problem.message == "Choose a PDF file, not a folder."


def test_a_name_that_is_no_pdf_is_a_problem() -> None:
    place = look_at_kit_place(PrintKitTaskState(output_path=Path("kit.txt")))
    assert place.problem is not None
    assert place.problem.message == "Use a .pdf file name."


def test_an_empty_name_and_a_file_in_place_of_the_folder_are_refused(tmp_path: Path) -> None:
    (tmp_path / "not-a-folder").write_text("occupied", encoding="utf-8")
    cases = (
        (Path(""), "KIT_OUTPUT_REQUIRED"),
        (tmp_path / "not-a-folder" / "kit.pdf", "KIT_OUTPUT_PARENT_INVALID"),
    )
    for output_path, code in cases:
        validation = PrintKitTaskState(output_path=output_path).validate_task()
        assert not validation.ready
        assert [issue.code for issue in validation.issues] == [code]
        assert validation.sections[0].status == "blocked"


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="needs folder rights")
def test_a_folder_that_can_not_be_written_to_is_a_problem(tmp_path: Path) -> None:
    folder = tmp_path / "locked"
    folder.mkdir()
    folder.chmod(0o500)
    place = look_at_kit_place(PrintKitTaskState(output_path=folder / "kit.pdf"))
    folder.chmod(0o700)
    assert place.problem is not None
    assert place.problem.message == "this folder is read-only"


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="needs folder rights")
def test_a_place_that_can_not_be_looked_at_is_a_problem(tmp_path: Path) -> None:
    folder = tmp_path / "closed"
    folder.mkdir()
    folder.chmod(0o000)
    place = look_at_kit_place(PrintKitTaskState(output_path=folder / "kit.pdf"))
    folder.chmod(0o700)
    assert place.found == "unknown"
    assert place.problem is not None


# Whether it can go on


def test_a_counted_kit_is_ready_with_its_pages() -> None:
    state = PrintKitTaskState()
    readiness = kit_readiness(state, _counted(state), _free(state))
    assert (readiness.words, readiness.kind, readiness.blocks) == ("1 PDF, 5 pages", "ready", False)


@pytest.mark.parametrize("change", ({"variant": "scanner"}, {"design": "forge"}))
def test_pages_of_another_kit_do_not_count(change: dict[str, str]) -> None:
    counted = _counted(PrintKitTaskState())
    state = PrintKitTaskState(**change)
    readiness = kit_readiness(state, counted, _free(state))
    assert (readiness.words, readiness.kind) == ("1 PDF, counting pages", "counting")


def test_a_place_with_a_problem_blocks_and_offers_another_one() -> None:
    state = PrintKitTaskState()
    issue = TaskIssue(code="SAVE_FOLDER_READ_ONLY", message="this folder is read-only")
    place = KitPlace(path=state.destination, found="free", problem=issue)
    readiness = kit_readiness(state, _counted(state), place)
    assert (readiness.words, readiness.blocks) == ("Can't save here", True)
    assert readiness.detail == "this folder is read-only"
    assert readiness.way_out is not None
    assert readiness.way_out.key == "change_folder"


def test_a_kit_that_can_not_be_counted_blocks_and_says_why() -> None:
    state = PrintKitTaskState()
    issue = TaskIssue(code="KIT_CODES_TOO_LARGE", message="Choose less.")
    count = KitCount(key=state.count_key(), problem=issue)
    readiness = kit_readiness(state, count, _free(state))
    assert (readiness.kind, readiness.blocks, readiness.detail) == ("wrong", True, "Choose less.")


# Counting


def test_the_pages_are_counted_without_leaving_a_file(tmp_path: Path) -> None:
    state = PrintKitTaskState(output_path=tmp_path / "new" / "kit.pdf")
    count = count_kit(state)
    assert count.key == state.count_key()
    assert count.pages is not None
    assert count.pages > 0
    assert list(tmp_path.iterdir()) == []


def test_both_kinds_can_be_counted_from_one_kit() -> None:
    state = PrintKitTaskState()
    count = count_kit(state, "scanner")
    assert count.key == state.count_key("scanner") != state.count_key()
    assert state.variant == "lean"


@pytest.mark.parametrize("level", ("Q", "H"))
def test_a_kit_with_high_qr_correction_is_counted(tmp_path: Path, level: str) -> None:
    settings = tmp_path / "config.toml"
    words = DEFAULT_CONFIG_PATH.read_text(encoding="utf-8")
    assert 'error = "M"' in words
    settings.write_text(words.replace('error = "M"', f'error = "{level}"'), encoding="utf-8")
    count = count_kit(PrintKitTaskState(config_path=settings))
    assert count.problem is None
    assert count.pages is not None
    assert count.pages > 0


def test_a_density_that_no_code_holds_is_named_as_the_reason() -> None:
    count = count_kit(PrintKitTaskState(chunk_size=3900))
    assert count.problem is not None
    assert "More options" in count.problem.message


def test_a_settings_file_that_can_not_be_used_is_named_as_the_reason(tmp_path: Path) -> None:
    broken = tmp_path / "config.toml"
    broken.write_text("[", encoding="utf-8")
    count = count_kit(PrintKitTaskState(config_path=broken))
    assert count.problem is not None
    assert count.problem.message == "Your settings file can't be used"


def test_counting_can_be_stopped() -> None:
    control = ExecutionControl()
    control.request_cancel()
    with execution_session(control), pytest.raises(OperationCancelled):
        count_kit(PrintKitTaskState())


# The approved kit


def test_an_approved_kit_is_made_and_names_its_pages(tmp_path: Path) -> None:
    state = PrintKitTaskState(output_path=Path("kit.pdf"))
    result = ApprovedKit.of(state, may_replace=False).execute()
    (document,) = result.documents
    assert document.path == tmp_path / "kit.pdf"
    assert document.pages == len(PdfReader(tmp_path / "kit.pdf").pages) == count_kit(state).pages


def test_an_approved_kit_never_replaces_a_file_nobody_was_asked_about(tmp_path: Path) -> None:
    approved = ApprovedKit.of(
        PrintKitTaskState(output_path=tmp_path / "kit.pdf"), may_replace=False
    )
    (tmp_path / "kit.pdf").write_bytes(b"from somebody else")
    with pytest.raises(TaskValidationError, match="There is now a file"):
        approved.execute()
    assert (tmp_path / "kit.pdf").read_bytes() == b"from somebody else"


def test_the_last_look_leaves_the_words_about_the_old_file_to_the_story(tmp_path: Path) -> None:
    (tmp_path / "kit.pdf").write_bytes(b"old")
    state = PrintKitTaskState(output_path=tmp_path / "kit.pdf", chunk_size=1024)
    codes = [warning.code for warning in ApprovedKit.of(state, may_replace=True).preview().warnings]
    assert codes == ["KIT_CUSTOM_QR_SIZING"]


# The kit as a web page


@pytest.mark.parametrize("variant", ("lean", "scanner"))
def test_the_kit_is_saved_as_a_web_page_next_to_the_pdf(tmp_path: Path, variant: str) -> None:
    state = PrintKitTaskState(
        output_path=tmp_path / "new" / "my.kit.pdf", variant=variant, save_html=True
    )
    assert ("HTML file", str(tmp_path / "new" / "my.kit.html")) in [
        (item.label, item.detail) for item in state.preview().items
    ]
    result = state.execute()
    pdf, html = result.output_paths
    assert (pdf.name, html.name) == ("my.kit.pdf", "my.kit.html")
    assert set((tmp_path / "new").iterdir()) == {pdf, html}
    name = "recovery_kit.bundle.html" if variant == "lean" else "recovery_kit.scanner.bundle.html"
    assert html.read_bytes() == files("ethernity.resources").joinpath("kit", name).read_bytes()
    assert any("HTML" in step for step in result.next_steps)


def test_no_web_page_is_saved_unless_it_was_asked_for(tmp_path: Path) -> None:
    result = PrintKitTaskState(output_path=tmp_path / "kit.pdf").execute()
    assert result.output_paths == (tmp_path / "kit.pdf",)
    assert list(tmp_path.iterdir()) == [tmp_path / "kit.pdf"]


def test_a_web_page_that_is_there_is_named_before_it_is_replaced(tmp_path: Path) -> None:
    (tmp_path / "kit.html").write_bytes(b"old")
    state = PrintKitTaskState(output_path=tmp_path / "kit.pdf")
    assert state.preview().warnings == ()
    state.save_html = True
    assert [warning.code for warning in state.preview().warnings] == ["KIT_HTML_EXISTS"]
    assert state.validate_task().ready


def test_a_folder_in_the_way_of_the_web_page_is_refused(tmp_path: Path) -> None:
    (tmp_path / "kit.html").mkdir()
    state = PrintKitTaskState(output_path=tmp_path / "kit.pdf")
    assert state.validate_task().ready
    state.save_html = True
    with pytest.raises(TaskValidationError, match="A folder is in the way"):
        state.execute()
    assert list(tmp_path.iterdir()) == [tmp_path / "kit.html"]


def test_an_empty_name_is_refused_in_words_also_with_a_web_page() -> None:
    state = PrintKitTaskState(output_path=Path(""), save_html=True)
    assert [issue.code for issue in state.validate_task().issues] == ["KIT_OUTPUT_REQUIRED"]
    assert state.preview().items[0].detail == "Choose a PDF file name."


def test_the_command_asks_for_the_web_page(tmp_path: Path) -> None:
    command = ["print-kit", "--output", "kit.pdf", "--preview"]
    assert "kit.html" not in CliRunner().invoke(cli, command).output
    result = CliRunner().invoke(cli, [*command, "--save-html"])
    assert result.exit_code == 0
    assert "kit.html" in result.output
    assert list(tmp_path.iterdir()) == []


def test_counting_the_pages_saves_no_web_page(tmp_path: Path) -> None:
    state = PrintKitTaskState(output_path=tmp_path / "kit.pdf", save_html=True)
    assert count_kit(state).pages is not None
    assert list(tmp_path.iterdir()) == []


def test_the_app_never_asks_for_a_web_page() -> None:
    # Its last look asks about the PDF only, so an HTML file would be replaced without a word.
    state = PrintKitTaskState()
    assert "save_html" not in {row.key for row in state.option_rows()}
    assert "save_html" not in saved_default_values(PrintKitTaskState, SettingsTaskState())
