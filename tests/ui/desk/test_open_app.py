"""What the app itself does around its screens: notices."""

from __future__ import annotations

from pathlib import Path

from tests.support.desk import desk
from tests.support.desk_backup import on_the_desk


@on_the_desk
async def test_the_notice_about_a_broken_settings_file_does_not_lie_over_settings(
    tmp_path: Path,
) -> None:
    broken = tmp_path / "config.toml"
    broken.write_text("this is not a settings file")
    async with desk(settings_file=broken) as opened:
        await opened.until(lambda: opened.sees("You see the built-in"), "the notice")
        await opened.press("comma")
        # Settings says it itself, at its top.
        await opened.until(lambda: opened.sees("so these are the built-in"), "Settings")
        await opened.settle()
        assert not opened.sees("You see the built-in")
