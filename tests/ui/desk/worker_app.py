"""A desk whose worker runs one real disposable process, the way a backup does."""

import sys
from pathlib import Path

from textual import work

from ethernity.app.desk.app import DeskApp
from ethernity.security.resource_worker import WorkerLimits, run_disposable_worker


def answer(number: int) -> int:
    return number * 2


class WorkerDesk(DeskApp):
    def on_ready(self) -> None:
        self.ask()

    @work(thread=True, description="ask a disposable process")
    def ask(self) -> None:
        limits = WorkerLimits(2**30, 30, 60, 10**6)
        reply = run_disposable_worker("double a number", answer, (21,), limits=limits)
        self.call_from_thread(self.leave_with, reply)

    def leave_with(self, reply: int) -> None:
        Path(sys.argv[1]).write_text(str(reply), encoding="utf-8")
        self.exit()


if __name__ == "__main__":
    app = WorkerDesk(settings_file=Path(sys.argv[2]))
    app.run(headless=True)
    sys.exit(app.return_code)
