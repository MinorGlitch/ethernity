from __future__ import annotations

from pathlib import Path

import click

from ethernity.jobs.kit import service
from ethernity.jobs.shared.file_summary import format_count
from ethernity.page_sizes import paper_size_display_name, paper_size_names
from ethernity.run import output
from ethernity.run.execution import command_errors, request_with_defaults


@click.command("print-kit")
@click.option(
    "--output",
    "output_path",
    type=click.Path(dir_okay=False, path_type=Path),
    help="Output PDF path.",
)
@click.option(
    "--variant",
    type=click.Choice(["lean", "scanner"]),
    default="lean",
    show_default=True,
    help="Offline recovery kit variant.",
)
@click.option(
    "--paper",
    "paper_size",
    type=click.Choice(paper_size_names()),
    help="Paper size. Defaults to the saved setting.",
)
@click.option("--design", help="Built-in render style. Defaults to the saved setting.")
@click.option(
    "--qr-chunk-size",
    "chunk_size",
    type=click.IntRange(min=1),
    help="Payload bytes per QR chunk.",
)
@click.option(
    "--save-html",
    is_flag=True,
    help="Also save the kit as an HTML file next to the PDF.",
)
@click.option("--preview", is_flag=True, help="Preview the task without writing files.")
@click.option("--yes", is_flag=True, help="Run without interactive confirmation.")
@click.pass_context
def print_kit(
    ctx: click.Context,
    preview: bool,
    yes: bool,
    **options: object,
) -> None:
    """Create a printable offline recovery kit PDF."""

    with command_errors():
        request = request_with_defaults(ctx.obj, service.KitRequest, may_replace=yes, **options)
        if not _confirm_kit(request, preview=preview, yes=yes):
            return
        result = service.create_kit(request)

    steps = ("Print the PDF at 100% (actual size).",)
    if result.html_path is not None:
        steps += ("Keep the HTML file too. It opens in a browser without scanning the pages.",)
    output.print_result(
        f"Offline recovery kit created with {format_count(result.chunk_count, 'QR code')} "
        f"from {format_count(result.bytes_total, 'byte')}.",
        result.output_paths,
        (*steps, "Keep the latest backup fingerprint separately to check for missing updates."),
    )


def _confirm_kit(request: service.KitRequest, *, preview: bool, yes: bool) -> bool:
    issue = service.check_kit(request)
    warnings = request.output_warnings(issue)
    variant = "Paste text" if request.variant == "lean" else "Paste text + scan QR codes"
    setup = f"{paper_size_display_name(request.paper_size)}, {request.design.title()}"
    automatic = request.chunk_size is None
    density = "Automatic (recommended)" if automatic else f"{request.chunk_size} bytes per code"
    if issue is not None:
        status, pdf = "blocked", issue.message
    else:
        exists = any(warning.code == "KIT_OUTPUT_EXISTS" for warning in warnings)
        status = "warning" if exists else "ready"
        path = request.output_path
        pdf = str(path)
        if not path.is_absolute():
            pdf += " (current folder)" if path.parent == Path(".") else " (relative)"
        if exists:
            pdf = f"Existing PDF: {pdf}"

    items = [("PDF file", pdf)]
    if issue is None and request.html_path is not None:
        items.append(("HTML file", str(request.html_path)))
    return output.confirm(
        job="Offline recovery kit",
        preview=preview,
        yes=yes,
        sections=(
            ("Save PDF as", status, pdf),
            ("Print setup", "ready", setup),
            ("Kit type", "ready", variant),
            ("QR sizing", "optional" if automatic else "warning", density),
        ),
        issues=(issue,) if issue is not None else (),
        title="Offline recovery kit to create",
        items=(*items, ("Kit type", variant), ("QR sizing", density)),
        warnings=warnings,
    )


__all__ = ["print_kit"]
