"""Where the memories float in the brain dashboard. Pure functions: the same facts give the same picture.

Every speaker has a lobe, a ball around an anchor. The owner alone gets the whole space; with guests, the owner's is right of
the centre and theirs are on a tilted ring around the origin. In a lobe every group of facts (their category) has a place of its
own, always the same one. Inside a group, the first three principal components of the fact embeddings are the
coordinates, so facts about similar things float near each other; those that would lie on top of each other are pushed apart
a little. Coordinates are about -1..1.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
import hashlib
import math

import numpy as np

from core.memory import OWNER

OWNER_ANCHOR = (0.25, 0.0, 0.0)
RING_RADIUS = 0.6
RING_TILT = math.radians(35)  # so that the ring never looks like a line while the camera goes around
LOBE_RADIUS = 0.35  # one of several
WHOLE_RADIUS = 0.95  # the only one
GROUP_AT = 0.68  # how far from the middle of the lobe the groups are, and how large they are, as shares of its radius
GROUP_RADIUS = 0.3
_LOW = -1 / 3  # four directions as far apart as possible, then their opposites: a new group does not move the others
_CORNERS = ((0.943, _LOW, 0.0), (-0.471, _LOW, 0.816), (-0.471, _LOW, -0.816), (0.0, 1.0, 0.0))
DIRECTIONS = _CORNERS + tuple((-x, -y, -z) for x, y, z in _CORNERS)
MIN_FOR_PCA = 3
MIN_GAP = 0.17  # between two facts, as a share of the lobe's radius and as long as there is room
SPREAD_STEPS = 12
NEIGHBOURS = 2
NEIGHBOUR_DISTANCE = 0.45
NEIGHBOUR_WEIGHT = 0.4
EDGES_PER_NODE = 3

Position = tuple[float, float, float]


def anchors(guests: Sequence[str]) -> dict[str, Position]:
    """The centre of each lobe. The order of ``guests`` decides the place; one guest alone is opposite the owner."""
    placed: dict[str, Position] = {OWNER: OWNER_ANCHOR}
    for n, speaker in enumerate(guests):
        angle = 2 * math.pi * (n + 0.5) / len(guests)
        y = RING_RADIUS * math.sin(angle)
        placed[speaker] = (RING_RADIUS * math.cos(angle), y * math.cos(RING_TILT), y * math.sin(RING_TILT))
    return placed


def scattered(entry_id: int, radius: float) -> np.ndarray:
    """A place in a ball for a fact without a usable embedding: random, but always the same for the same id."""
    digest = hashlib.sha256(f"mem:{entry_id}".encode()).digest()
    a, b, c = (int.from_bytes(digest[i : i + 8], "big") / 2**64 for i in (0, 8, 16))
    height, angle = 2 * a - 1, 2 * math.pi * b
    flat = math.sqrt(1 - height * height)
    return np.array([flat * math.cos(angle), flat * math.sin(angle), height]) * (radius * c ** (1 / 3))


def principal_offsets(vectors: np.ndarray, radius: float) -> np.ndarray | None:
    """The rows of ``vectors`` in three dimensions, within ``radius`` of 0. None if they are all the same."""
    centred = vectors - vectors.mean(axis=0)
    _, _, axes = np.linalg.svd(centred, full_matrices=False)
    axes = axes[:3]
    # An axis may as well point the other way. Its largest part is made positive, so that it never flips.
    largest = axes[np.arange(len(axes)), np.abs(axes).argmax(axis=1)]
    coords = centred @ (axes * np.where(largest < 0, -1.0, 1.0)[:, None]).T
    coords = np.pad(coords, ((0, 0), (0, 3 - coords.shape[1])))
    furthest = float(np.linalg.norm(coords, axis=1).max())
    return coords * (radius / furthest) if furthest > 1e-6 else None


def spread_out(offsets: np.ndarray, radius: float) -> np.ndarray:
    """Push apart the points of a lobe that nearly cover each other, without leaving the lobe."""
    count = len(offsets)
    gap = radius * min(MIN_GAP, 1 / count ** (1 / 3))
    at = offsets.copy()
    for _ in range(SPREAD_STEPS):
        apart = at[:, None] - at[None, :]
        distances = np.linalg.norm(apart, axis=2)
        np.fill_diagonal(distances, np.inf)
        if distances.min(initial=np.inf) >= gap:
            break
        push = np.clip(gap - distances, 0.0, None) / 2
        at += (apart * (push / np.maximum(distances, 1e-9))[:, :, None]).sum(axis=1)
        at *= np.minimum(1.0, radius / np.maximum(np.linalg.norm(at, axis=1), 1e-9))[:, None]
    return at


def lay_out(
    facts: Iterable[tuple[int, str]], embeddings: Mapping[int, Sequence[float]], guests: Sequence[str],
    groups: Mapping[int, int] | None = None,
) -> dict[int, Position]:
    """A position for every ``(id, speaker_id)``. ``guests`` are the guests among the speakers, in the ring's order.

    ``groups``: which group a fact is in, as an index of ``DIRECTIONS``. One without a group is in the middle.
    """
    groups = groups or {}
    lobes: dict[str, list[int]] = {}
    for entry_id, speaker in sorted(facts):
        lobes.setdefault(speaker, []).append(entry_id)
    places = anchors(guests)
    if len(lobes) == 1:
        places[next(iter(lobes))] = (0.0, 0.0, 0.0)
    radius = WHOLE_RADIUS if len(lobes) == 1 else LOBE_RADIUS
    positions: dict[int, Position] = {}
    for speaker, ids in lobes.items():
        members: dict[int | None, list[int]] = {}
        for entry_id in ids:
            members.setdefault(groups.get(entry_id), []).append(entry_id)
        offsets: dict[int, np.ndarray] = {}
        for group, some in members.items():
            size = radius if len(members) == 1 else radius * GROUP_RADIUS
            middle = np.zeros(3)
            if len(members) > 1 and group is not None:
                middle = np.array(DIRECTIONS[group % len(DIRECTIONS)]) * (radius * GROUP_AT)
            known = [i for i in some if i in embeddings and np.isfinite(embeddings[i]).all()]
            found = None
            if len(known) >= MIN_FOR_PCA:
                found = principal_offsets(np.array([embeddings[i] for i in known], dtype=np.float64), size)
            flat = dict(zip(known, found)) if found is not None else {}
            offsets.update({i: middle + (flat[i] if i in flat else scattered(i, size)) for i in some})
        spread = spread_out(np.array([offsets[i] for i in ids]), radius)
        for entry_id, at in zip(ids, np.clip(spread + np.array(places[speaker]), -1.0, 1.0)):
            x, y, z = (round(float(value), 4) for value in at)
            positions[entry_id] = (x, y, z)
    return positions


def neighbours(facts: Iterable[tuple[int, str]], positions: Mapping[int, Position]) -> list[tuple[int, int]]:
    """Pairs ``(lower id, higher id)`` of close facts of one speaker, the closest pair first."""
    lobes: dict[str, list[int]] = {}
    for entry_id, speaker in sorted(facts):
        lobes.setdefault(speaker, []).append(entry_id)
    pairs: dict[tuple[int, int], float] = {}
    for ids in lobes.values():
        if len(ids) < 2:
            continue
        at = np.array([positions[i] for i in ids])
        distances = np.linalg.norm(at[:, None] - at[None, :], axis=2)
        np.fill_diagonal(distances, np.inf)
        nearest = np.argsort(distances, axis=1, kind="stable")[:, :NEIGHBOURS]
        for row, columns in enumerate(nearest):
            for column in columns:
                distance = float(distances[row, column])
                if distance < NEIGHBOUR_DISTANCE:
                    pairs[min(ids[row], ids[column]), max(ids[row], ids[column])] = distance
    return sorted(pairs, key=lambda pair: (pairs[pair], pair))
