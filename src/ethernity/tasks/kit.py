#!/usr/bin/env python3
# Copyright (C) 2026 Alex Stoyanov
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License along with this program.
# If not, see <https://www.gnu.org/licenses/>.

from __future__ import annotations

import os
import stat
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal, NoReturn

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from ethernity.config import AppConfig, apply_render_style, load_app_config
from ethernity.page_sizes import (
    DEFAULT_PAPER_SIZE_NAME,
    paper_size_display_name,
    paper_size_names,
)
from ethernity.render.backend_dispatch import plan_document_summary
from ethernity.render.types import RenderInputs
from ethernity.tasks.choices import CANNOT_STEP, ChoiceRow, ChoiceSteps
from ethernity.tasks.file_scan import absolute_path
from ethernity.tasks.file_summary import format_count
from ethernity.tasks.models import (
    CreatedDocument,
    PreviewItem,
    TaskExecutionResult,
    TaskIssue,
    TaskPreview,
    TaskSection,
    TaskSectionStatus,
    TaskValidation,
    TaskValidationError,
)
from ethernity.tasks.output_checks import (
    check_save_folder,
    existing_output_warning,
    selected_output_status,
)
from ethernity.tasks.page_layout import (
    KIT_RENDER_DOC_TYPES,
    ValidatedPaperSizeName,
    require_workflow_page_size,
)
from ethernity.tasks.readiness import Readiness, cannot_save
from ethernity.tasks.settings import SettingsTaskState
from ethernity.workflows.kit.service import (
    DEFAULT_KIT_CHUNK_SIZE,
    DEFAULT_KIT_OUTPUT,
    HIGHER_CORRECTION_CHUNK_SIZE,
    KitRequest,
    build_kit_qr_payloads,
    create_kit,
    kit_html_path,
    render_kit_qr_document,
)

KitVariant = Literal["lean", "scanner"]
KIT_VARIANT_LABELS: dict[KitVariant, str] = {
    "lean": "Paste text",
    "scanner": "Paste text + scan QR codes",
}

# Every one of these fits a code at any error correction.
_DENSITY_STEPS = range(512, HIGHER_CORRECTION_CHUNK_SIZE, 256)

# Changing the design or the paper needs the same codes again, and making them takes a second.
_codes = lru_cache(maxsize=4)(build_kit_qr_payloads)


@dataclass(frozen=True, slots=True)
class KitKind:
    """One of the two kits, and what it is for."""

    variant: KitVariant
    name: str
    words: str


KIT_KINDS = (
    KitKind("lean", "Paste text", "Type or paste what you read off the pages."),
    KitKind(
        "scanner",
        "Paste text and scan QR codes",
        "Reads the codes with a camera. Prints more pages.",
    ),
)


@dataclass(frozen=True, slots=True)
class KitCountKey:
    """Everything that decides how many pages a kit has."""

    variant: KitVariant
    design: str
    paper_size: str
    chunk_size: int | None
    config_path: Path | None


@dataclass(frozen=True, slots=True, kw_only=True)
class KitCount:
    """How many pages the kit of ``key`` has, or why nobody knows."""

    key: KitCountKey
    pages: int | None = None
    problem: TaskIssue | None = None


KitFileLook = Literal["free", "taken", "folder", "unknown"]


@dataclass(frozen=True, slots=True, kw_only=True)
class KitPlace:
    """What was at the place of the PDF at one moment, and why it can't be saved there."""

    path: Path
    found: KitFileLook
    problem: TaskIssue | None = None


