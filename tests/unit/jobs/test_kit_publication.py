"""Standalone kit publication preserves the destination until validation succeeds."""

from dataclasses import replace
from pathlib import Path
from unittest import mock

import pytest
from pypdf import PdfReader

from ethernity.config import AppConfig
from ethernity.core.execution_control import (
    ExecutionControl,
    OperationCancelled,
    execution_session,
)
from ethernity.jobs.kit import service
from ethernity.jobs.kit.service import KitRequest, create_kit
from ethernity.jobs.shared import events
from ethernity.jobs.shared.issues import JobValidationError
from ethernity.qr.codec import QrConfig
from ethernity.render.backend_dispatch import render_frames_to_pdf
from ethernity.render.errors import RenderValidationError
from ethernity.render.types import RenderInputs, RenderResult

pytestmark = pytest.mark.slow

_CONFIG = AppConfig(
    design_name="sentinel", paper_size="A4", qr_config=QrConfig(), qr_chunk_size=1024
)
_UNREADABLE = replace(_CONFIG, qr_config=QrConfig(dark="#fefefe", light="white"))
_KIT_WITH_A_PROGRAM = b'<script>const p="' + b"A" * 4000 + b'";</script>'


@pytest.fixture(autouse=True)
def built_kit(monkeypatch: pytest.MonkeyPatch) -> mock.Mock:
    """Reads the built kit. It holds no program, so a test that makes the codes gives another."""

    load = mock.Mock(return_value=b"test bundle")
    monkeypatch.setattr(service, "_load_kit_bundle", load)
    monkeypatch.setattr(service, "load_app_config", mock.Mock(return_value=_CONFIG))
    return load


def _create_kit(path: Path, *, config: AppConfig = _CONFIG, save_html: bool = False):
    request = KitRequest(output_path=path, chunk_size=1200, save_html=save_html, may_replace=True)
    with (
        mock.patch.object(service, "load_app_config", return_value=config),
        mock.patch.object(
            service, "build_kit_qr_payloads", return_value=[b"shell", b"chunk-one", b"chunk-two"]
        ),
    ):
        return create_kit(request)


@pytest.fixture(scope="module")
def verified_kit(tmp_path_factory: pytest.TempPathFactory) -> tuple[bytes, RenderResult]:
    """Print and check the same small kit once for the file installation tests."""
    path = tmp_path_factory.mktemp("sample") / "kit.pdf"
    with mock.patch.object(service, "_load_kit_bundle", return_value=_KIT_WITH_A_PROGRAM):
        inputs, _ = service._kit_inputs(
            KitRequest(chunk_size=1200).count_key(), _CONFIG, path, service.build_kit_qr_payloads
        )
    result = render_frames_to_pdf(inputs)
    service.validate_rendered_pdf_document(inputs=inputs, result=result, document_label="sample")
    return path.read_bytes(), result


@pytest.fixture
def kit_to_save(
    tmp_path: Path, verified_kit: tuple[bytes, RenderResult], built_kit, monkeypatch
) -> KitRequest:
    """Give each race its own staged copy. The real permission checks and installs still run."""
    pdf, result = verified_kit
    built_kit.return_value = _KIT_WITH_A_PROGRAM

    def stage(inputs: RenderInputs) -> RenderResult:
        Path(inputs.output_path).write_bytes(pdf)
        return result

    def check_copy(*, inputs: RenderInputs, **_) -> None:
        assert Path(inputs.output_path).read_bytes() == pdf

    monkeypatch.setattr(service, "render_frames_to_pdf", stage)
    monkeypatch.setattr(service, "validate_rendered_pdf_document", check_copy)
    return KitRequest(output_path=tmp_path / "kit.pdf", chunk_size=1200, save_html=True)


