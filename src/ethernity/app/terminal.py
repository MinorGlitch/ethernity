"""Start the desk in the current terminal."""

import os

from ethernity.app import bootstrap
from ethernity.app.desk.app import DeskApp
from ethernity.app.desk.first_setup import NO_SETUP_ENV
from ethernity.app.desk.update_check import NO_UPDATE_CHECK_ENV, UpdateCheck
from ethernity.app.terminal_colours import ask_terminal
from ethernity.config import migrate_existing_user_config


def main() -> None:
    migrate_existing_user_config()
    try:
        app = DeskApp(
            updates=None if os.environ.get(NO_UPDATE_CHECK_ENV) else UpdateCheck(),
            setup=not os.environ.get(NO_SETUP_ENV),
            terminal=ask_terminal,
        )
    except KeyboardInterrupt:
        # A slow terminal can take seconds to tell its colours. Nothing has started by then.
        raise SystemExit(130) from None
    bootstrap.run_app(app)
