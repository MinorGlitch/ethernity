"""Where the colours of the desk come from: a ready-made theme, a file, or the terminal.

All of them are a few named colours. ``look.theme_of`` makes the many colours of the desk from
them. A ready-made theme is a file like those of the user, in the resources of the app.
"""

from __future__ import annotations

import re
import stat
import sys
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import NamedTuple

from ethernity.app.desk.shown_text import shown_text
from ethernity.config.paths import RESOURCES_ROOT

USUAL = "ethernity"
READY_MADE = ("catppuccin", "catppuccin-latte", "gruvbox", "nord", "tokyo-night")
TERMINAL = "terminal"
# Whether a terminal here can be asked for its colours, so that this theme can be offered.
TERMINAL_CAN_BE_ASKED = sys.platform != "win32"

_READY_MADE_FOLDER = RESOURCES_ROOT / "themes"
# A file with a dozen colours is far smaller, and reading a larger one can take seconds.
_LARGEST_FILE = 16 * 1024
# How many letters of a name or a reason a notice has room for.
_MOST_LETTERS = 80


class ThemeError(ValueError):
    """Why a theme can't be used, in words for the user."""


class Palette(NamedTuple):
    """The colours of a theme, as #rrggbb. Without one of the later ones it is the usual one."""

    background: str
    foreground: str
    red: str | None = None
    orange: str | None = None
    green: str | None = None
    cyan: str | None = None
    blue: str | None = None
    magenta: str | None = None
    accent: str | None = None
    # What the logo goes over to, from the accent.
    second: str | None = None
    # The colour of a signing key.
    key: str | None = None


_HEX = re.compile(r"#[0-9a-fA-F]{6}")
# What stands in for a colour that a file leaves out: the first of these that it has. The numbers
# are those of the colours of a terminal. Never a colour of another meaning: a red must not stand
# for something that went well.
_INSTEAD: dict[str, tuple[str, ...]] = {
    "red": ("color1",),
    "orange": ("yellow", "color3"),
    "green": ("color2",),
    "cyan": ("color6",),
    "blue": ("color4",),
    "magenta": ("color5",),
    "accent": ("blue", "color4"),
    "second": ("purple", "magenta", "color5"),
    "key": ("yellow", "purple", "color3"),
}


def from_colours(colours: Mapping[str, object]) -> Palette:
    """Make a palette from named colours. ThemeError says which one is missing or wrong."""

    def named(name: str) -> str | None:
        found = next((one for one in (name, *_INSTEAD.get(name, ())) if one in colours), None)
        if found is None:
            return None
        value = colours[found]
        if not isinstance(value, str) or not _HEX.fullmatch(value):
            raise ThemeError(f"{found} must look like #1e1e2e")
        return value

    background, foreground, *others = map(named, Palette._fields)
    if background is None or foreground is None:
        raise ThemeError(f"{'background' if background is None else 'foreground'} is missing")
    return Palette(background, foreground, *others)


def from_file(path: Path) -> Palette:
    # Reading a pipe or a device might never end.
    if not stat.S_ISREG(path.stat().st_mode):
        raise ThemeError("it is not a file")
    with path.open("rb") as file:
        content = file.read(_LARGEST_FILE + 1)
    if len(content) > _LARGEST_FILE:
        raise ThemeError("it is too large")
    try:
        return from_colours(tomllib.loads(content.decode("utf-8-sig")))
    except UnicodeDecodeError:
        raise ThemeError("it is not text") from None
    except RecursionError:
        raise ThemeError("it is nested too deeply") from None


def find(name: str, folder: Path) -> Palette:
    """Find a ready-made theme, or one of the user's in ``folder``. ThemeError says why not."""

    missing = f"There is no theme {_shortened(name)}, so this is the usual look."
    if not _is_file_name(name):
        raise ThemeError(missing)
    path = folder / f"{name}.toml"
    if _is_ours(name):
        path = _READY_MADE_FOLDER / f"{name.lower()}.toml"
    try:
        return from_file(path)
    except FileNotFoundError:
        raise ThemeError(missing) from None
    except (OSError, ValueError) as error:
        reason = (error.strerror if isinstance(error, OSError) else None) or str(error)
        raise ThemeError(
            f"The theme {_shortened(name)} can't be used: {_shortened(reason)}."
        ) from error


def _shortened(words: str) -> str:
    shown = shown_text(words)
    return shown if len(shown) <= _MOST_LETTERS else f"{shown[: _MOST_LETTERS - 3]}..."


def names(folder: Path | None = None, *, terminal_theme: bool = True) -> tuple[str, ...]:
    """The themes to choose from: ours, that of the terminal, and the files in a folder."""

    own: list[str] = []
    if folder is not None:
        try:
            own = sorted(
                path.stem
                for path in folder.iterdir()
                if path.suffix == ".toml" and _can_be_chosen(path.stem) and path.is_file()
            )
        except OSError:
            # Most people have no such folder.
            own = []
    return (USUAL, *READY_MADE, *((TERMINAL,) if terminal_theme else ()), *own)


def _can_be_chosen(name: str) -> bool:
    taken = name.lower() in (USUAL, TERMINAL) or _is_ours(name)
    return not taken and _is_file_name(name)


def _is_ours(name: str) -> bool:
    return name.lower() in READY_MADE


def _is_file_name(name: str) -> bool:
    """Whether this can be the name of a theme, and not a way into another folder."""

    plain = name.isprintable() and name == name.strip() and not name.startswith(".")
    return bool(name) and plain and Path(name).name == name


__all__ = [
    "READY_MADE",
    "TERMINAL",
    "TERMINAL_CAN_BE_ASKED",
    "USUAL",
    "Palette",
    "ThemeError",
    "find",
    "from_colours",
    "from_file",
    "names",
]
