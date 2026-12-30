"""What the empty desk promises: its look, its settings, one run at a time and a clean end."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Footer, Input, Label, Static

from ethernity.app.desk import app as desk_app
from ethernity.app.desk.app import DeskApp
from ethernity.app.desk.defaults import load_saved_settings
from ethernity.app.desk.held_work import held_work
from ethernity.app.desk.preferences import SettingsTaskState
from ethernity.app.desk.task_types import TaskModels
from ethernity.app.desk.widgets.choices import ChoiceRow
from ethernity.app.desk.widgets.controls import LoudButton, ValueList, ValueRow
from ethernity.app.desk.widgets.dialogs import DeskDialog, DeskScreen
from ethernity.app.desktop_session import DesktopShutdownRequested
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.jobs.shared.recovery.service import RestoreResult
from tests.support import pictures
from tests.support.cells import stand
from tests.support.desk import desk, open_desk
from tests.support.pictures import Picture, check_picture, photograph
from tests.support.samples import USUAL_WINDOW, Size

SECRET = "correct horse battery staple"


DONE = RestoreResult(output_paths=(Path("restored.txt"),), trust_basis="internally_consistent")


def _settings(**changes: object) -> SettingsTaskState:
    settings = load_saved_settings(DEFAULT_CONFIG_PATH)
    for key, value in changes.items():
        settings.set_setting_value(key, value)
    settings.save_pending = False
    return settings


class Field(DeskScreen[None]):
    def __init__(self) -> None:
        super().__init__()
        self.field = Input()

    def compose(self) -> ComposeResult:
        yield Static("The field")
        yield self.field


# Look


def test_ctrl_c_quits() -> None:
    async def run() -> None:
        async with desk() as opened:
            await opened.quit()

    asyncio.run(run())


def test_the_desk_opens_in_its_own_colours() -> None:
    app = DeskApp(settings_file=DEFAULT_CONFIG_PATH)
    assert app.current_theme.name == "ethernity-desk"
    variables = app.get_css_variables()
    assert (variables["accent"], variables["slab-lit"]) == ("#8FA8FF", "#1A1E2A")


@pytest.mark.parametrize("theme", ["textual-dark", "textual-light", "nord"])
def test_the_desk_starts_with_a_built_in_theme(theme: str) -> None:
    async def run() -> None:
        app = DeskApp(settings_file=DEFAULT_CONFIG_PATH)
        app.theme = theme
        async with open_desk(app) as opened:
            await opened.show(Field())
            assert opened.sees("The field")

    asyncio.run(run())


def test_the_desk_goes_on_when_the_theme_changes_while_it_runs() -> None:
    async def run() -> None:
        async with desk() as opened:
            await opened.show(Field())
            for theme in ("textual-light", "textual-dark", "ethernity-desk"):
                opened.app.theme = theme
                await opened.type("x")
            assert opened.sees("The field", "xxx")

    asyncio.run(run())


class TwoPanels(DeskScreen[None]):
    def __init__(self) -> None:
        super().__init__()
        self.panels = [Vertical(classes="slab") for _ in range(2)]
        self.titles = [Label(title, classes="slab-title") for title in ("Files", "Keys")]
        self.fields = [Input(), Input()]

    def compose(self) -> ComposeResult:
        with Horizontal():
            for panel, title, field in zip(self.panels, self.titles, self.fields, strict=True):
                with panel:
                    yield title
                    yield field


@pytest.mark.parametrize("lit", [0, 1])
def test_the_panel_that_takes_the_keys_is_the_lit_one(lit: int) -> None:
    async def run() -> None:
        async with desk() as opened:
            screen = TwoPanels()
            await opened.show(screen)
            screen.fields[lit].focus()
            await opened.type("x")
            colours = opened.app.get_css_variables()
            panels = [panel.styles.background.hex for panel in screen.panels]
            titles = [title.styles.background.hex for title in screen.titles]
            assert panels[lit] == colours["slab-lit"]
            assert titles[lit] == colours["accent"]
            assert panels[1 - lit] == colours["surface"]
            assert titles[1 - lit] != colours["accent"]

    asyncio.run(run())


class BrowserDesk(DeskApp):
    """The desk as the browser shows it. Only the driver of a real page says so."""

    @property
    def is_web(self) -> bool:
        return True


def test_a_wheel_step_scrolls_one_line_in_the_browser() -> None:
    async def run() -> None:
        async with open_desk(BrowserDesk(settings_file=DEFAULT_CONFIG_PATH)) as opened:
            assert (opened.app.scroll_sensitivity_x, opened.app.scroll_sensitivity_y) == (1, 1)

    asyncio.run(run())


def test_a_picture_shows_the_desk_once_it_is_complete() -> None:
    async def run() -> str:
        async with open_desk(DeskApp(settings_file=DEFAULT_CONFIG_PATH)) as opened:
            return await photograph(opened)

    assert "quit" in asyncio.run(run())


def test_pictures_of_the_desk_are_the_same_each_time(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(pictures, "SNAPSHOTS", tmp_path)

    async def take(size: Size) -> str:
        async with open_desk(DeskApp(settings_file=DEFAULT_CONFIG_PATH), size=size) as opened:
            await opened.show(Field())
            return await photograph(opened)

    picture = Picture("field", USUAL_WINDOW, take)
    check_picture(picture, update=True)
    # It is taken again, and compared with the first one.
    check_picture(picture, update=False)
    assert "The&#160;field" in (tmp_path / picture.file).read_text(encoding="utf-8")


# Settings


def test_a_broken_settings_file_is_named_and_the_desk_still_opens(tmp_path: Path) -> None:
    broken = tmp_path / "config.toml"
    broken.write_text("this is [not toml", encoding="utf-8")

    async def run() -> None:
        async with desk(settings_file=broken) as opened:
            await opened.until(
                lambda: opened.sees("settings file can't be used"), "word of the broken file"
            )
            assert opened.tasks.settings.config_path == broken

    asyncio.run(run())


def test_a_notice_is_also_seen_in_a_window_that_is_too_small(tmp_path: Path) -> None:
    broken = tmp_path / "config.toml"
    broken.write_text("this is [not toml", encoding="utf-8")

    async def run() -> None:
        async with desk(size=(80, 24), settings_file=broken) as opened:
            await opened.until(
                lambda: opened.sees("Make the window larger", "settings file can't be used"),
                "the message and the notice",
            )

    asyncio.run(run())


def test_the_setting_for_animations_is_followed_at_once() -> None:
    app = DeskApp(TaskModels.fresh(_settings(ui_no_animations=True)))
    assert app.animation_level == "none"
    app.apply_defaults(_settings(ui_no_animations=False))
    assert app.animation_level == "full"
    app.apply_defaults(_settings(ui_no_animations=True))
    assert app.animation_level == "none"


def test_untouched_tasks_follow_changed_settings() -> None:
    app = DeskApp(TaskModels.fresh(_settings()))
    changed = _settings(page_size="LETTER")
    app.apply_defaults(changed)
    for task, state in TaskModels.fresh(changed).by_key().items():
        assert app.tasks.by_key()[task].model_dump() == state.model_dump()
    assert app.tasks.backup.paper_size == "LETTER"
    assert held_work(app.tasks.by_key(), app.tasks.settings) == ()


def test_failed_settings_change_keeps_every_live_request() -> None:
    app = DeskApp(TaskModels.fresh(_settings()))
    before = app.tasks.by_key()
    # The paper change is valid for Backup. Restore rejects the second setting.
    with pytest.raises(ValueError, match="output_path"):
        app.apply_defaults(_settings(page_size="LETTER", recover_output=42))
    assert all(request is before[key] for key, request in app.tasks.by_key().items())


def test_reset_replaces_only_the_finished_request_in_this_app(tmp_path: Path) -> None:
    prepared = TaskModels.fresh(_settings())
    prepared.backup.input_paths = [tmp_path / "letter"]
    app = DeskApp(prepared)
    live = app.tasks
    app.apply_defaults(_settings(page_size="LETTER"))
    assert app.tasks is live
    before = live.by_key()
    live.reset("backup")
    assert live.backup.marked == ()
    assert live.backup.paper_size == "LETTER"
    assert prepared.backup.input_paths == [tmp_path / "letter"]
    assert prepared.backup.paper_size == "A4"
    for key, request in live.by_key().items():
        if key != "backup":
            assert request is before[key]


def test_a_choice_that_was_taken_back_follows_changed_settings() -> None:
    app = DeskApp(TaskModels.fresh(_settings()))
    app.tasks.backup.paper_size = app.tasks.settings.paper_size
    app.apply_defaults(_settings(page_size="LETTER"))
    assert app.tasks.backup.paper_size == "LETTER"


def test_what_the_user_set_stays_when_settings_change(tmp_path: Path) -> None:
    app = DeskApp(TaskModels.fresh(_settings()))
    app.tasks.backup.input_paths = [tmp_path / "will.pdf"]
    app.tasks.backup.design = "ledger"
    before = held_work(app.tasks.by_key(), app.tasks.settings)

    app.apply_defaults(_settings(page_size="LETTER", render_style="forge"))

    assert app.tasks.backup.input_paths == [tmp_path / "will.pdf"]
    assert (app.tasks.backup.design, app.tasks.kit.design) == ("ledger", "forge")
    assert app.tasks.backup.paper_size == "LETTER"
    assert held_work(app.tasks.by_key(), app.tasks.settings) == before


def test_a_choice_wins_over_settings_that_do_not_go_together_with_it() -> None:
    app = DeskApp(TaskModels.fresh(_settings()))
    app.tasks.backup.shard_count = 2
    app.apply_defaults(_settings(backup_shard_count=5, backup_shard_threshold=4))
    assert (app.tasks.backup.shard_threshold, app.tasks.backup.shard_count) == (2, 2)


def test_only_the_settings_that_clash_with_a_choice_are_held_back() -> None:
    app = DeskApp(TaskModels.fresh(_settings()))
    app.tasks.backup.shard_count = 2
    app.apply_defaults(
        _settings(backup_shard_count=5, backup_shard_threshold=4, page_size="LETTER")
    )
    assert (app.tasks.backup.shard_threshold, app.tasks.backup.shard_count) == (2, 2)
    assert app.tasks.backup.paper_size == "LETTER"


# One run at a time


def test_only_one_task_writes_files_at_a_time(monkeypatch: pytest.MonkeyPatch) -> None:
    said: list[bool] = []
    monkeypatch.setattr(desk_app, "publish_activity", lambda _app, *, running: said.append(running))
    app = DeskApp(settings_file=DEFAULT_CONFIG_PATH)
    assert not app.busy
    assert not app.request_cancel()

    control = app.begin_run()
    assert control is not None
    assert app.busy
    assert app.begin_run() is None

    app.end_run(DONE)
    assert not app.busy
    assert app.result is DONE
    assert said == [True, False]

    assert app.begin_run() is not control
    assert app.result is None


def test_a_run_is_stopped_only_while_it_can_be_undone() -> None:
    app = DeskApp(settings_file=DEFAULT_CONFIG_PATH)
    control = app.begin_run()
    assert control is not None
    assert app.request_cancel()
    assert control.cancel_requested
    app.end_run(None)
    assert app.result is None

    control = app.begin_run()
    assert control is not None
    control.begin_commit()
    assert not app.request_cancel()


@pytest.mark.parametrize("key", ["ctrl+c", "ctrl+q", "q"])
def test_quitting_waits_while_files_are_written(key: str) -> None:
    async def run() -> None:
        async with desk() as opened:
            assert opened.app.begin_run() is not None
            await opened.press(key)
            await opened.until(lambda: opened.sees("Files are being written"), "the reason")
            opened.app.request_cancel()
            await opened.press(key)
            await opened.until(lambda: opened.sees("Still stopping"), "the second reason")
            await opened.press("ctrl+p")
            assert not opened.sees("Search for commands")
            assert not opened.closed

            opened.app.end_run(None)
            await opened.press(key)
            await opened.until(lambda: opened.closed, "the desk to close")

    asyncio.run(run())


@pytest.mark.parametrize("key", ["ctrl+c", "ctrl+q", "q"])
def test_no_run_starts_while_the_app_asks_about_quitting(key: str) -> None:
    async def run() -> None:
        async with desk() as opened:
            opened.tasks.backup.input_paths = [Path("/records/will.pdf")]
            await opened.press(key)
            await opened.until(lambda: opened.sees("Quit and lose this?"), "the question")
            assert opened.app.begin_run() is None
            await opened.press("escape")
            await opened.until(lambda: not opened.sees("Quit and lose this?"), "the way back")
            assert opened.app.begin_run() is not None

    asyncio.run(run())


@pytest.mark.parametrize("key", ["ctrl+c", "ctrl+q", "q"])
def test_no_run_starts_once_the_launcher_was_asked_to_quit(
    monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    """The desktop app ends its windows a moment later, and this one is still open until then."""
    asked: list[object] = []
    monkeypatch.setattr(desk_app, "request_desktop_quit", lambda app: asked.append(app) or True)

    async def run() -> None:
        async with desk() as opened:
            await opened.press(key)
            await opened.until(lambda: asked == [opened.app], "the request to the launcher")
            assert not opened.closed
            assert opened.app.begin_run() is None

    asyncio.run(run())


# The end


def test_a_shutdown_request_closes_an_idle_desk() -> None:
    async def run() -> None:
        async with desk() as opened:
            opened.app.post_message(DesktopShutdownRequested())
            await opened.until(lambda: opened.closed, "the desk to close")
            assert opened.app.begin_run() is None

    asyncio.run(run())


def test_a_shutdown_request_waits_for_the_run_and_takes_no_new_work() -> None:
    async def run() -> None:
        async with desk() as opened:
            field = Field()
            await opened.show(field)
            control = opened.app.begin_run()
            assert control is not None

            opened.app.post_message(DesktopShutdownRequested())
            await opened.until(lambda: field.disabled, "the desk to be locked")
            await opened.type("lost")
            await opened.press("ctrl+c", "ctrl+q", "ctrl+p")
            assert field.field.value == ""
            assert not opened.sees("Quit when")
            assert not control.cancel_requested
            assert not opened.closed

            # Asked again, now with the wish to stop the run.
            opened.app.post_message(DesktopShutdownRequested(cancel_write=True))
            await opened.until(lambda: control.cancel_requested, "the run to be stopped")
            assert not opened.closed

            opened.app.end_run(None)
            await opened.until(lambda: opened.closed, "the desk to close")

    asyncio.run(run())


class Counts(DeskScreen[None]):
    """A screen with a key of its own."""

    BINDINGS = [Binding("f5", "count", "count")]
    count = 0

    def compose(self) -> ComposeResult:
        yield Static("The counter")
        yield Footer(show_command_palette=False)

    def action_count(self) -> None:
        self.count += 1


class CountsInDialog(DeskDialog[None], Counts):
    """The same as a dialog."""


@pytest.mark.parametrize("kind", [Counts, CountsInDialog])
def test_a_shutdown_request_stops_the_own_keys_of_a_screen(
    kind: type[Counts] | type[CountsInDialog],
) -> None:
    async def run() -> None:
        async with desk() as opened:
            screen = kind()
            await opened.show(screen)
            await opened.press("f5")
            assert screen.count == 1
            assert opened.sees("f5 count")

            assert opened.app.begin_run() is not None
            opened.app.post_message(DesktopShutdownRequested())
            await opened.until(lambda: screen.disabled, "the desk to be locked")
            await opened.press("f5")
            assert screen.count == 1

            # Also on a screen that a background job opens now.
            later = kind()
            await opened.show(later)
            await opened.press("f5")
            assert later.count == 0

            opened.app.end_run(None)
            await opened.until(lambda: opened.closed, "the desk to close")

    asyncio.run(run())


def test_a_shutdown_request_stops_the_keys_of_the_list_that_has_the_focus() -> None:
    sheets = ChoiceRow(
        key="sheets", label="Shards", value="3", changed=False, can_go_down=True, can_go_up=True
    )
    values = ValueList()
    values.rows = (sheets,)
    button = LoudButton("Review pages")

    async def run() -> None:
        async with stand(values, button) as opened:
            app, screen = opened.desk.app, opened.screen
            colours = app.get_css_variables()
            assert button.styles.background.hex == colours["accent"]
            await opened.press("right")
            assert len(screen.heard(ValueRow.Changed)) == 1
            assert opened.desk.sees("←→ change")

            assert app.begin_run() is not None
            app.post_message(DesktopShutdownRequested())
            await opened.desk.until(lambda: screen.disabled, "the desk to be locked")
            await opened.press("right", "enter")
            assert len(screen.heard(ValueRow.Changed)) == 1
            assert not opened.desk.sees("←→ change")
            # The button looks as if it can't be pressed, too.
            assert button.styles.background.hex == colours["line"]

            app.end_run(None)
            await opened.desk.until(lambda: opened.desk.closed, "the desk to close")

    asyncio.run(run())


def test_a_shutdown_request_in_a_small_window_also_locks_what_appears_later() -> None:
    async def run() -> None:
        async with desk() as opened:
            field = Field()
            await opened.show(field)
            await opened.resize(80, 24)
            assert opened.app.begin_run() is not None
            message = opened.app.screen
            opened.app.post_message(DesktopShutdownRequested())
            await opened.until(lambda: message.disabled, "the desk to be locked")

            await opened.resize(*USUAL_WINDOW)
            assert opened.sees("The field")
            await opened.type("lost")
            assert field.field.value == ""

            opened.app.end_run(None)
            await opened.until(lambda: opened.closed, "the desk to close")

    asyncio.run(run())


def test_a_run_past_the_point_of_no_return_is_finished_before_the_desk_closes() -> None:
    async def run() -> None:
        async with desk() as opened:
            control = opened.app.begin_run()
            assert control is not None
            control.begin_commit()
            opened.app.post_message(DesktopShutdownRequested(cancel_write=True))
            await opened.until(lambda: opened.app.screen.disabled, "the desk to be locked")
            assert not control.cancel_requested
            assert not opened.closed

            opened.app.end_run(DONE)
            await opened.until(lambda: opened.closed, "the desk to close")
            assert opened.result is DONE

    asyncio.run(run())


class Fails(ModalScreen[None]):
    BINDINGS = [("x", "fail", "fail")]

    def action_fail(self) -> None:
        passphrase = SECRET
        raise RuntimeError(f"unexpected failure after {len(passphrase)} characters")


def test_a_crash_report_holds_no_values(capsys: pytest.CaptureFixture[str]) -> None:
    async def run() -> None:
        async with desk() as opened:
            await opened.show(Fails())
            await opened.press("x")

    with pytest.raises(RuntimeError, match="unexpected failure"):
        asyncio.run(run())
    report = capsys.readouterr().err
    assert "RuntimeError: unexpected failure after 28 characters" in report
    # The name alone: a long path of the checkout wraps the line right before it.
    assert "action_fail" in report
    assert SECRET not in report
    assert "locals" not in report
