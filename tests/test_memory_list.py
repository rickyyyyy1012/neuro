"""``GET /memory/list``, the facts as a list for the desktop app. Offline, in temporary folders."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, closing
from datetime import timedelta
import json
from pathlib import Path
import sqlite3
from typing import Any

import aiohttp
import pytest

from core.companion_service import CompanionService
from core.config import AppConfig, BrainUISection
from core.fakes import FakeBrain, FakeTTS
from core.features import brain_ui
from core.features._registry import FEATURES, FeatureContext
from core.features.memory_list import MemoryList, count_facts, setup
from core.features.reflection import read_forgotten
from core.memory import MemoryStore
from tests.test_brain_ui import BASE, LEARNING, NOW, SPEAKER, act, database, rows, store  # noqa: F401 - a fixture
from tests.test_companion_service import ts_keys


def feature(tmp_path: Path, memory: Any = None, **kw: Any) -> MemoryList:
    config = AppConfig(**kw)
    config.discord.owner_name = "Sam"
    return setup(FeatureContext(config, model=None, history=None, memory=memory, memory_dir=tmp_path / "memory",
                                logs_dir=tmp_path / "logs", clock=lambda: NOW))


@asynccontextmanager
async def serving(ctx: FeatureContext) -> AsyncIterator[aiohttp.ClientSession]:
    """The list together with the brain page, whose actions it shows."""
    server = CompanionService(ctx.config, FakeBrain(), FakeTTS(), features=[brain_ui.setup(ctx), setup(ctx)])
    base = f"http://127.0.0.1:{await server.start(port=0, background=False)}"
    try:
        async with aiohttp.ClientSession(base, headers={"Authorization": f"Bearer {server.token}"}) as session:
            yield session
    finally:
        await server.stop()


async def get(session: aiohttp.ClientSession, **params: str) -> tuple[int, dict[str, Any]]:
    async with session.get("/memory/list", params=params) as r:
        assert r.headers["Cache-Control"] == "no-store"
        return r.status, await r.json()


def ids(answer: dict[str, Any]) -> list[str]:
    return [fact["node_id"] for fact in answer["facts"]]


def learned(tmp_path: Path) -> Path:
    """Two facts of the owner and one of a guest that count, two forgotten ones, one that was replaced, and a turn."""
    return database(tmp_path / "memory", BASE + SPEAKER + LEARNING, [
        {"content": "Likes tea", "importance": 5.0, "retrieve_count": 4, "topics": '["Tea", "pinned", "food"]', "category": "food",
         "last_retrieved": (NOW - timedelta(days=2)).isoformat(), "consolidated_at": (NOW + timedelta(hours=6)).isoformat()},
        {"content": "Has a cat", "speaker_id": "42"},
        {"content": "Likes strong tea", "superseded_by": "1"},
        {"content": "hello", "kind": "turn", "role": "user"},
        {"content": "Old secret", "superseded_by": "manual", "topics": "[broken", "retrieve_count": "x", "category": "a\nb"},
        {"content": "Guest's secret", "superseded_by": "manual", "speaker_id": "43"},
        {"content": "Rows a boat", "ts": (NOW - timedelta(days=9)).isoformat()},
        {"content": "forgotten turn", "kind": "turn", "superseded_by": "manual"},
    ])


# ---------------------------------------------------------------- what is listed


def test_active_facts_newest_first(tmp_path: Path) -> None:
    learned(tmp_path)
    answer = feature(tmp_path).read()
    assert ids(answer) == ["mem:2", "mem:1", "mem:7"]
    assert answer["facts"][1] == {
        "node_id": "mem:1", "content": "Likes tea", "speaker_id": "owner", "created_at": NOW.isoformat(),
        "updated_at": (NOW + timedelta(hours=6)).isoformat(), "last_retrieved": (NOW - timedelta(days=2)).isoformat(),
        "retrieve_count": 4, "importance": 5.0, "category": "food", "topics": ["Tea", "food"], "pinned": True,
    }
    plain = answer["facts"][2]
    assert (plain["pinned"], plain["topics"], plain["importance"], plain["last_retrieved"]) == (False, [], 1.5, None)
    assert answer["speakers"] == [
        {"speaker_id": "owner", "name": "Sam", "count": 2}, {"speaker_id": "42", "name": "42", "count": 1}]


def test_the_answer_has_the_shape_that_the_app_expects(tmp_path: Path) -> None:
    learned(tmp_path)
    answer = feature(tmp_path).read()
    assert set(answer) == ts_keys("FactList") and set(answer["facts"][0]) == ts_keys("Fact")


def test_forgotten_is_only_what_can_be_restored(tmp_path: Path) -> None:
    learned(tmp_path)
    ui = feature(tmp_path)
    answer = ui.read(state="forgotten")
    assert ids(answer) == ["mem:6", "mem:5"]
    damaged = answer["facts"][1]
    assert (damaged["topics"], damaged["retrieve_count"], damaged["category"], damaged["importance"]) == ([], 0, "a b", 1.5)
    assert set(damaged) == ts_keys("Fact")
    assert answer["speakers"] == ui.read()["speakers"]  # not those of the forgotten ones


def test_one_speaker(tmp_path: Path) -> None:
    learned(tmp_path)
    ui = feature(tmp_path)
    assert ids(ui.read("owner")) == ["mem:1", "mem:7"] and ids(ui.read("42")) == ["mem:2"] and ids(ui.read("7")) == []
    assert ids(ui.read("owner", "forgotten")) == ["mem:5"] and ids(ui.read("43", "forgotten")) == ["mem:6"]
    assert all(len(ui.read(who, state)["speakers"]) == 2 for who in ("owner", "42", "7") for state in ("active", "forgotten"))


@pytest.mark.parametrize("columns", [BASE, BASE + SPEAKER])
def test_databases_from_before_the_learning(tmp_path: Path, columns: str) -> None:
    facts: list[dict[str, Any]] = [{"content": "Likes tea"}, {"content": "hi", "kind": "turn"}, {"content": "Has a dog"}]
    if columns != BASE:
        facts[2]["speaker_id"] = "42"
    path = database(tmp_path / "memory", columns, facts)
    ui = feature(tmp_path)
    answer = ui.read()
    assert ids(answer) == ["mem:3", "mem:1"] and ids(ui.read(state="forgotten")) == []
    assert [person["speaker_id"] for person in answer["speakers"]] == (["owner"] if columns == BASE else ["owner", "42"])
    guests = int(columns != BASE)
    assert count_facts(path) == {"facts_total": 2, "facts_owner": 2 - guests, "facts_guest": guests}


@pytest.mark.parametrize("state", ["active", "forgotten"])
def test_no_database_is_an_empty_list_and_stays_missing(tmp_path: Path, state: str) -> None:
    empty = {"facts": [], "speakers": [], "actions_enabled": False}
    assert feature(tmp_path).read(state=state) == empty
    with pytest.raises(sqlite3.OperationalError):
        count_facts(tmp_path / "memory" / "vectors.db")
    assert not list(tmp_path.iterdir())
    (tmp_path / "memory").mkdir()
    (tmp_path / "memory" / "vectors.db").touch()  # without a table yet
    assert feature(tmp_path).read(state=state) == empty


def test_the_counts_are_those_of_the_brain_page(tmp_path: Path) -> None:
    path = learned(tmp_path)
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("UPDATE memory_entries SET speaker_id = '' WHERE id = 7")  # counts as the owner's there
        conn.commit()
    stats = brain_ui.BrainUI._fact_stats(brain_ui.read_memory(path).facts, NOW)  # noqa: SLF001
    assert count_facts(path) == {key: stats[key] for key in ("facts_total", "facts_owner", "facts_guest")}
    assert count_facts(path) == {"facts_total": 3, "facts_owner": 2, "facts_guest": 1}


# ---------------------------------------------------------------- the endpoint


async def test_the_endpoint(tmp_path: Path) -> None:
    assert "memory_list" in FEATURES
    learned(tmp_path)
    async with serving(feature(tmp_path).ctx) as session:
        status, everything = await get(session)
        assert status == 200 and everything == (await get(session, speaker_id="all", state="active"))[1]
        assert ids(everything) == ["mem:2", "mem:1", "mem:7"]
        assert ids((await get(session, speaker_id="42"))[1]) == ["mem:2"]
        assert ids((await get(session, speaker_id="owner", state="forgotten"))[1]) == ["mem:5"]
        for who in ("", "Owner", "../owner", "42 OR 1=1", "\u0664\u0662", "1" * 21):
            assert await get(session, speaker_id=who) == (400, {"error": "invalid_speaker"})
        for state in ("", "superseded", "all"):
            assert await get(session, state=state) == (400, {"error": "invalid_state"})
        async with session.get("/memory/list", headers={"Authorization": "Bearer wrong"}) as r:
            assert r.status == 401 and "tea" not in await r.text()


async def test_an_unreadable_database_is_an_error_and_not_an_empty_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(brain_ui, "SQLITE_TIMEOUT_S", 0.01)
    path = learned(tmp_path)
    async with serving(feature(tmp_path).ctx) as session:
        with closing(sqlite3.connect(path)) as other:
            other.execute("BEGIN EXCLUSIVE")
            assert await get(session) == (200, {"error": "database_unreadable"})
        assert (await get(session))[1]["facts"]
        path.write_bytes(b"not a database " * 100)
        for state in ("active", "forgotten"):
            assert await get(session, state=state) == (200, {"error": "database_unreadable"})
    assert "tea" not in capsys.readouterr().err


async def test_what_an_action_does_shows_up(tmp_path: Path, store: MemoryStore) -> None:  # noqa: F811
    async with serving(feature(tmp_path, store).ctx) as session:
        answer = (await get(session))[1]
        assert answer["actions_enabled"] is True and ids(answer) == ["mem:5", "mem:2", "mem:1"]
        assert await act(session, "pin", "mem:1") == (200, {"ok": True})
        pinned = (await get(session, speaker_id="owner"))[1]["facts"][-1]
        assert (pinned["node_id"], pinned["pinned"], pinned["topics"], pinned["importance"]) == ("mem:1", True, [], 5.0)

        assert await act(session, "forget", "mem:2") == (200, {"ok": True})
        assert ids((await get(session))[1]) == ["mem:5", "mem:1"]
        forgotten = (await get(session, state="forgotten"))[1]
        assert ids(forgotten) == ["mem:2"] and forgotten["speakers"][0]["count"] == 1
        for node_id in ids(forgotten):  # all of them can be restored, and nothing else is offered
            assert await act(session, "restore", node_id) == (200, {"ok": True})
        assert ids((await get(session))[1]) == ["mem:5", "mem:2", "mem:1"]
        assert (await get(session, state="forgotten"))[1]["facts"] == []
    assert rows(store)[3]["superseded_by"] == "1" and json.loads(rows(store)[1]["topics"]) == ["pinned"]


async def test_actions_enabled_is_what_the_brain_page_would_do(tmp_path: Path, store: MemoryStore) -> None:  # noqa: F811
    off = MemoryStore(AppConfig(), embedder=lambda _text: [1.0, 0.0], embedding_dim=2, base_dir=tmp_path / "other")
    off.enabled = False
    for memory, page, works in (
        (store, BrainUISection(), True), (store, BrainUISection(actions_enabled=False), False),
        (store, BrainUISection(enabled=False), False), (None, BrainUISection(), False), (off, BrainUISection(), False),
    ):
        async with serving(feature(tmp_path, memory, brain_ui=page).ctx) as session:
            assert (await get(session))[1]["actions_enabled"] is works
            async with session.post("/brain/action", json={"action": "boost", "node_id": "mem:1"}) as r:
                assert (r.status == 200) is works
    off.close()
    store.close()
    assert feature(tmp_path, store).read()["actions_enabled"] is False


# ----------------------------------------------------------- conversations


def _talk(chat: str, day: int, *points: str) -> dict[str, Any]:
    start = NOW - timedelta(days=day)
    return {"chat_id": chat, "start": start.isoformat(), "end": (start + timedelta(minutes=9)).isoformat(), "exchanges": 5, "points": list(points)}


async def test_the_owner_sees_the_notes_and_can_hide_a_conversation(tmp_path: Path, store: MemoryStore) -> None:  # noqa: F811
    talks = [_talk("a", 1, "The user got a cat.", "The user moved."), _talk("a", 9, "The user moved."), _talk("a", 3), _talk("a", 0, "New.")]
    for talk in talks:
        store.learned.add_episode(talk)
    file = store.learned.episodes_path.read_bytes()
    for point in ("The user got a cat.", "The user moved."):
        store.add_episode_point(point, NOW.isoformat())
    page = feature(tmp_path, store)

    async def change(action: Any, number: int, **more: Any) -> tuple[int, dict[str, Any]]:
        talk = talks[number]
        body = {"action": action, "id": f"{talk['chat_id']} {talk['start']}"}
        async with session.post("/memory/episodes", json=body, **more) as r:
            return r.status, await r.json()

    async def shown() -> list[list[str]]:
        async with session.get("/memory/episodes") as r:
            answer = await r.json()
        assert answer["actions_enabled"] is True
        return [talk["points"] for talk in answer["episodes"]]

    async with serving(page.ctx) as session:
        async with session.get("/memory/episodes") as r:
            first = (await r.json())["episodes"][1]
        assert first == {**{key: talks[0][key] for key in ("start", "end", "exchanges", "points")}, "id": f"a {talks[0]['start']}"}
        assert await shown() == [["New."], ["The user got a cat.", "The user moved."], ["The user moved."]]
        assert await change("forget", 1) == (200, {"ok": True})
        assert await shown() == [["New."], ["The user got a cat."]]  # the same sentence in another conversation goes too
        assert store.forgotten_episode_points() == {"The user moved."} and read_forgotten(store.connection) == ["The user moved."]
        assert await change("restore", 1) == (200, {"ok": True})
        assert len(await shown()) == 3 and store.forgotten_episode_points() == set()

        assert await change("forget", 3) == (409, {"error": "not_ready"})  # not in the database yet
        assert await change("forget", 2) == (404, {"error": "not_found"})  # there is nothing in it
        assert await change("delete", 0) == (400, {"error": "unknown_action"})
        assert (await change("forget", 0, params={"token": session.headers["Authorization"][7:]}))[0] == 400
        page.ctx.config.brain_ui.actions_enabled = False
        assert await change("forget", 0) == (403, {"error": "actions_disabled"})
    assert store.learned.episodes_path.read_bytes() == file


async def test_without_a_memory_there_are_no_notes_to_show(tmp_path: Path) -> None:
    async with serving(feature(tmp_path).ctx) as session, session.get("/memory/episodes") as r:
        assert await r.json() == {"error": "memory_off"}
