"""A real ``--web`` server whose tabs are each a desk in the middle of a write."""

from __future__ import annotations

import sys
from pathlib import Path

from ethernity.app import browser

APP = Path(__file__).with_name("desk_terminal_write_app.py")

browser.run_browser(open_browser=False, command=[sys.executable, str(APP), *sys.argv[1:]])
