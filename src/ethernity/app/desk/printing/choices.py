"""Change one print choice, keeping the design and paper usable together."""

from typing import Literal

from ethernity.app.desk.preferences import SettingsTaskState
from ethernity.app.desk.widgets.choices import names_in_turn
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.kit.service import KitRequest, require_kit_layout
from ethernity.jobs.rebuild.request import RebuildRequest
from ethernity.jobs.replace.request import ReplacementRecoveryRequest
from ethernity.jobs.shared.page_layout import validate_backup_print_options
from ethernity.page_sizes import paper_size_names, resolve_paper_size

PrintRequest = (
    BackupRequest | KitRequest | AddFilesRequest | RebuildRequest | ReplacementRecoveryRequest
)
PrintField = Literal["design", "paper_size"]


def print_choices(state: PrintRequest, settings: SettingsTaskState) -> tuple[str, str]:
    """An update can still be using the saved choices."""

    return state.design or settings.design, state.paper_size or settings.paper_size


def step_print_choice(
    state: PrintRequest, settings: SettingsTaskState, field: PrintField, step: int
) -> None:
    """Go around the list in either direction. A change must leave a printable pair."""

    design, paper = print_choices(state, settings)
    names = settings.available_designs if field == "design" else paper_size_names()
    current = design if field == "design" else paper
    if isinstance(state, BackupRequest) and field == "design" and design not in names:
        # A saved design that went away starts at the edge, including the first candidate.
        candidates = names[::step]
    else:
        candidates = names_in_turn(names, current, step)
    for name in candidates:
        pair = (name, paper) if field == "design" else (design, name)
        try:
            if isinstance(state, KitRequest):
                require_kit_layout(*pair)
            else:
                chunk = state.qr_chunk_size if isinstance(state, BackupRequest) else None
                validate_backup_print_options(*pair, chunk)
        except ValueError:
            continue
        if isinstance(state, AddFilesRequest):
            # Commit both inherited choices without a transient invalid combination.
            state.design = None
            state.paper_size, state.design = resolve_paper_size(pair[1]).name, pair[0]
        else:
            # Only the edited field becomes an explicit override.
            setattr(state, field, name)
        return
