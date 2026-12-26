from __future__ import annotations

from pathlib import Path

import click

from ethernity.page_sizes import paper_size_names
from ethernity.run.execution import run_task
from ethernity.run.task_state import saved_task_state
from ethernity.tasks.kit import PrintKitTaskState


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
    output_path: Path | None,
    variant: str,
    paper_size: str | None,
    design: str | None,
    chunk_size: int | None,
    save_html: bool,
    preview: bool,
    yes: bool,
) -> None:
    """Create a printable offline recovery kit PDF."""

    state = saved_task_state(
        ctx,
        PrintKitTaskState,
        output_path=output_path,
        variant=variant,
        paper_size=paper_size,
        design=design,
        chunk_size=chunk_size,
        save_html=save_html,
    )
    run_task(
        state,
        not_ready_message="Offline recovery kit is not ready.",
        preview=preview,
        yes=yes,
    )


__all__ = ["print_kit"]
