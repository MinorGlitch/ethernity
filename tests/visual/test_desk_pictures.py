"""Every picture of the desk has one test that owns it, and every test has its picture.

A new file ``test_desk_<name>.py`` with a list ``PICTURES`` is found here by its name.
"""

from __future__ import annotations

from importlib import import_module
from pathlib import Path

import pytest

from tests.support.desk_pictures import SNAPSHOTS, Picture, picture_faults
from tests.support.samples import USUAL_WINDOW, Size


async def _nothing(_size: Size) -> str:
    return ""


def _picture(name: str) -> Picture:
    return Picture(name, USUAL_WINDOW, _nothing)


def test_each_picture_has_one_owner_and_each_owner_its_picture() -> None:
    names = [path.stem for path in Path(__file__).parent.glob("test_desk_*.py")]
    listed = {
        name: import_module(f"tests.visual.{name}").PICTURES
        for name in names
        if name != Path(__file__).stem
    }
    assert listed
    assert picture_faults(listed, SNAPSHOTS) == []


@pytest.mark.parametrize(
    ("listed", "files", "fault"),
    [
        ({"a": ["home"]}, [], "desk-home-120x36.svg is missing"),
        ({"a": ["home"], "b": ["home"]}, ["home"], "desk-home-120x36.svg is listed 2 times"),
        ({"a": ["home"]}, ["home", "old"], "desk-old-120x36.svg belongs to no test"),
        ({"a": ["home"], "b": []}, ["home"], "b lists no picture"),
    ],
)
def test_a_missing_double_or_ownerless_picture_is_named(
    tmp_path: Path, listed: dict[str, list[str]], files: list[str], fault: str
) -> None:
    for name in files:
        (tmp_path / _picture(name).file).touch()
    pictures = {test: [_picture(name) for name in names] for test, names in listed.items()}
    assert picture_faults(pictures, tmp_path) == [fault]


def test_the_old_pictures_and_received_ones_are_not_counted(tmp_path: Path) -> None:
    for name in ("app-backup-120x32.svg", "desk-home-120x36.svg", "desk-home-120x36.received.svg"):
        (tmp_path / name).touch()
    assert picture_faults({"a": [_picture("home")]}, tmp_path) == []
