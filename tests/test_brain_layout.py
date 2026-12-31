"""Where the memories float in the brain dashboard."""

from __future__ import annotations

import numpy as np
import pytest

from core.features import brain_layout as layout

FACTS = [(n, "owner") for n in range(1, 21)] + [(n, "42") for n in range(21, 31)] + [(31, "7"), (32, "7")]
GUESTS = ["42", "7"]


def vectors(seed: int = 1) -> dict[int, np.ndarray]:
    noise = np.random.default_rng(seed)
    return {entry_id: noise.normal(size=384).astype(np.float32) for entry_id, _ in FACTS}


@pytest.mark.parametrize("embeddings", [vectors(), {}, {n: np.ones(384) for n, _ in FACTS}, {1: np.full(384, np.nan)}])
def test_everybody_stays_in_their_lobe_and_nothing_is_random(embeddings: dict[int, np.ndarray]) -> None:
    positions = layout.lay_out(FACTS, embeddings, GUESTS)
    assert positions == layout.lay_out(list(reversed(FACTS)), dict(reversed(embeddings.items())), GUESTS)
    assert set(positions) == {entry_id for entry_id, _ in FACTS} and len(set(positions.values())) == len(FACTS)
    anchors = layout.anchors(GUESTS)
    for entry_id, speaker in FACTS:
        assert np.linalg.norm(np.subtract(positions[entry_id], anchors[speaker])) <= layout.LOBE_RADIUS + 1e-3
        assert max(map(abs, positions[entry_id])) <= 1


def test_one_person_has_the_whole_space_and_groups_have_places_of_their_own() -> None:
    facts = [(n, "owner") for n in range(1, 25)]
    groups = {n: n % 3 for n, _ in facts if n < 22}  # the last three have none
    embeddings = vectors()
    positions = layout.lay_out(facts, embeddings, [], groups)
    assert positions == layout.lay_out(facts[::-1], embeddings, [], groups)
    at = {n: np.array(place) for n, place in positions.items()}
    middles = [np.mean([at[n] for n in groups if groups[n] == group], axis=0) for group in range(3)]
    for n, group in groups.items():
        assert int(np.argmin([np.linalg.norm(at[n] - middle) for middle in middles])) == group
    assert all(np.linalg.norm(place) <= layout.WHOLE_RADIUS + 1e-3 for place in at.values())
    assert max(np.linalg.norm(place) for place in at.values()) > 2 * layout.LOBE_RADIUS
    assert layout.lay_out(facts, embeddings, [], {1: 99})  # more groups than directions: they share


def test_a_new_group_does_not_move_the_others() -> None:
    facts, places = [(n, "owner") for n in range(1, 13)], {n: n % 2 for n in range(1, 13)}
    before = layout.lay_out(facts, {}, [], places)
    after = layout.lay_out([*facts, (13, "owner")], {}, [], {**places, 13: 2})
    assert max(np.linalg.norm(np.subtract(after[n], before[n])) for n, _ in facts) < 0.15


def test_the_flat_layout_keeps_the_groups_and_the_people_apart() -> None:
    """In 2D nothing can hide behind something else, so what belongs together must not cover what does not."""
    facts = [(n, "owner") for n in range(60)]
    groups = {n: n % 6 for n in range(60)}
    flat = layout.lay_out(facts, {}, [], groups, flat=True)
    assert flat == layout.lay_out(facts[::-1], {}, [], groups, flat=True)
    assert all(len(at) == 2 and np.hypot(*at) <= 1 for at in flat.values())
    middles = [np.mean([flat[n] for n in range(group, 60, 6)], axis=0) for group in range(6)]
    for n, at in flat.items():
        assert int(np.argmin([np.linalg.norm(np.subtract(at, middle)) for middle in middles])) == n % 6

    people = ["1", "2", "3", "4", "5"]
    for count in range(1, 6):
        some = [(100 * i + n, speaker) for i, speaker in enumerate(["owner", *people[:count]]) for n in range(8)]
        placed = layout.lay_out(some, {}, people[:count], flat=True)
        middles = [np.mean([placed[100 * i + n] for n in range(8)], axis=0) for i in range(count + 1)]
        apart = [np.linalg.norm(a - b) for i, a in enumerate(middles) for b in middles[:i]]
        assert min(apart) > layout.flat_guest_radius(count), count


def test_a_new_group_does_not_move_the_others_in_2d() -> None:
    facts = [(n, "owner") for n in range(12)]
    places = {n: n % 2 for n in range(12)}
    before = layout.lay_out(facts, {}, [], places, flat=True)
    after = layout.lay_out([*facts, (13, "owner")], {}, [], {**places, 13: 2}, flat=True)
    assert all(np.linalg.norm(np.subtract(before[n], after[n])) < 0.05 for n in before)


def test_anchors() -> None:
    assert layout.anchors([]) == {"owner": (0.25, 0.0, 0.0)}
    for count in (1, 2, 3, 7):
        placed = layout.anchors([str(n) for n in range(count)])
        guests = [at for speaker, at in placed.items() if speaker != "owner"]
        assert len(set(guests)) == count
        assert all(np.linalg.norm(at) == pytest.approx(0.6) for at in guests)
    assert layout.anchors(["1"])["1"][0] == pytest.approx(-0.6)  # opposite the owner


def test_similar_facts_are_close() -> None:
    noise = np.random.default_rng(3)
    topics = np.eye(384)[:2] * 5
    facts = [(n, "owner") for n in range(10)]
    positions = layout.lay_out(facts, {n: topics[n % 2] + noise.normal(size=384) * 0.05 for n, _ in facts}, [])
    at = np.array([positions[n] for n, _ in facts])
    middle = at[::2].mean(axis=0), at[1::2].mean(axis=0)
    within = max(np.linalg.norm(at[n] - middle[n % 2]) for n in range(10))
    assert np.linalg.norm(middle[0] - middle[1]) > 2 * within
    assert {(a + b) % 2 for a, b in layout.neighbours(facts, positions)} == {0}  # no pair across the topics


def test_an_axis_does_not_depend_on_the_sign_of_the_solver() -> None:
    data = np.array(list(vectors().values()))
    found = layout.principal_offsets(data, 1.0)
    assert found is not None and np.allclose(found, layout.principal_offsets(data[::-1], 1.0)[::-1])


def test_neighbours_are_close_and_of_one_speaker() -> None:
    facts = [(1, "owner"), (2, "owner"), (3, "owner"), (4, "42"), (5, "owner")]
    positions = {1: (0.0, 0.0, 0.0), 2: (0.1, 0.0, 0.0), 3: (0.1, 0.05, 0.0), 4: (0.0, 0.01, 0.0), 5: (0.9, 0.0, 0.0)}
    assert layout.neighbours(facts, positions) == [(2, 3), (1, 2), (1, 3)]
    assert layout.neighbours([], {}) == []
