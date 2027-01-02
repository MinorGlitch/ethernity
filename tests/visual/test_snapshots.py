"""Run every scene once and catch duplicate or orphaned baselines."""

from collections import Counter
from importlib import import_module
from pkgutil import iter_modules

import pytest

from tests.support.snapshots import SNAPSHOTS, Scene, check_scene
from tests.visual import scenes


def _all_scenes() -> list[Scene]:
    result = []
    for module in iter_modules(scenes.__path__, scenes.__name__ + "."):
        group = import_module(module.name).SCENES
        assert group, module.name
        result.extend(group)
    return result


SCENES = _all_scenes()


def test_each_picture_has_one_owner_and_each_owner_its_picture() -> None:
    approved = Counter(
        path.name
        for path in SNAPSHOTS.glob("desk-*.svg")
        if not path.name.endswith(".received.svg")
    )
    assert approved
    assert Counter(file for scene in SCENES for file in scene.files) == approved


def _scene_id(scene: Scene) -> str:
    """Keep every checkpoint selectable with -k, including those sharing a mount."""
    w, h = scene.size
    return "+".join(f"desk-{name}-{w}x{h}" for name in (scene.name, *scene.then))


@pytest.mark.parametrize("scene", SCENES, ids=_scene_id)
async def test_snapshot(scene: Scene, update_tui_snapshots: bool) -> None:
    await check_scene(scene, update=update_tui_snapshots)
