"""Run every scene once and catch duplicate or orphaned baselines."""

from collections import Counter
from importlib import import_module
from pkgutil import iter_modules

import pytest

from tests.support.snapshots import SNAPSHOTS, Picture, check_picture
from tests.visual import scenes


def _pictures() -> list[Picture]:
    pictures = []
    for module in iter_modules(scenes.__path__, scenes.__name__ + "."):
        group = import_module(module.name).PICTURES
        assert group, module.name
        pictures.extend(group)
    return pictures


PICTURES = _pictures()


def test_each_picture_has_one_owner_and_each_owner_its_picture() -> None:
    approved = Counter(
        path.name
        for path in SNAPSHOTS.glob("desk-*.svg")
        if not path.name.endswith(".received.svg")
    )
    assert approved
    assert Counter(picture.file for picture in PICTURES) == approved


@pytest.mark.parametrize("picture", PICTURES, ids=str)
async def test_snapshot(picture: Picture, update_tui_snapshots: bool) -> None:
    await check_picture(picture, update=update_tui_snapshots)