class PrintKitTaskState(BaseModel):
    """Expert-facing state for printing an offline recovery kit."""

    model_config = ConfigDict(validate_assignment=True, extra="forbid", hide_input_in_errors=True)

    output_path: Path = Field(default_factory=lambda: Path(DEFAULT_KIT_OUTPUT))
    config_path: Path | None = None
    variant: KitVariant = "lean"
    paper_size: ValidatedPaperSizeName = DEFAULT_PAPER_SIZE_NAME
    design: str = "sentinel"
    chunk_size: int | None = None
    # Only the command offers this. The app asks before it replaces the PDF, and only the PDF.
    save_html: bool = False

    @model_validator(mode="after")
    def _validate_chunk_size(self) -> PrintKitTaskState:
        require_workflow_page_size(
            self.design,
            self.paper_size,
            candidate_doc_types=KIT_RENDER_DOC_TYPES,
        )
        if self.chunk_size is not None and self.chunk_size <= 0:
            raise ValueError("QR sizing value must be positive")
        return self

    @property
    def destination(self) -> Path:
        """The whole path of the PDF."""

        return absolute_path(self.output_path)

    @property
    def html_path(self) -> Path | None:
        """Where the kit is saved as a web page, when that was asked for."""

        return kit_html_path(self.output_path) if self.save_html else None

    def comparable_values(self, _settings: SettingsTaskState | None = None) -> dict[str, object]:
        """Return the fields so that the same file has the same value, however it was named."""

        values = {name: getattr(self, name) for name in type(self).model_fields}
        return {**values, "output_path": self.destination}

    def count_key(self, variant: KitVariant | None = None) -> KitCountKey:
        """Name what decides the pages of this kit, or of the other kind of it."""

        return KitCountKey(
            variant or self.variant, self.design, self.paper_size, self.chunk_size, self.config_path
        )

    def option_rows(self) -> tuple[ChoiceRow, ...]:
        """List the choices of "More options"."""

        steps = self._density_steps()
        own = self.chunk_size is not None
        return (
            ChoiceRow(
                key="chunk_size",
                label="QR code density",
                value=f"{self.chunk_size} bytes" if own else "automatic",
                hint="Test a scan of your own size" if own else "Less: more pages, coarser codes",
                changed=own,
                can_go_down=steps.can_go(-1),
                can_go_up=steps.can_go(1),
            ),
        )

    def step_option(self, key: str, step: int) -> TaskIssue | None:
        """Move an option to a value after (1) or before (-1) the one it has."""

        return self._density_steps().go(step) if key == "chunk_size" else CANNOT_STEP

    def _density_steps(self) -> ChoiceSteps:
        """Stop at the automatic density: more than that in one code is harder to scan."""

        def store(value: int) -> None:
            self.chunk_size = None if value == DEFAULT_KIT_CHUNK_SIZE else value

        return ChoiceSteps(
            (*_DENSITY_STEPS, DEFAULT_KIT_CHUNK_SIZE),
            self.chunk_size or DEFAULT_KIT_CHUNK_SIZE,
            store,
        )

    def step_design(self, designs: Sequence[str], step: int) -> None:
        """Take the next design (1) or the one before (-1) that prints a kit on this paper."""

        self.design = next(
            (
                name
                for name in _turned(designs, self.design, step)
                if _prints(name, self.paper_size)
            ),
            self.design,
        )

    def next_paper(self) -> None:
        """Take the next paper size that this design prints a kit on."""

        self.paper_size = next(
            (
                name
                for name in _turned(paper_size_names(), self.paper_size, 1)
                if _prints(self.design, name)
            ),
            self.paper_size,
        )

    def sections(self) -> tuple[TaskSection, ...]:
        return (
            TaskSection(
                key="output",
                title="Save PDF as",
                status=self._output_status(),
                summary=self._output_summary(),
            ),
            TaskSection(
                key="layout",
                title="Print setup",
                status="ready",
                summary=f"{paper_size_display_name(self.paper_size)}, {self.design.title()}",
            ),
            TaskSection(
                key="variant",
                title="Kit type",
                status="ready",
                summary=KIT_VARIANT_LABELS[self.variant],
            ),
            TaskSection(
                key="qr",
                title="QR sizing",
                status="warning" if self.chunk_size is not None else "optional",
                summary=self._qr_sizing_summary(),
            ),
        )

    def validate_task(self) -> TaskValidation:
        output_issue = self._output_issue()
        return TaskValidation(
            sections=self.sections(),
            issues=(output_issue,) if output_issue is not None else (),
        )

    def preview(self) -> TaskPreview:
        items = [
            PreviewItem(label="PDF file", detail=self._output_summary()),
            *self._html_items(),
            PreviewItem(label="Kit type", detail=KIT_VARIANT_LABELS[self.variant]),
            PreviewItem(label="QR sizing", detail=self._qr_sizing_summary()),
        ]
        warnings = (
            *self._output_warnings(),
            *self._qr_sizing_warnings(),
        )
        return TaskPreview(
            title="Offline recovery kit to create",
            items=tuple(items),
            warnings=warnings,
        )

    def execute(self) -> TaskExecutionResult:
        validation = self.validate_task()
        validation.require_ready("Recovery kit is not ready.")

        result = create_kit(
            KitRequest(
                output_path=self.output_path,
                config_path=self.config_path,
                paper_size=self.paper_size,
                design=self.design,
                variant=self.variant,
                chunk_size=self.chunk_size,
                save_html=self.save_html,
            )
        )
        saved_html = () if result.html_path is None else (result.html_path,)
        open_html = () if result.html_path is None else (_KEEP_THE_HTML,)
        return TaskExecutionResult(
            status="succeeded",
            message=(
                f"Offline recovery kit created with {format_count(result.chunk_count, 'QR code')} "
                f"from {format_count(result.bytes_total, 'byte')}."
            ),
            output_paths=(result.output_path, *saved_html),
            next_steps=(
                "Print the PDF at 100% (actual size).",
                *open_html,
                "Keep the latest backup fingerprint separately to check for missing updates.",
            ),
        )

    def _output_summary(self) -> str:
        issue = self._output_issue()
        if issue is not None:
            return issue.message
        if self.output_path.is_absolute():
            summary = str(self.output_path)
        elif self.output_path.parent == Path("."):
            summary = f"{self.output_path} (current folder)"
        else:
            summary = f"{self.output_path} (relative)"
        if self.output_path.exists():
            return f"Existing PDF: {summary}"
        return summary

    def _html_items(self) -> tuple[PreviewItem, ...]:
        # The problem of a place that can't be used is in the output section.
        if self._output_issue() is not None or self.html_path is None:
            return ()
        return (PreviewItem(label="HTML file", detail=str(self.html_path)),)

    def _output_status(self) -> TaskSectionStatus:
        if self._output_issue() is not None:
            return "blocked"
        status = selected_output_status(self.output_path)
        if status == "missing":
            return "ready"
        return status

    def _output_issue(self) -> TaskIssue | None:
        if not self.output_path.name:
            return TaskIssue(
                code="KIT_OUTPUT_REQUIRED",
                message="Choose a PDF file name.",
                section="output",
            )
        if self.output_path.exists() and self.output_path.is_dir():
            return TaskIssue(
                code="KIT_OUTPUT_IS_DIRECTORY",
                message="Choose a PDF file, not a folder.",
                section="output",
            )
        if self.output_path.suffix.lower() != ".pdf":
            return TaskIssue(
                code="KIT_OUTPUT_PDF_REQUIRED",
                message="Use a .pdf file name.",
                section="output",
            )
        parent = self.output_path.parent
        if parent.exists() and not parent.is_dir():
            return TaskIssue(
                code="KIT_OUTPUT_PARENT_INVALID",
                message="The PDF's parent path is not a folder.",
                section="output",
            )
        if self.html_path is not None and self.html_path.is_dir():
            return TaskIssue(
                code="KIT_HTML_IS_DIRECTORY",
                message=f"A folder is in the way of the HTML file: {self.html_path}",
                section="output",
            )
        return None

    def _output_warnings(self) -> tuple[TaskIssue, ...]:
        if self._output_issue() is not None:
            return ()
        return (
            *existing_output_warning(
                self.output_path,
                code="KIT_OUTPUT_EXISTS",
                target="pdf_file",
            ),
            *existing_output_warning(
                self.html_path,
                code="KIT_HTML_EXISTS",
                target="html_file",
            ),
        )

    def _qr_sizing_summary(self) -> str:
        if self.chunk_size is None:
            return "Automatic (recommended)"
        return f"{self.chunk_size} bytes per code"

    def _qr_sizing_warnings(self) -> tuple[TaskIssue, ...]:
        if self.chunk_size is None:
            return ()
        return (
            TaskIssue(
                code="KIT_CUSTOM_QR_SIZING",
                message="Custom sizing can change page count and make codes harder to scan.",
                severity="warning",
                section="qr",
            ),
        )


