"""How much one QR code holds: the saved value, and the steps to another one for one task."""

from __future__ import annotations

from ethernity.app.desk.preferences import QR_DENSITIES, SettingsTaskState
from ethernity.app.desk.widgets.choices import ChoiceRow, ChoiceSteps
from ethernity.encoding.chunking import DEFAULT_CHUNK_SIZE
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.rebuild.request import RebuildRequest
from ethernity.jobs.shared.issues import TaskIssue

_Request = BackupRequest | AddFilesRequest | RebuildRequest


def saved_density(settings: SettingsTaskState) -> int:
    """The bytes in one code that the settings ask for, or else the usual number."""

    saved = settings.setting_value("qr_chunk_size")
    return saved if isinstance(saved, int) and saved > 0 else DEFAULT_CHUNK_SIZE


def _steps(state: _Request, saved: int) -> ChoiceSteps:
    """Include the saved density even when it lies between the usual steps."""

    def store(density: int) -> TaskIssue | None:
        # Back at the saved value, follow any later change in the settings.
        chosen = None if density == saved else density
        if isinstance(state, BackupRequest):
            return state.set_density(chosen)
        state.qr_chunk_size = chosen
        return None

    return ChoiceSteps({*QR_DENSITIES, saved}, state.qr_chunk_size or saved, store)


def step_density(state: _Request, step: int, settings: SettingsTaskState) -> TaskIssue | None:
    return _steps(state, saved_density(settings)).go(step)


def density_row(
    state: _Request, settings: SettingsTaskState, *, adaptive_hint: bool = True
) -> ChoiceRow:
    saved = saved_density(settings)
    steps = _steps(state, saved)
    hint = "More: fewer pages, finer codes"
    if adaptive_hint and steps.current != saved:
        hint = (
            "Fewer pages, harder to scan" if steps.current > saved else "More pages, easier to scan"
        )
    return ChoiceRow(
        key="qr_chunk_size",
        label="QR code density",
        value=f"{steps.current} bytes",
        hint=hint,
        changed=steps.current != saved,
        can_go_down=steps.can_go(-1),
        can_go_up=steps.can_go(1),
    )


__all__ = ["density_row", "saved_density", "step_density"]
