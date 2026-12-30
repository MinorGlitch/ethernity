"""One changeable value of a task, ready to show in a list, and how it goes up and down."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Literal

from ethernity.jobs.shared.issues import TaskIssue

ChoiceKind = Literal["step", "pick"]


@dataclass(frozen=True, slots=True, kw_only=True)
class ChoiceRow:
    """A value with its name, and what can be done to it now.

    The task works out every field, so a list that shows the row needs to know no limits.

    - ``key`` names the choice to the task that made the row. It is never shown.
    - ``value`` is the value in words, for example "24 words".
    - ``hint`` says in a few words what the choice does. None when the label says enough.
    - ``changed`` is whether the value differs from the default the task started with.
    - ``can_go_down`` and ``can_go_up`` are whether there is a value before and after this one.
    - ``kind`` is "step" for a value that changes to the one before or after it, and "pick" for one
      that is set in a dialog, such as a folder. A "pick" row can go neither down nor up.
    """

    key: str
    label: str
    value: str
    hint: str | None = None
    changed: bool
    can_go_down: bool
    can_go_up: bool
    kind: ChoiceKind = "step"


@dataclass(frozen=True, slots=True)
class ChoiceSteps:
    """The values a choice can take, the one it has, and what stores another one.

    No ``values`` means that it can't be stepped now.
    """

    values: Iterable[int]
    current: int
    store: Callable[[int], TaskIssue | None]

    def can_go(self, step: int) -> bool:
        return step_through(self.values, self.current, step) is not None

    def go(self, step: int) -> TaskIssue | None:
        """Store the value that many steps away. A step past the end changes nothing."""

        value = step_through(self.values, self.current, step)
        return CANNOT_STEP if value is None else self.store(value)


CANNOT_STEP = TaskIssue(
    code="CHOICE_CANNOT_STEP", message="This choice can't go any further this way."
)


def step_through(values: Iterable[int], current: int, step: int) -> int | None:
    """Return the value that is ``step`` places above or below ``current``, or None.

    ``current`` need not be one of the values. The first step then goes to the nearest one.
    """

    if step > 0:
        beyond = sorted(value for value in values if value > current)
    else:
        beyond = sorted((value for value in values if value < current), reverse=True)
    distance = abs(step)
    return beyond[distance - 1] if 0 < distance <= len(beyond) else None


def names_in_turn(names: Sequence[str], current: str, step: int) -> Sequence[str]:
    """The names after this one, or before it, and round again up to this one."""

    place = names.index(current) if current in names else 0
    return [names[(place + step * distance) % len(names)] for distance in range(1, len(names))]


__all__ = [
    "CANNOT_STEP",
    "ChoiceKind",
    "ChoiceRow",
    "ChoiceSteps",
    "names_in_turn",
    "step_through",
]
