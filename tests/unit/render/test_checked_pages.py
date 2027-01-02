"""Filter malformed progress messages from the PDF worker."""

from ethernity.render import pdf_appearance
from ethernity.render.types import LayoutReport, PageLayout, RenderRect


def test_only_new_in_range_pages_are_reported(monkeypatch):
    def worker(*args, on_step, **kwargs):
        for step in (0, -1, 1, 1, 4, 99, 2, 1, 2, 3, 3):
            on_step(step)
        return (b"code",)

    monkeypatch.setattr(pdf_appearance, "run_disposable_worker", worker)
    pages = tuple(
        PageLayout(index, RenderRect(0, 0, 210, 297), (), (), (), ()) for index in (1, 2, 3)
    )
    heard = []
    decoded = pdf_appearance.validate_pdf_appearance(
        path="unused.pdf",
        layout_report=LayoutReport("direct_pdf", 3, pages),
        render_qr=True,
        document_label="test document",
        on_page=lambda *event: heard.append(event),
    )
    assert decoded == (b"code",)
    assert heard == [(1, 3), (2, 3), (3, 3)]
