"""Click options with the same meaning across commands."""

import click

from ethernity.page_sizes import paper_size_names

paper = click.option(
    "--paper",
    "paper_size",
    type=click.Choice(paper_size_names()),
    help="Paper size. Defaults to the saved setting.",
)
design = click.option("--design", help="Built-in render style. Defaults to the saved setting.")
qr_chunk_size = click.option(
    "--qr-chunk-size", type=click.IntRange(min=1), help="Payload bytes per QR chunk."
)
preview = click.option("--preview", is_flag=True, help="Preview the task without writing files.")
yes = click.option("--yes", is_flag=True, help="Run the task after validation.")
