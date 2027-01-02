"""A document of QR codes: how many codes each of its pages holds, and where they stand."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from ethernity.page_sizes import PaperSize
from ethernity.qr.codec import QrConfig
from ethernity.render.direct_pdf import document_inputs
from ethernity.render.direct_pdf.artwork import Artwork, CodesPlace, document_values
from ethernity.render.direct_pdf.page import PaintPlan
from ethernity.render.direct_pdf.responsive_layout import NoRoomForGrid
from ethernity.render.direct_pdf.types import PdfRect
from ethernity.render.template import DocumentArtwork
from ethernity.render.types import RenderInputs


@dataclass(frozen=True)
class QrPages:
    """The pages a document has for its QR codes: the first one, and each one after it.

    ``trailing`` pages follow the codes and show none. This is what the renderer cuts a
    document into pages with, so a count taken from it is the count that is printed.
    """

    first: CodesPlace
    later: CodesPlace
    trailing: int = 0

    def split(self, codes: int) -> tuple[int, ...]:
        """Return how many codes each page shows, page after page."""
        counts: list[int] = []
        left = codes
        while left > 0:
            place = self.later if counts else self.first
            counts.append(min(left, place.capacity))
            left -= counts[-1]
        return tuple(counts)

    def page_count(self, codes: int) -> int:
        """Return how many pages a document with this many codes has."""
        return len(self.split(codes)) + self.trailing

    def squares(self, page_number: int, codes: int) -> tuple[PdfRect, ...]:
        """Return where each code of a page is printed; pages are counted from one.

        ``codes`` is how many the whole document has. A page after the codes shows none.
        """
        counts = self.split(codes)
        if not 1 <= page_number <= len(counts):
            return ()
        place = self.first if page_number == 1 else self.later
        return place.codes(counts[page_number - 1])


def page_name(design: str, doc_type: str, paper: PaperSize) -> str:
    """Name a design, a document and a paper, for the refusal of a page."""
    return (
        f"design {design!r}, document {doc_type!r},"
        f" paper {paper.name} ({paper.width_mm:g} x {paper.height_mm:g} mm)"
    )


def qr_pages(
    painter: Artwork,
    document: DocumentArtwork,
    values: Mapping[str, str | int],
    *,
    where: str,
) -> QrPages:
    """Measure the room the first page and a later page have for QR codes.

    ``where`` names the design, document and paper in the refusal of a page that does not
    hold one code at the smallest size of its card. The pages are measured before the codes
    are cut into them, so they count none: ``page_count`` and ``segment_count`` are zero.
    """
    measured = {"page_count": 0, "segment_count": 0, **values}
    places = []
    for number in (1, 2):
        try:
            place = painter.codes_place(
                document.page(number), {**measured, "page_number": number}, prefix=f"p{number}"
            )
        except NoRoomForGrid as exc:
            raise ValueError(f"{where}: page {number} has no room for a QR code: {exc}") from exc
        except ValueError as exc:
            raise ValueError(f"{where}: page {number}: {exc}") from exc
        if place.capacity < 1:
            raise ValueError(f"{where}: page {number} has no place for a QR code")
        places.append(place)
    return QrPages(places[0], places[1], len(document.trailing))


def qr_document(
    painter: Artwork,
    inputs: RenderInputs,
    context: document_inputs.DocumentRenderContext,
    payloads: tuple[bytes | str, ...],
    *,
    where: str,
) -> list[list[PaintPlan]]:
    """Return the pages of a document of QR codes, each with as many as it holds."""
    document = painter.definition.document(inputs.doc_type)
    values = document_values(context)
    pages = qr_pages(painter, document, values, where=where)
    configs = inputs.qr_configs or [inputs.qr_config or QrConfig()] * len(payloads)
    items = document_inputs.qr_payload_items(payloads, configs=configs, labels=inputs.code_labels)
    batches = []
    cursor = 0
    for count in pages.split(len(items)):
        batches.append((document.page(len(batches) + 1), items[cursor : cursor + count]))
        cursor += count
    batches.extend((page, ()) for page in document.trailing)
    last_number = max((item.label_index for item in items), default=0)
    values.update(page_count=len(batches), segment_count=last_number)
    return [
        painter.paint_plans(
            page, {**values, "page_number": number}, prefix=f"p{number}", items=batch
        )
        for number, (page, batch) in enumerate(batches, 1)
    ]


__all__ = ["QrPages", "page_name", "qr_document", "qr_pages"]
