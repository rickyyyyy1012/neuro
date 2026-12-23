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
    found = layout.principal_offsets(data)
    assert found is not None and np.allclose(found, layout.principal_offsets(data[::-1])[::-1])


def test_neighbours_are_close_and_of_one_speaker() -> None:
    facts = [(1, "owner"), (2, "owner"), (3, "owner"), (4, "42"), (5, "owner")]
    positions = {1: (0.0, 0.0, 0.0), 2: (0.1, 0.0, 0.0), 3: (0.1, 0.05, 0.0), 4: (0.0, 0.01, 0.0), 5: (0.9, 0.0, 0.0)}
    assert layout.neighbours(facts, positions) == [(2, 3), (1, 2), (1, 3)]
    assert layout.neighbours([], {}) == []
