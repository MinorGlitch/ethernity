"""Drive Replace in a plain Textual App, with no desk screens or base panels."""

import asyncio
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from tests.support.backups import PASSPHRASE, small_backup, write_scans
from textual import on
from textual.app import App, ComposeResult

from ethernity.app.desk.look import DESK_THEME
from ethernity.app.desk.opening.open_backup import BackupSource, OpenBackup, read_backup
from ethernity.app.desk.panels.replace import ReplacePanel
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.jobs.replace.request import ReplacementRecoveryRequest
from ethernity.jobs.replace.service import replace_recovery_docs


class Bare(App[None]):
    def compose(self) -> ComposeResult:
        yield self.panel

    def on_mount(self) -> None:
        self.panel.activate()
        self.panel.values.focus()

    @on(ReplacePanel.Prepared)
    def accept(self, message: ReplacePanel.Prepared) -> None:
        self.requests.put_nowait(message)

    def __init__(self, folder: Path) -> None:
        super().__init__()
        self.register_theme(DESK_THEME)
        self.theme = DESK_THEME.name
        task = "replace_recovery_docs"
        pages = write_scans(folder / "pages", page=small_backup().signed)
        backup = OpenBackup()
        backup.load(BackupSource("folder", (pages,)))
        backup.use_passphrase(PASSPHRASE)
        reading = backup.reading()
        backup.store(reading, read_backup(reading))
        backup.say_newest_is_last()
        request = ReplacementRecoveryRequest(config_path=DEFAULT_CONFIG_PATH)
        backup.activate(task, request)
        self.requests: asyncio.Queue[ReplacePanel.Prepared] = asyncio.Queue()
        self.panel = ReplacePanel(id=task)
        self.panel.desk = SimpleNamespace(
            tasks=SimpleNamespace(replace_recovery_docs=request),
            opened=backup,
            folder=folder,
            tab=task,
            stage=task,
            visit=1,
            is_active=True,
            show_actions=lambda *args: None,
        )


async def exercise(folder: Path) -> None:
    app = Bare(folder)
    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.press("down", "right")
        app.panel.ask()
        proposal = await asyncio.wait_for(app.requests.get(), 15)
        assert proposal.request.recovery_document_count == proposal.plan.pdfs == 4
        assert proposal.request.output_dir and not proposal.request.output_dir.exists()
        assert app.requests.empty()
    blocked = ("panels.task", "panels.print_task", "screens.opened", "screens.run")
    for module in blocked:
        assert f"ethernity.app.desk.{module}" not in sys.modules, module
    result = replace_recovery_docs(proposal.request)
    assert len(result.output_paths) == 4
    assert all(path.is_file() for path in result.output_paths)
    print("Bare Textual app produced one review request, then the job wrote four PDFs.")


if __name__ == "__main__":
    with TemporaryDirectory() as work:
        asyncio.run(exercise(Path(work)))