@pytest.mark.parametrize("filename", ["kit.pdf", "kit.html"])
def test_a_file_cannot_be_replaced_without_consent(tmp_path: Path, filename: str) -> None:
    request = KitRequest(output_path=tmp_path / "kit.pdf", save_html=True)
    path = tmp_path / filename
    path.write_bytes(b"old")
    with pytest.raises(JobValidationError, match="There is now a file"):
        create_kit(request)
    assert path.read_bytes() == b"old"
    assert list(tmp_path.iterdir()) == [path]


def test_an_unchecked_copy_cannot_grant_overwrite_consent(tmp_path: Path) -> None:
    path = tmp_path / "kit.pdf"
    path.write_bytes(b"old")
    request = KitRequest(output_path=path).model_copy(update={"may_replace": "no"})
    with pytest.raises(ValueError, match="may_replace"):
        create_kit(request)
    assert path.read_bytes() == b"old"


def test_an_invalid_output_is_refused_before_any_files_are_created(tmp_path: Path) -> None:
    request = KitRequest(output_path=tmp_path / "new" / "kit.txt")
    with pytest.raises(JobValidationError, match="Use a .pdf file name"):
        create_kit(request)
    assert list(tmp_path.iterdir()) == []


def test_a_file_appearing_before_publication_is_not_replaced(
    tmp_path: Path, kit_to_save: KitRequest
) -> None:
    destination = kit_to_save.output_path

    def another_writer(event: events.Event) -> None:
        if event is events.Phase.SAVE:
            destination.write_bytes(b"arrived while printing")

    with (
        events.event_session(another_writer),
        pytest.raises(JobValidationError, match="There is now a file"),
    ):
        create_kit(kit_to_save)
    assert destination.read_bytes() == b"arrived while printing"
    assert list(tmp_path.iterdir()) == [destination]


@pytest.mark.parametrize(
    "save_html,competing_name", [(False, "kit.pdf"), (True, "kit.html"), (True, "kit.pdf")]
)
def test_a_file_appearing_at_installation_survives(
    tmp_path: Path,
    kit_to_save: KitRequest,
    monkeypatch: pytest.MonkeyPatch,
    save_html: bool,
    competing_name: str,
) -> None:
    kit_to_save.save_html = save_html
    pdf, html = tmp_path / "kit.pdf", tmp_path / "kit.html"
    competing = tmp_path / competing_name
    rename = service._rename_new

    def race(source: Path, destination: Path) -> bool:
        if destination == competing:
            if save_html and destination == pdf:
                assert html.read_bytes() == _KIT_WITH_A_PROGRAM
            with competing.open("xb") as file:
                file.write(b"other writer")
        return rename(source, destination)

    monkeypatch.setattr(service, "_rename_new", race)
    with pytest.raises(JobValidationError, match="There is now a file"):
        create_kit(kit_to_save)
    assert {path: path.read_bytes() for path in tmp_path.iterdir()} == {competing: b"other writer"}


def test_rollback_leaves_another_writers_html_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf, html = tmp_path / "kit.pdf", tmp_path / "kit.html"
    staged = tmp_path / "staging"
    staged.mkdir()
    new_html = staged / "kit.html"
    new_html.write_bytes(b"kit")
    (staged / "kit.pdf").write_bytes(b"pdf")
    rename = service._rename_new

    def race(source: Path, destination: Path) -> bool:
        if destination == pdf:
            other = tmp_path / "other.html"
            other.write_bytes(b"other writer")
            other.replace(html)
            raise PermissionError("busy")
        return rename(source, destination)

    monkeypatch.setattr(service, "_rename_new", race)
    with pytest.raises(PermissionError, match="busy"):
        service._publish_pair(staged / "kit.pdf", pdf, new_html, html, b"kit", may_replace=False)
    assert html.read_bytes() == b"other writer"
    assert not pdf.exists()


