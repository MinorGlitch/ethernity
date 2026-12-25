"""The write of desk_terminal_write_app.py, with the blocking Windows pipe reader for its input.

``python desktop_write_app.py <folder> <rendering | saving | idle>``
"""

from __future__ import annotations

import sys
from pathlib import Path

import desk_terminal_write_app
from desktop_pipe_app import WindowsPipeDriver

from ethernity.app.bootstrap import run_app

if __name__ == "__main__":
    desk_terminal_write_app.DIRECTORY = Path(sys.argv[1])
    desk_terminal_write_app.PHASE = sys.argv[2]
    app = desk_terminal_write_app.WriteDesk()
    app.driver_class = WindowsPipeDriver
    run_app(app)
