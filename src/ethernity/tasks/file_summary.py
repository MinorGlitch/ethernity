from __future__ import annotations

import unicodedata
from pathlib import Path, PurePath

_ZERO_WIDTH_CATEGORIES = frozenset({"Mn", "Me", "Mc", "Cf"})
_ZERO_WIDTH_JOINER = "\u200d"
_EMOJI_PRESENTATION = "\ufe0f"
_SOFT_HYPHEN = "\u00ad"


def display_path(path: PurePath | str, *, max_chars: int = 56) -> str:
    """Shorten a native path for display without resolving it on disk.

    ``max_chars`` counts terminal cells, so wide characters use two.
    """
    if max_chars <= 0:
        return ""
    text = str(path)
    home = Path.home()
    try:
        relative = type(home)(path).relative_to(home)
    except ValueError:
        pass
    else:
        text = str(type(home)("~") / relative)
    if _cell_width(text) <= max_chars:
        return text
    if max_chars <= 3:
        return "." * max_chars

    separator = "/" if "/" in text else "\\"
    parts = text.split(separator)
    if len(parts) >= 3:
        prefix = separator.join(parts[:2])
        suffix = separator.join(parts[-2:])
        shortened = f"{prefix}{separator}...{separator}{suffix}"
        if _cell_width(shortened) <= max_chars:
            return shortened

    keep_total = max_chars - 3
    prefix_keep = keep_total // 2
    suffix_keep = keep_total - prefix_keep
    return f"{_leading_cells(text, prefix_keep)}...{_trailing_cells(text, suffix_keep)}"


def _cell_width(text: str) -> int:
    if text.isascii():
        return len(text)
    return sum(cells for _, cells in _displayed_characters(text))


def _leading_cells(text: str, width: int) -> str:
    """Return the whole characters that fit in ``width`` cells at the start."""
    kept = []
    for character, cells in _displayed_characters(text):
        if cells > width:
            break
        kept.append(character)
        width -= cells
    return "".join(kept)


def _trailing_cells(text: str, width: int) -> str:
    """Return the whole characters that fit in ``width`` cells at the end."""
    kept = []
    for character, cells in reversed(_displayed_characters(text)):
        if cells > width:
            break
        kept.append(character)
        width -= cells
    return "".join(reversed(kept))


def _displayed_characters(text: str) -> list[tuple[str, int]]:
    """Split text into characters as a terminal shows them, with their width in cells.

    Accents, joined emoji and decomposed Hangul stay with the character they modify.
    """
    characters: list[tuple[str, int]] = []
    for codepoint in text:
        cells = _codepoint_width(codepoint)
        if characters:
            previous, previous_cells = characters[-1]
            if codepoint == _EMOJI_PRESENTATION:
                characters[-1] = (previous + codepoint, 2)
                continue
            if cells == 0 or previous.endswith(_ZERO_WIDTH_JOINER):
                characters[-1] = (previous + codepoint, previous_cells)
                continue
        characters.append((codepoint, cells))
    return characters


def _codepoint_width(codepoint: str) -> int:
    if codepoint.isascii() or codepoint == _SOFT_HYPHEN:
        return 1
    if (
        unicodedata.category(codepoint) in _ZERO_WIDTH_CATEGORIES
        or "\u1160" <= codepoint <= "\u11ff"  # Vowels and finals of decomposed Hangul.
        or "\U0001f3fb" <= codepoint <= "\U0001f3ff"  # Emoji skin tones.
    ):
        return 0
    return 2 if unicodedata.east_asian_width(codepoint) in {"W", "F"} else 1


def selected_paths_summary(
    *,
    input_paths: list[Path],
    input_dirs: list[Path],
    base_dir: Path | None,
    empty_label: str,
) -> str:
    count = len(input_paths) + len(input_dirs)
    if count == 0:
        return empty_label

    parts = [_selected_count_summary(input_paths, input_dirs)]
    size = _direct_file_size(input_paths, input_dirs)
    if size is None:
        parts.append("size available after backup planning")
    else:
        parts.append(format_bytes(size))
    parts.append(
        f"base folder: {display_path(base_dir)}"
        if base_dir is not None
        else "base folder: automatic"
    )
    return "; ".join(parts)


def format_bytes(value: int) -> str:
    if value == 1:
        return "1 byte"
    return f"{value} bytes"


def format_count(count: int, singular: str, plural: str | None = None) -> str:
    """Format a count without exposing placeholder grammar such as ``file(s)``."""
    noun = singular if count == 1 else plural or f"{singular}s"
    return f"{count} {noun}"


def _selected_count_summary(input_paths: list[Path], input_dirs: list[Path]) -> str:
    if not input_dirs:
        count = len(input_paths)
        noun = "file" if count == 1 else "files"
        return f"{count} {noun} selected"
    count = len(input_paths) + len(input_dirs)
    noun = "path" if count == 1 else "paths"
    return f"{count} {noun} selected"


def _direct_file_size(input_paths: list[Path], input_dirs: list[Path]) -> int | None:
    if input_dirs:
        return None
    total = 0
    for path in input_paths:
        try:
            if not path.is_file():
                return None
            total += path.stat().st_size
        except OSError:
            return None
    return total


def selected_items_summary(file_count: int, folder_count: int, *, separator: str = " and ") -> str:
    parts = []
    if file_count:
        parts.append(format_count(file_count, "file"))
    if folder_count:
        parts.append(format_count(folder_count, "folder"))
    return separator.join(parts) if parts else "Nothing selected"
