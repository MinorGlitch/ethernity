"""Options for updating a backup, including the choices for its opened pages."""

from __future__ import annotations

from ethernity.app.desk.opening.open_backup import OpenBackup
from ethernity.app.desk.panels.restore_facts import signature_choice, source_choice
from ethernity.app.desk.preferences import SettingsTaskState
from ethernity.app.desk.printing.qr_density import density_row, step_density
from ethernity.app.desk.widgets.choices import CANNOT_STEP, ChoiceRow, ChoiceSteps
from ethernity.crypto.sharding import MAX_SHARES
from ethernity.formats.extension_mode import UpdateMode
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.shared.file_summary import display_path
from ethernity.jobs.shared.issues import TaskIssue

_MODES = (UpdateMode.CUMULATIVE, UpdateMode.INCREMENTAL)
_MODE_WORDS = {
    UpdateMode.CUMULATIVE: "all changes",
    UpdateMode.INCREMENTAL: "only what is new",
}


def update_options(
    state: AddFilesRequest, opened: OpenBackup, settings: SettingsTaskState
) -> tuple[ChoiceRow, ...]:
    """The options that few updates need. The first two are of the opened backup."""

    source = opened.source
    of_backup = () if source is None else (source_choice(source), signature_choice(source))
    mode = _mode_steps(state, opened)
    fixed = opened.snapshot is not None and opened.snapshot.update_mode is not None
    return (
        *of_backup,
        ChoiceRow(
            key="base_dir",
            label="Keep paths from",
            value="automatic" if state.base_dir is None else display_path(state.base_dir),
            hint="Must match the original",
            changed=state.base_dir != settings.path_value("add_files_base_dir"),
            can_go_down=False,
            can_go_up=False,
            kind="pick",
        ),
        ChoiceRow(
            key="update_mode",
            label="Update holds",
            value=_MODE_WORDS[_MODES[mode.current]],
            hint=(
                "Set by the first update"
                if fixed
                else "All changes: you need only the newest update"
                if mode.current == 0
                else "Only what is new: you need every update"
            ),
            changed=not fixed and mode.current != 0,
            can_go_down=mode.can_go(-1),
            can_go_up=mode.can_go(1),
        ),
        density_row(state, settings, adaptive_hint=False),
    )


def step_update_choice(
    state: AddFilesRequest, opened: OpenBackup, key: str, step: int, settings: SettingsTaskState
) -> TaskIssue | None:
    """Change a choice of the kind "step". The others are set in a dialog."""

    match key:
        case "sheets":
            return sheet_steps(state).go(step)
        case "needed":
            return needed_steps(state).go(step)
        case "update_mode":
            return _mode_steps(state, opened).go(step)
        case "qr_chunk_size":
            return step_density(state, step, settings)
    return CANNOT_STEP


def _mode_steps(state: AddFilesRequest, opened: OpenBackup) -> ChoiceSteps:
    snapshot = opened.snapshot
    fixed = snapshot.update_mode if snapshot is not None else None

    def store(place: int) -> None:
        state.update_mode = None if place == 0 else _MODES[place]

    current = _MODES.index(fixed or state.update_mode or UpdateMode.CUMULATIVE)
    return ChoiceSteps((0, 1) if fixed is None else (), current, store)


def sheet_choices(state: AddFilesRequest) -> tuple[ChoiceRow, ...]:
    """How many new recovery sheets to make. None is usual, as the old ones still work."""

    sheets, needed = sheet_steps(state), needed_steps(state)
    rows = [
        ChoiceRow(
            key="sheets",
            label="Shards",
            value=str(sheets.current or "none"),
            changed=sheets.current != 0,
            can_go_down=sheets.can_go(-1),
            can_go_up=sheets.can_go(1),
        )
    ]
    if state.create_recovery_sheets:
        rows.append(
            ChoiceRow(
                key="needed",
                label="Needed",
                value=str(needed.current),
                changed=False,
                can_go_down=needed.can_go(-1),
                can_go_up=needed.can_go(1),
            )
        )
    return tuple(rows)


def sheet_words(state: AddFilesRequest) -> str:
    sheets = state.new_sheets
    if sheets is None:
        return "Your old shards open it too."
    if sheets.total == 1:
        return "The new shard opens it. So do your old shards."
    some = "All" if sheets.required == sheets.total else f"Any {sheets.required} of the"
    return f"{some} {sheets.total} new shards open it. So do your old shards."


def sheet_steps(state: AddFilesRequest) -> ChoiceSteps:
    def store(count: int) -> None:
        state.create_recovery_sheets = count > 0
        if count:
            # Lower the threshold first so each assignment preserves the quorum.
            state.recovery_threshold = min(state.recovery_threshold, count)
            state.recovery_sheet_count = count

    if not state.create_recovery_sheets:
        return ChoiceSteps((0, state.recovery_sheet_count), 0, store)
    return ChoiceSteps(range(MAX_SHARES + 1), state.recovery_sheet_count, store)


def needed_steps(state: AddFilesRequest) -> ChoiceSteps:
    def store(count: int) -> None:
        state.recovery_threshold = count

    values = range(1, state.recovery_sheet_count + 1) if state.create_recovery_sheets else ()
    return ChoiceSteps(values, state.recovery_threshold, store)
