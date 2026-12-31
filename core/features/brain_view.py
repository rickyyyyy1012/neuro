"""How the user has set up the brain page: its look, 2D or 3D, where memories were dragged to, and the saved looks.

All of it is in ``memory/brain_view.json``, which only the service writes, so the desktop app and a browser show the same. What
is not in the file is as it was designed, so no file at all means the page as it always was. It says nothing about the memories
except their ids.

Nothing from a request or the file is taken as it is: ``clean_view`` keeps what the page can use and drops the rest.
"""

from __future__ import annotations

from collections.abc import Mapping
import json
import math
from pathlib import Path
import re
from typing import Any

from core.files import read_if_there, replace_text
from core.history import one_line

VIEW_NAME = "brain_view.json"
VERSION = 1
MODES = {"3d": 3, "2d": 2}  # how many numbers a place has
# Each dial multiplies what was designed, so 1 is the design. The page has the same ranges on its sliders (``DIALS`` in logic.mjs).
DIALS = {"dots": (0.4, 2.5), "lines": (0.0, 2.5), "text": (0.7, 1.8), "glow": (0.0, 2.0), "dust": (0.0, 2.0), "spin": (0.0, 4.0)}
FURTHEST = 1.2  # as REACH in cloud.js
MAX_PLACES = 2000  # of each mode: more than the page shows, because a forgotten memory can come back
MAX_GROUPS = 60
MAX_PRESETS = 12
NAME_CHARS = 40
_NODE_ID = re.compile(r"mem:[0-9]{1,18}")
_COLOR = re.compile(r"#[0-9a-fA-F]{6}")


def _mapping(raw: object) -> Mapping[Any, Any]:
    return raw if isinstance(raw, Mapping) else {}


def _number(raw: object, low: float, high: float) -> float | None:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw):
        return None
    return round(min(high, max(low, float(raw))), 4)


def clean_look(raw: object) -> dict[str, Any]:
    """Only what differs from the design: dials, ``glow_on``, ``labels_on``, and the ``colors`` and ``names`` of groups."""
    given = _mapping(raw)
    look: dict[str, Any] = {}
    for dial, (low, high) in DIALS.items():
        value = _number(given.get(dial), low, high)
        if value is not None and value != 1:
            look[dial] = value
    look.update({switch: given[switch] for switch in ("glow_on", "labels_on") if isinstance(given.get(switch), bool)})
    colors = {
        group: color.upper() for group, color in _mapping(given.get("colors")).items()
        if isinstance(group, str) and isinstance(color, str) and _COLOR.fullmatch(color)
    }
    names = {
        group: one_line(name, NAME_CHARS) for group, name in _mapping(given.get("names")).items()
        if isinstance(group, str) and isinstance(name, str) and name.strip()
    }
    for key, values in (("colors", colors), ("names", names)):
        if values:
            look[key] = dict(list(values.items())[:MAX_GROUPS])
    return look


def clean_places(raw: object) -> dict[str, dict[str, list[float]]]:
    """Where memories were dragged to, for each mode. The newest are kept if there are too many."""
    places: dict[str, dict[str, list[float]]] = {}
    for mode, size in MODES.items():
        found: dict[str, list[float]] = {}
        for node_id, at in _mapping(_mapping(raw).get(mode)).items():
            if not isinstance(node_id, str) or not _NODE_ID.fullmatch(node_id) or not isinstance(at, list) or len(at) != size:
                continue
            numbers = [number for value in at if (number := _number(value, -FURTHEST, FURTHEST)) is not None]
            if len(numbers) == size:
                found[node_id] = numbers
        places[mode] = dict(list(found.items())[-MAX_PLACES:])
    return places


def clean_presets(raw: object) -> list[dict[str, Any]]:
    """The saved looks, one for each name: ``{"name", "flat", "look"}``. A later one replaces an earlier one with its name."""
    presets: dict[str, dict[str, Any]] = {}
    for item in raw if isinstance(raw, list) else ():
        preset = _mapping(item)
        name = preset.get("name")
        name = one_line(name, NAME_CHARS) if isinstance(name, str) else ""
        if name:
            presets[name.casefold()] = {"name": name, "flat": preset.get("flat") is True, "look": clean_look(preset.get("look"))}
    return list(presets.values())[:MAX_PRESETS]


def clean_view(raw: object) -> dict[str, Any]:
    given = _mapping(raw)
    return {
        "version": VERSION, "flat": given.get("flat") is True, "look": clean_look(given.get("look")),
        "places": clean_places(given.get("places")), "presets": clean_presets(given.get("presets")),
    }


class BrainView:
    """The file, kept in memory while nothing else has changed it (a restored backup does)."""

    def __init__(self, memory_dir: Path) -> None:
        self.path = memory_dir / VIEW_NAME
        self._kept: tuple[str, dict[str, Any]] | None = None

    def revision(self) -> str:
        """Another one after each change, "" without a file. The page asks for the view only when this is new."""
        try:
            stat = self.path.stat()
        except OSError:
            return ""
        return f"{stat.st_mtime_ns}-{stat.st_size}"

    def read(self) -> dict[str, Any]:
        """OSError if the file is in use: it is there, so it must not be taken for none."""
        revision = self.revision()
        if self._kept is None or self._kept[0] != revision:
            try:
                raw = json.loads(read_if_there(self.path, errors="replace") or "null")
            except (ValueError, RecursionError):  # damaged: it is only a look, so the design is shown and the next change replaces it
                raw = None
            self._kept = revision, clean_view(raw)
        return self._kept[1]

    def change(self, patch: Mapping[str, Any]) -> str:
        """Replace the parts that are in ``patch`` and leave the others, so that two open pages do not undo each other's work."""
        parts = {key: patch[key] for key in ("flat", "look", "places", "presets") if key in patch}
        new = clean_view({**self.read(), **parts})
        if new != self.read():
            replace_text(self.path, json.dumps(new, ensure_ascii=False))
            self._kept = self.revision(), new
        return self.revision()
