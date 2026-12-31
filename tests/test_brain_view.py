"""How the brain page is set up: what is kept, what is dropped, and that two pages do not undo each other's work."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import pytest

from core.backups import MEMORY_FILES
from core.features import brain_view
from core.features.brain_view import BrainView, clean_view
from test_brain_ui import feature, serving

DESIGN = {"version": 1, "flat": False, "look": {}, "places": {"3d": {}, "2d": {}}, "presets": []}


@pytest.mark.parametrize("raw", [None, [], "x", 7, {}, {"flat": 1, "look": [], "places": 3, "presets": {}}, {"places": {"3d": []}, "look": {"colors": 1}}])
def test_what_makes_no_sense_is_the_design(raw: Any) -> None:
    assert clean_view(raw) == DESIGN


def test_only_what_the_page_can_use_is_kept() -> None:
    look = {
        "dots": 99, "lines": -1, "text": 1, "glow": True, "dust": math.nan, "spin": "2", "glow_on": False, "labels_on": "no", "evil": 1,
        "colors": {"food": "#aabbcc", "x": "red", "y": "#12345", 7: "#112233"}, "names": {"food": " My \n food ", "x": " ", "y": 3, "z": "a" * 99},
    }
    assert clean_view({"look": look})["look"] == {
        "dots": 2.5, "lines": 0.0, "glow_on": False, "colors": {"food": "#AABBCC"}, "names": {"food": "My food", "z": "a" * 40},
    }
    places = {"3d": {"mem:1": [0.12345, 9, -9], "mem:2": [1, 2], "x": [0, 0, 0], "mem:3": [0, 0, math.inf]}, "2d": {"mem:1": [0, 0.5]}, "4d": {}}
    assert clean_view({"places": places})["places"] == {"3d": {"mem:1": [0.1235, 1.2, -1.2]}, "2d": {"mem:1": [0.0, 0.5]}}
    presets = [{"name": "Night", "look": {"dots": 2}}, {"name": " "}, 7, {"look": {}}, {"name": "night", "flat": True, "look": {"glow": 1.5}}]
    assert clean_view({"presets": presets})["presets"] == [{"name": "night", "flat": True, "look": {"glow": 1.5}}]


def test_there_is_a_limit_to_everything() -> None:
    view = clean_view({
        "look": {"names": {str(n): "a" for n in range(999)}}, "places": {"2d": {f"mem:{n}": [0, 0] for n in range(5000)}},
        "presets": [{"name": str(n)} for n in range(99)],
    })
    assert (len(view["look"]["names"]), len(view["presets"])) == (brain_view.MAX_GROUPS, brain_view.MAX_PRESETS)
    assert len(view["places"]["2d"]) == brain_view.MAX_PLACES and "mem:4999" in view["places"]["2d"]  # the last ones


def test_a_change_leaves_the_other_parts_alone(tmp_path: Path) -> None:
    one, other = BrainView(tmp_path), BrainView(tmp_path)
    assert one.read() == DESIGN and one.revision() == "" and not list(tmp_path.iterdir())
    first = one.change({"flat": True})
    assert first and other.change({"look": {"dots": 2}}) != first
    assert one.read() == {**DESIGN, "flat": True, "look": {"dots": 2.0}}
    before = one.revision()
    assert one.change({"flat": True, "unknown": 1}) == before  # nothing new, nothing written


def test_a_damaged_file_is_the_design_and_the_next_change_replaces_it(tmp_path: Path) -> None:
    view = BrainView(tmp_path)
    for text in ("{", "[1]", "\ufeff{}", "[" * 100_000):
        view.path.write_text(text, encoding="utf-8")
        assert view.read() == DESIGN
    view.change({"flat": True})
    assert json.loads(view.path.read_text(encoding="utf-8"))["flat"] is True


async def test_the_page_loads_and_saves_it(tmp_path: Path) -> None:
    ui = feature(tmp_path)
    async with serving(ui) as (session, token, base):
        async with session.get("/brain/view") as r:
            assert await r.json() == {"revision": "", "view": DESIGN}
        async with session.post("/brain/view", json={"look": {"names": {"food": "Yum"}}}) as r:
            answer = await r.json()
        assert answer["ok"] and answer["revision"]
        async with session.get("/brain/data") as r:
            assert (await r.json())["view_revision"] == answer["revision"]
        async with session.post(f"/brain/view?token={token}", json={"flat": True}) as r:
            assert (r.status, await r.json()) == (400, {"error": "token_in_address"})
        async with session.get("/brain/view", headers={"Authorization": "Bearer wrong"}) as r:
            assert r.status == 401


async def test_a_file_that_is_in_use_is_not_taken_for_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ui = feature(tmp_path)
    ui.view.change({"flat": True})
    ui.view._kept = None

    def in_use(*_args: Any, **_kw: Any) -> str:
        raise PermissionError

    async with serving(ui) as (session, *_):
        with monkeypatch.context() as patch:
            patch.setattr(brain_view, "read_if_there", in_use)
            async with session.post("/brain/view", json={"look": {"dots": 2}}) as r:
                assert (r.status, await r.json()) == (503, {"error": "view_in_use"})
        async with session.get("/brain/view") as r:
            assert (await r.json())["view"]["flat"] is True


def test_it_is_in_the_backups() -> None:
    assert brain_view.VIEW_NAME in MEMORY_FILES


def test_the_page_has_the_same_dials_and_ranges() -> None:
    logic = (Path(brain_view.__file__).parent / "brain_ui_assets" / "logic.mjs").read_text(encoding="utf-8")
    for key, (low, high) in brain_view.DIALS.items():
        assert f'key: "{key}"' in logic
        part = logic.split(f'key: "{key}"', 1)[1].split("}", 1)[0]
        assert [float(part.split(f"{name}: ", 1)[1].split(",")[0]) for name in ("low", "high")] == [low, high], key