class ApprovedKit(PrintKitTaskState):
    """A kit as the user saw it in the last look. Only the app makes one.

    ``may_replace`` is whether the user was asked about a file that was there. Without that no file
    is replaced, also not one that appeared since. The commands ask in their own way.
    """

    may_replace: bool = False

    @classmethod
    def of(cls, state: PrintKitTaskState, *, may_replace: bool) -> ApprovedKit:
        values = {name: getattr(state, name) for name in PrintKitTaskState.model_fields}
        return cls.model_validate(
            {**values, "output_path": state.destination, "may_replace": may_replace}
        )

    def preview(self) -> TaskPreview:
        """Leave out that the file is there: the last look says it in its own words."""

        preview = super().preview()
        kept = tuple(issue for issue in preview.warnings if issue.code != "KIT_OUTPUT_EXISTS")
        return preview.model_copy(update={"warnings": kept})

    def execute(self) -> TaskExecutionResult:
        found = _look_at_file(self.output_path)
        if found == "unknown":
            raise TaskValidationError(_PLACE_UNKNOWN)
        if found == "taken" and not self.may_replace:
            raise TaskValidationError(_FILE_APPEARED)
        result = super().execute()
        return result.model_copy(update={"documents": _created_kit(self.output_path)})


def look_at_kit_place(state: PrintKitTaskState) -> KitPlace:
    """Look at the disk to tell what is where the PDF goes. Call it from a worker."""

    path = state.destination
    found = _look_at_file(path)
    if found == "unknown":
        return KitPlace(path=path, found=found, problem=_PLACE_UNKNOWN)
    try:
        problem = next(iter(state.validate_task().issues), None) or check_save_folder(path.parent)
    except OSError:
        problem = _PLACE_UNKNOWN
    if problem is not None and problem.severity != "error":
        problem = None
    return KitPlace(path=path, found=found, problem=problem)


