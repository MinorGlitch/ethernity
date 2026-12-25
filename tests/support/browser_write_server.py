"""Real ``--web`` server whose sessions make a controllable staged write."""

from __future__ import annotations

import sys
from pathlib import Path

from ethernity.app import browser

APP = Path(__file__).with_name("terminal_write_app.py")

browser.app_command = lambda: [sys.executable, str(APP), *sys.argv[1:]]
browser.run_browser(open_browser=False)
