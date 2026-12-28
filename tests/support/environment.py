# Copyright (C) 2026 Alex Stoyanov
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License along with this program.
# If not, see <https://www.gnu.org/licenses/>.

from __future__ import annotations

import os
from pathlib import Path

__all__ = ["app_folders", "home_environment"]


def app_folders(home: Path) -> dict[str, str]:
    """The environment that keeps the settings, cache and state of the app in this home folder.

    Without it a folder that the environment of the developer names would win over the home folder,
    and Windows would not ask the environment for the home folder at all.
    """
    return {
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "XDG_STATE_HOME": str(home / ".local" / "state"),
        # What platformdirs asks for on Windows, for the cache, the state and the logs.
        "WIN_PD_OVERRIDE_LOCAL_APPDATA": str(home / "AppData" / "Local"),
    }


def home_environment(home: Path) -> dict[str, str]:
    """Build cross-platform home-directory environment overrides for a test.

    They hold for this process and for the programs that a test starts, and move the settings,
    cache, state and logs of the app into this home folder too.
    """
    environment = {"HOME": str(home), "USERPROFILE": str(home), **app_folders(home)}
    drive, tail = os.path.splitdrive(str(home))
    if drive:
        environment["HOMEDRIVE"] = drive
        environment["HOMEPATH"] = tail or "\\"
    return environment