@pytest.mark.parametrize("changed_html", [False, True])
def test_exclusive_copy_rolls_back_if_another_writer_claims_the_pdf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, changed_html: bool
) -> None:
    pdf, html = tmp_path / "kit.pdf", tmp_path / "kit.html"
    staged_pdf, staged_html = tmp_path / "new.pdf", tmp_path / "new.html"
    staged_pdf.write_bytes(b"pdf")
    staged_html.write_bytes(b"kit")

    def unavailable(source: Path, destination: Path) -> bool:
        if destination == pdf:
            assert html.read_bytes() == b"kit"
            if changed_html:
                html.write_bytes(b"new")  # Same identity and size, different contents.
            pdf.write_bytes(b"other writer")
        return False

    monkeypatch.setattr(service, "_rename_new", unavailable)
    with pytest.raises(JobValidationError, match="There is now a file"):
        service._publish_pair(staged_pdf, pdf, staged_html, html, b"kit", may_replace=False)
    assert pdf.read_bytes() == b"other writer"
    if changed_html:
        assert html.read_bytes() == b"new"
    else:
        assert not html.exists()


def test_a_failed_exclusive_copy_removes_the_partial_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    staged, pdf = tmp_path / "new.pdf", tmp_path / "kit.pdf"
    staged.write_bytes(b"contents")

    def fail(reader, writer):
        writer.write(reader.read(2))
        raise OSError("disk full")

    monkeypatch.setattr(service, "_rename_new", lambda *_: False)
    monkeypatch.setattr(service.shutil, "copyfileobj", fail)
    with pytest.raises(OSError, match="disk full"):
        service._install(staged, pdf, may_replace=False)
    assert not pdf.exists()


def test_an_unknown_destination_is_refused_even_when_replacement_is_allowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "_look_at_file", lambda _: "unknown")
    with pytest.raises(JobValidationError, match="can't be opened"):
        create_kit(KitRequest(output_path=tmp_path / "kit.pdf", may_replace=True))
    assert list(tmp_path.iterdir()) == []


def test_a_kit_moved_away_after_saving_is_not_listed_as_an_available_document(
    tmp_path: Path, kit_to_save: KitRequest
) -> None:
    kit_to_save.may_replace = True
    kit_to_save.save_html = False
    move = Path.replace

    def save_then_move(path: Path, target: Path):
        move(path, target)
        target.rename(tmp_path / "moved.pdf")

    with mock.patch.object(Path, "replace", save_then_move):
        result = create_kit(kit_to_save)
    assert result.documents == ()
    assert result.output_paths == (kit_to_save.output_path,)
    assert (tmp_path / "moved.pdf").is_file()


@pytest.fixture
def older_kit(tmp_path: Path) -> tuple[Path, Path]:
    """The PDF and the web page of a kit that was saved before."""

    destination, html = tmp_path / "kit.pdf", tmp_path / "kit.html"
    destination.write_bytes(b"older PDF")
    html.write_bytes(b"older web page")
    return destination, html


def test_a_kit_that_can_not_be_drawn_leaves_the_old_one_and_nothing_else(tmp_path: Path) -> None:
    destination = tmp_path / "kit.pdf"
    destination.write_bytes(b"older PDF")

    def fail_after_write(inputs):
        Path(inputs.output_path).write_bytes(b"partial PDF")
        raise OSError("paint failed")

    with (
        mock.patch.object(service, "render_frames_to_pdf", fail_after_write),
        pytest.raises(OSError, match="paint failed"),
    ):
        _create_kit(destination)

    assert destination.read_bytes() == b"older PDF"
    assert set(tmp_path.iterdir()) == {destination}