def count_kit(state: PrintKitTaskState, variant: KitVariant | None = None) -> KitCount:
    """Count the pages of a kit, or of the other kind of it, by laying it out without drawing it.

    This takes about a second the first time: call it from a worker, with a copy of the state.
    """

    key = state.count_key(variant)
    try:
        config = load_app_config(key.config_path, paper_size=key.paper_size)
    except (OSError, RuntimeError, ValueError):
        return KitCount(key=key, problem=_SETTINGS_UNUSABLE)
    try:
        return KitCount(key=key, pages=_count_pages(apply_render_style(config, key.design), key))
    except ValueError:
        problem = _NOT_COUNTED if key.chunk_size is None else _CODES_TOO_LARGE
        return KitCount(key=key, problem=problem)
    except (OSError, RuntimeError):
        return KitCount(key=key, problem=_NOT_COUNTED)


def kit_readiness(
    state: PrintKitTaskState, count: KitCount | None, place: KitPlace | None
) -> Readiness:
    """Say whether a kit can be reviewed.

    ``count`` is left aside when it is of another kit. ``place`` is None until the disk was looked
    at.
    """

    if count is not None and count.key != state.count_key():
        count = None
    if count is not None and count.problem is not None:
        words = _SHORT_WORDS[count.problem.code]
        return Readiness(words, "wrong", blocks=True, detail=count.problem.message)
    if place is not None and place.problem is not None:
        return cannot_save(place.problem)
    if count is None or count.pages is None:
        return Readiness("1 PDF, counting pages", "counting", blocks=False)
    return Readiness(f"1 PDF, {format_count(count.pages, 'page')}", "ready", blocks=False)


