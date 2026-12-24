"""Measure the recovery facts of a page and say how far they move what lies below them."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from ethernity.render.direct_pdf.artwork import Artwork
from ethernity.render.direct_pdf.metadata import RecoveryFields
from ethernity.render.direct_pdf.page import PaintPlan
from ethernity.render.template import MetadataArtwork, PageArtwork


@dataclass(frozen=True)
class MetadataLayout:
    """Measured paint plans and vertical displacement in template coordinates."""

    plans: tuple[PaintPlan, ...]
    shift_y: float


def metadata_plans(
    painter: Artwork,
    spec: MetadataArtwork,
    fields: RecoveryFields,
    values: Mapping[str, str | int],
    prefix: str,
) -> MetadataLayout:
    """Place the content as the template lays it out; the edge it reaches gives the shift."""
    _, sy = painter.scale
    plans, rects = painter.place(
        PageArtwork(elements=spec.content), {**values, **fields.values()}, prefix=prefix
    )
    if spec.reference_top is not None:
        top = min((rect.y_mm for rect in rects.values()), default=spec.reference_top * sy)
        return MetadataLayout(tuple(plans), (top - spec.reference_top * sy) / sy)
    assert spec.reference_bottom is not None
    bottom = max((rect.bottom_mm for rect in rects.values()), default=0.0)
    bottom = max(bottom, spec.minimum_bottom * sy)
    return MetadataLayout(tuple(plans), (bottom - spec.reference_bottom * sy) / sy)