def test_a_folder_appearing_at_the_html_path_is_left_in_place(
    tmp_path: Path, kit_to_save: KitRequest
) -> None:
    kit_to_save.may_replace = True
    html = tmp_path / "kit.html"

    def another_writer(event: events.Event) -> None:
        if event is events.Phase.SAVE:
            html.mkdir()

    with events.event_session(another_writer), pytest.raises(IsADirectoryError):
        create_kit(kit_to_save)
    assert list(tmp_path.iterdir()) == [html]
    assert html.is_dir()


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("busy", ["kit.pdf", "kit.html"])
def test_failed_publication_leaves_both_destinations_unchanged(
    tmp_path: Path,
    existing: bool,
    busy: str,
    monkeypatch: pytest.MonkeyPatch,
    kit_to_save: KitRequest,
) -> None:
    kit_to_save.may_replace = True
    pdf, html = tmp_path / "kit.pdf", tmp_path / "kit.html"
    before = {pdf: b"old PDF", html: b"old web page"} if existing else {}
    for path, data in before.items():
        path.write_bytes(data)
    publish = Path.replace

    def refuse_publication(path: Path, target: Path) -> Path:
        if path.parent != tmp_path and target.name == busy:
            raise PermissionError("file is busy")
        return publish(path, target)

    monkeypatch.setattr(Path, "replace", refuse_publication)
    with pytest.raises(PermissionError, match="file is busy"):
        create_kit(kit_to_save)
    assert {path: path.read_bytes() for path in tmp_path.iterdir()} == before


def test_a_validated_kit_replaces_the_older_pdf_and_web_page(
    tmp_path: Path, older_kit: tuple[Path, Path]
) -> None:
    destination, html = older_kit
    heard: list[events.Event] = []
    with events.event_session(heard.append):
        result = _create_kit(destination, save_html=True)
    pages = len(PdfReader(destination).pages)
    assert heard == [
        events.Phase.PREPARE,
        events.Phase.OUTPUT,
        events.Phase.RENDER,
        *(events.PageDrawn("kit", page, pages) for page in range(pages + 1)),
        events.Phase.VERIFY,
        *(events.PageChecked("kit", page, pages) for page in range(1, pages + 1)),
        events.Phase.SAVE,
    ]
    assert result.output_path == destination
    assert result.html_path == html
    assert result.output_paths == (destination, html)
    # Three codes, and the two startup codes once more.
    assert result.chunk_count == 5
    assert result.pages == pages > 1
    (document,) = result.documents
    assert document.path == destination and document.pages == result.pages
    assert html.read_bytes() == b"test bundle"
    assert set(tmp_path.iterdir()) == {destination, html}


@pytest.mark.parametrize("level", ("Q", "H"))
def test_high_correction_is_lowered_only_for_the_startup_codes(
    tmp_path: Path, built_kit: mock.Mock, level: str
) -> None:
    built_kit.return_value = _KIT_WITH_A_PROGRAM
    printed_with: list[str] = []

    def render(inputs):
        printed_with.extend(config.error for config in inputs.qr_configs)
        return render_frames_to_pdf(inputs)

    # Publication reads every code back from the PDF before it saves the file.
    config = replace(_CONFIG, qr_config=QrConfig(error=level))
    with (
        mock.patch.object(service, "load_app_config", return_value=config),
        mock.patch.object(service, "render_frames_to_pdf", render),
    ):
        result = create_kit(KitRequest(output_path=tmp_path / "kit.pdf", chunk_size=1200))
    assert result.chunk_count == len(printed_with) > 6
    assert printed_with[:2] == printed_with[-2:] == ["M", "M"]
    assert set(printed_with[2:-2]) == {level}


def test_a_kit_prints_spares_and_both_startup_codes_twice(
    tmp_path: Path, built_kit: mock.Mock
) -> None:
    built_kit.return_value = _KIT_WITH_A_PROGRAM
    seen = []

    def render(inputs):
        seen.append(inputs)
        return render_frames_to_pdf(inputs)

    with mock.patch.object(service, "render_frames_to_pdf", render):
        result = create_kit(KitRequest(output_path=tmp_path / "kit.pdf", chunk_size=1200))
    assert result.output_paths == (tmp_path / "kit.pdf",)
    assert len(result.documents) == 1
    assert result.documents[0].pages == len(PdfReader(result.output_path).pages)
    (inputs,) = seen
    codes = inputs.qr_payloads
    assert codes[:2] == codes[-2:]
    assert [(label.word, label.number) for label in inputs.code_labels] == [
        ("START", 1),
        ("START", 2),
        *(("PART", number) for number in range(3, len(codes) - 3)),
        ("SPARE", len(codes) - 3),
        ("SPARE", len(codes) - 2),
        ("START COPY", 1),
        ("START COPY", 2),
    ]
    assert {config.error for config in inputs.qr_configs[2:-2]} == {"L"}
    # No web page was asked for.
    assert set(tmp_path.iterdir()) == {tmp_path / "kit.pdf"}
    printed_text = " ".join(page.extract_text() for page in PdfReader(tmp_path / "kit.pdf").pages)
    for words in ("START 01", "PART 03", f"SPARE {len(codes) - 2:02d}", "START COPY 02"):
        assert words in printed_text