class _Counted(Exception):
    """Ends the making of a kit once its pages are known, before anything is drawn."""

    def __init__(self, pages: int) -> None:
        super().__init__(pages)
        self.pages = pages


def _count_pages(config: AppConfig, key: KitCountKey) -> int:
    def stop_before_drawing(inputs: RenderInputs) -> NoReturn:
        raise _Counted(plan_document_summary(inputs).page_count)

    with TemporaryDirectory(prefix="ethernity-kit-pages-") as folder:
        try:
            render_kit_qr_document(
                output_path=Path(folder) / DEFAULT_KIT_OUTPUT,
                config=config,
                variant=key.variant,
                chunk_size=key.chunk_size,
                render_pdf=stop_before_drawing,
                payload_builder=_codes,
            )
        except _Counted as counted:
            return counted.pages
    raise ValueError("the kit was made without a layout")


def _look_at_file(path: Path) -> KitFileLook:
    """``Path.exists`` can't tell: from Python 3.14 on it also says no when the disk refuses."""

    try:
        mode = os.lstat(path).st_mode
    except (FileNotFoundError, NotADirectoryError):
        return "free"
    except (OSError, ValueError):
        return "unknown"
    is_folder = os.path.isdir(path) if stat.S_ISLNK(mode) else stat.S_ISDIR(mode)
    return "folder" if is_folder else "taken"


def _created_kit(path: Path) -> tuple[CreatedDocument, ...]:
    """Name the saved PDF, with its pages when it can be read. Nothing when it is gone."""

    if _look_at_file(path) == "free":
        return ()
    try:
        pages = len(PdfReader(path).pages)
    except (OSError, ValueError, PdfReadError):
        pages = None
    return (CreatedDocument(path=path, kind="kit", pages=pages),)


def _turned(names: Sequence[str], current: str, step: int) -> Sequence[str]:
    """The names after this one, or before it, and round again up to this one."""

    place = names.index(current) if current in names else 0
    return [names[(place + step * distance) % len(names)] for distance in range(1, len(names))]


def _prints(design: str, paper_size: str) -> bool:
    try:
        require_workflow_page_size(design, paper_size, candidate_doc_types=KIT_RENDER_DOC_TYPES)
    except ValueError:
        return False
    return True


_KEEP_THE_HTML = "Keep the HTML file too. It opens in a browser without scanning the pages."
_FILE_APPEARED = TaskIssue(
    code="KIT_FILE_APPEARED", message="There is now a file with this name.", section="output"
)
_PLACE_UNKNOWN = TaskIssue(
    code="KIT_PLACE_UNKNOWN", message="this folder can't be opened", section="output"
)
_SETTINGS_UNUSABLE = TaskIssue(
    code="SETTINGS_FILE_UNUSABLE", message="Your settings file can't be used", section="settings"
)
_CODES_TOO_LARGE = TaskIssue(
    code="KIT_CODES_TOO_LARGE",
    message="This density doesn't work with your settings. Change it in More options.",
    section="qr",
)
_NOT_COUNTED = TaskIssue(
    code="KIT_PAGES_NOT_COUNTED", message="The pages of this kit can't be counted", section="qr"
)
_SHORT_WORDS = {
    _SETTINGS_UNUSABLE.code: "Settings can't be read",
    _CODES_TOO_LARGE.code: "Check your options",
    _NOT_COUNTED.code: "Pages can't be counted",
}


__all__ = [
    "KIT_KINDS",
    "KIT_VARIANT_LABELS",
    "ApprovedKit",
    "KitCount",
    "KitCountKey",
    "KitFileLook",
    "KitKind",
    "KitPlace",
    "KitVariant",
    "PrintKitTaskState",
    "count_kit",
    "kit_readiness",
    "look_at_kit_place",
]
