"""Keep the error of a task. This is the one place in the desk that keeps an error of any kind.

Everywhere else the desk names the errors that it expects, and any other one closes the app. The
work of a task in a thread is different, for two reasons:

- Textual writes the text of an error in a worker to its log, together with the lines it came from.
  The text of an error of a task can hold what was typed.
- A run always needs an ending: the user has to know whether something was saved.

So only the call into the tasks or the core stands inside ``with attempt``, never anything that
draws or that touches a widget. A fault of the desk is no failure of the task, and must stay one
that closes the app.
"""

from __future__ import annotations

from types import TracebackType

from ethernity.core.execution_control import OperationCancelled


class Attempt:
    """Keeps in ``error`` what the work inside ``with`` raised. It is None when all went well."""

    def __init__(self) -> None:
        self.error: BaseException | None = None

    def __enter__(self) -> Attempt:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool:
        self.error = error
        return isinstance(error, Exception | OperationCancelled)


__all__ = ["Attempt"]