@pytest.mark.parametrize(("level", "size"), (("L", 2520), ("M", 2520), ("Q", 1994), ("H", 1852)))
def test_the_automatic_size_depends_on_the_correction(
    tmp_path: Path, level: str, size: int
) -> None:
    class Stop(Exception):
        pass

    def remember(_bundle, chunk_size, config):
        raise Stop(chunk_size, config.error)

    config = replace(_CONFIG, qr_config=QrConfig(error=level))
    with (
        mock.patch.object(service, "load_app_config", return_value=config),
        mock.patch.object(service, "build_kit_qr_payloads", remember),
        pytest.raises(Stop) as stopped,
    ):
        create_kit(KitRequest(output_path=tmp_path / "kit.pdf"))
    assert stopped.value.args == (size, "L" if level == "M" else level)


def test_cancelled_kit_preserves_existing_output_and_removes_staging(tmp_path: Path) -> None:
    destination = tmp_path / "kit.pdf"
    destination.write_bytes(b"original")
    control = ExecutionControl()

    def cancel_at_render(event: events.Event) -> None:
        if event is events.Phase.RENDER:
            control.request_cancel()

    with execution_session(control), events.event_session(cancel_at_render):
        with pytest.raises(OperationCancelled):
            _create_kit(destination)
    assert destination.read_bytes() == b"original"
    assert set(tmp_path.iterdir()) == {destination}


def test_a_kit_with_unreadable_codes_keeps_the_older_one_and_tells_no_checked_page(
    tmp_path: Path, older_kit: tuple[Path, Path]
) -> None:
    destination, html = older_kit
    heard: list[events.Event] = []

    with (
        events.event_session(heard.append),
        pytest.raises(RenderValidationError, match="no usable QR"),
    ):
        _create_kit(destination, config=_UNREADABLE, save_html=True)

    assert events.Phase.VERIFY in heard
    assert not any(isinstance(event, events.PageChecked) for event in heard)
    assert destination.read_bytes() == b"older PDF"
    assert html.read_bytes() == b"older web page"
    assert set(tmp_path.iterdir()) == {destination, html}


def test_a_kit_with_unreadable_codes_leaves_an_empty_folder_empty(tmp_path: Path) -> None:
    with pytest.raises(RenderValidationError, match="no usable QR"):
        _create_kit(tmp_path / "kit.pdf", config=_UNREADABLE, save_html=True)

    assert list(tmp_path.iterdir()) == []


def test_a_stop_while_a_kit_is_checked_keeps_the_old_one(tmp_path: Path) -> None:
    destination = tmp_path / "kit.pdf"
    destination.write_bytes(b"original")
    control = ExecutionControl()

    heard: list[events.Event] = []

    def stop_at_first_checked_page(event: events.Event) -> None:
        heard.append(event)
        if isinstance(event, events.PageChecked):
            assert event.kind == "kit" and event.current == 1
            assert control.request_cancel()

    with execution_session(control), events.event_session(stop_at_first_checked_page):
        with pytest.raises(OperationCancelled):
            _create_kit(destination)

    assert sum(isinstance(event, events.PageChecked) for event in heard) == 1
    assert events.Phase.SAVE not in heard
    assert destination.read_bytes() == b"original"
    assert set(tmp_path.iterdir()) == {destination}
