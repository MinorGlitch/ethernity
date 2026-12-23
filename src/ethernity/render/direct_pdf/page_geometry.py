"""Portrait paper geometry for direct PDF renderers."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

from ethernity.page_sizes import PAPER_SIZES, PaperSize, resolve_paper_size
from ethernity.render.direct_pdf.types import PdfRect
from ethernity.render.types import RenderInputs

PAPER_DIMENSIONS_MM: Final[Mapping[str, tuple[float, float]]] = MappingProxyType(
    {name.lower(): (paper.width_mm, paper.height_mm) for name, paper in PAPER_SIZES.items()}
)


@dataclass(frozen=True)
class PageGeometry:
    """Resolved portrait page name and dimensions."""

    paper_size: str
    width_mm: float
    height_mm: float

    def __post_init__(self) -> None:
        if not self.paper_size.strip():
            raise ValueError("paper_size must be non-empty")
        for field_name, value in (("width_mm", self.width_mm), ("height_mm", self.height_mm)):
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"{field_name} must be finite and positive")
        if self.height_mm <= self.width_mm:
            raise ValueError("page geometry must use portrait orientation")

    @property
    def rect(self) -> PdfRect:
        return PdfRect(0.0, 0.0, self.width_mm, self.height_mm)

    @property
    def paper(self) -> PaperSize:
        return PaperSize(self.paper_size, self.paper_size, self.width_mm, self.height_mm)


def registered_paper_sizes() -> frozenset[str]:
    """Return normalized names for every registered physical paper size."""

    return frozenset(PAPER_DIMENSIONS_MM)


def page_geometry(paper_size: str) -> PageGeometry:
    """Resolve one registered paper name without requiring render inputs."""

    paper = resolve_paper_size(paper_size)
    return PageGeometry(
        paper_size=paper.name,
        width_mm=paper.width_mm,
        height_mm=paper.height_mm,
    )


def resolve_page_geometry(
    inputs: RenderInputs,
    *,
    supported_paper_sizes: frozenset[str] | None = None,
) -> PageGeometry:
    """Resolve supported portrait page dimensions from render inputs."""

    paper = inputs.page_size
    if paper is None:
        raise ValueError("render inputs must carry a page size")
    paper_size = paper.name.lower()
    if supported_paper_sizes is not None:
        supported = frozenset(name.strip().lower() for name in supported_paper_sizes)
        if paper_size not in supported:
            supported_label = ", ".join(sorted(name.upper() for name in supported))
            raise ValueError(f"direct PDF renderer supports paper sizes: {supported_label}")
    registered_dimensions = PAPER_DIMENSIONS_MM.get(paper_size)
    if registered_dimensions is not None and (
        not math.isclose(paper.width_mm, registered_dimensions[0], abs_tol=0.01)
        or not math.isclose(paper.height_mm, registered_dimensions[1], abs_tol=0.01)
    ):
        registered = page_geometry(paper_size)
        raise ValueError(
            f"typed dimensions for registered paper size {registered.paper_size} do not "
            f"match {registered.width_mm:.3f}x{registered.height_mm:.3f} mm"
        )
    return PageGeometry(
        paper_size=paper.name,
        width_mm=paper.width_mm,
        height_mm=paper.height_mm,
    )


__all__ = [
    "PAPER_DIMENSIONS_MM",
    "PageGeometry",
    "page_geometry",
    "registered_paper_sizes",
    "resolve_page_geometry",
]
