"""Reuse immutable rendering inputs without skipping PDF validation."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from functools import cache, lru_cache
from pathlib import Path
from shutil import copyfile
from typing import Protocol

import pytest
from scripts.render_visual_baselines import VisualBaselineCase, build_sample_inputs

from ethernity.page_sizes import PaperSize, resolve_paper_size
from ethernity.render.backend_dispatch import render_frames_to_pdf
from ethernity.render.direct_pdf import document_inputs
from ethernity.render.types import RenderInputs, RenderResult


@dataclass(frozen=True)
class PrintedSample:
    """An unchanged sample document that tests share: they read it and never write to it."""

    inputs: RenderInputs
    result: RenderResult
    layout_path: Path

    @property
    def path(self) -> Path:
        return Path(self.inputs.output_path)

    def layout(self) -> dict:
        """Read the layout report that was written with the document."""
        return json.loads(self.layout_path.read_text(encoding="utf-8"))


class PrintedSamples(Protocol):
    """Give the sample of a design, a kind of document and a paper."""

    def __call__(
        self, design: str, kind: str, paper: str | PaperSize = "A4", /
    ) -> PrintedSample: ...


class SampleCopies(Protocol):
    """Give the inputs and the result of a sample whose PDF belongs to the caller."""

    def __call__(self, design: str, kind: str, /) -> tuple[RenderInputs, RenderResult]: ...


@pytest.fixture(scope="session")
def _qr_images():
    # The complete payload and frozen QrConfig form the cache key. Opt-in layout
    # tests still paint and decode each PDF; codec tests use the uncached function.
    cached = lru_cache(maxsize=256)(document_inputs.qr_image)
    yield cached
    cached.cache_clear()


@pytest.fixture
def reuse_qr_images(monkeypatch, _qr_images):
    monkeypatch.setattr(document_inputs, "qr_image", _qr_images)


@pytest.fixture(scope="session")
def printed_sample(tmp_path_factory, _qr_images) -> PrintedSamples:
    """Print the sample of a design, a kind and a paper once for all tests of a process."""
    root = tmp_path_factory.mktemp("printed-samples")

    @cache
    def render(design: str, kind: str, paper: PaperSize) -> PrintedSample:
        # Several papers have the name CUSTOM.
        name = f"{design}-{kind}-{paper.name}-{paper.width_mm:g}x{paper.height_mm:g}"
        case = VisualBaselineCase(design, kind, paper.name, paper)
        inputs = build_sample_inputs(case, root / f"{name}.pdf")
        layout_path = root / f"{name}.json"
        # A fixture of a module asks for samples before ``reuse_qr_images`` is active.
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(document_inputs, "qr_image", _qr_images)
            result = render_frames_to_pdf(replace(inputs, layout_debug_json_path=layout_path))
        # A test that prints over a shared document fails, and not the tests that read it later.
        Path(inputs.output_path).chmod(0o444)
        return PrintedSample(inputs, result, layout_path)

    def sample(design: str, kind: str, paper: str | PaperSize = "A4", /) -> PrintedSample:
        size = resolve_paper_size(paper) if isinstance(paper, str) else paper
        return render(design, kind, size)

    return sample


@pytest.fixture
def rendered_sample(tmp_path: Path, printed_sample: PrintedSamples) -> SampleCopies:
    """Give every caller a private PDF, including tests that deliberately damage it."""
    count = 0

    def copy(design: str, kind: str, /) -> tuple[RenderInputs, RenderResult]:
        nonlocal count
        shared = printed_sample(design, kind)
        path = tmp_path / f"{design}-{kind}-{count}.pdf"
        count += 1
        copyfile(shared.path, path)
        summary = shared.result.document_summary
        assert summary is not None
        copied_result = replace(
            shared.result, document_summary=replace(summary, output_path=str(path))
        )
        return replace(shared.inputs, output_path=path), copied_result

    return copy
