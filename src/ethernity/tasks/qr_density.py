"""How much one QR code holds: the saved value, and the steps to another one for one task."""

from __future__ import annotations

from collections.abc import Callable

from ethernity.encoding.chunking import DEFAULT_CHUNK_SIZE
from ethernity.tasks.choices import ChoiceSteps
from ethernity.tasks.models import TaskIssue
from ethernity.tasks.settings import SettingsTaskState

_STEPS = range(128, 1537, 128)


def saved_density(settings: SettingsTaskState) -> int:
    """The bytes in one code that the settings ask for, or else the usual number."""

    saved = settings.setting_value("qr_chunk_size")
    return saved if isinstance(saved, int) and saved > 0 else DEFAULT_CHUNK_SIZE


def density_steps(
    chosen: int | None,
    settings: SettingsTaskState,
    choose: Callable[[int | None], TaskIssue | None],
) -> ChoiceSteps:
    """The densities to step through. ``chosen`` is what the task has.

    A task that uses the saved density has None, so it follows a change in the settings.
    ``choose`` stores the new one, or says why it can't be used.
    """

    saved = saved_density(settings)

    def store(density: int) -> TaskIssue | None:
        return choose(None if density == saved else density)

    return ChoiceSteps({*_STEPS, saved}, chosen or saved, store)


__all__ = ["density_steps", "saved_density"]
