"""The brain dashboard: its data, its page and its place in the service. Offline, in temporary folders."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import threading
from types import SimpleNamespace
from typing import Any

import aiohttp
import numpy as np
import pytest
from yarl import URL

from core.companion_service import CompanionService
from core.config import AppConfig, BrainUISection
from core.fakes import FakeBrain, FakeTTS
from core.features import brain_ui
from core.features._registry import FeatureContext, feature_routes
from core.features.brain_ui import ASSETS, ASSETS_DIR, BrainUI, Memory, build_events, parse_topics, read_memory, setup
from core.history import ChatHistory
from core.learned import Learned
from core.memory import MemoryStore
from core.mood import read_mood_history

ZONE = timezone(timedelta(hours=2))
NOW = datetime(2026, 12, 22, 21, 0, tzinfo=ZONE)
STATS = {
    "facts_total", "facts_owner", "facts_guest", "facts_retrieved_30d", "avg_importance", "turns_total", "turns_today",
    "requests_today", "requests_limit", "consolidation_last", "diary_entries", "chats", "people", "topics", "relations",
}
KEYS = {
    "version", "generated_at", "settings", "stats", "people", "nodes", "edges", "groups", "mood", "recent_events", "notes_to_self", "relationships",
    "curiosity", "consolidation_history", "diary_entries", "mood_history", "view_revision", "clicked_reply", "replies",
}
BASE = "id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, role TEXT NOT NULL, kind TEXT, content TEXT NOT NULL"
SPEAKER = ", speaker_id TEXT NOT NULL DEFAULT 'owner'"
LEARNING = (
    ", importance REAL, last_retrieved TEXT, retrieve_count INTEGER, superseded_by TEXT, topics TEXT, category TEXT,"
    " consolidated_at TEXT"
)


def database(folder: Path, columns: str, rows: list[dict[str, Any]], relations: list[tuple[str, str, str]] = ()) -> Path:
    """A vectors.db with ``columns``. Rows are facts, one minute apart, unless they say something else."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "vectors.db"
    with closing(sqlite3.connect(path)) as conn:
        conn.execute(f"CREATE TABLE memory_entries ({columns})")
        for n, row in enumerate(rows):
            full = {"ts": (NOW + timedelta(minutes=n)).isoformat(), "role": "system", "kind": "fact", **row}
            names, marks = ", ".join(full), ", ".join("?" * len(full))
            conn.execute(f"INSERT INTO memory_entries ({names}) VALUES ({marks})", tuple(full.values()))
        if columns.endswith(LEARNING):
            conn.execute("CREATE TABLE relations (src_id TEXT, dst_id TEXT, relation TEXT, created_at TEXT)")
            conn.executemany("INSERT INTO relations VALUES (?, ?, ?, '')", relations)
        conn.commit()
    return path


def learned(folder: Path) -> Path:
    return database(folder, BASE + SPEAKER + LEARNING, [
        {"content": "Likes Python", "importance": 2.5, "retrieve_count": 4, "topics": '["Python", "python", "Code"]',
         "last_retrieved": (NOW - timedelta(days=2)).isoformat()},
        {"content": "Has a cat", "speaker_id": "42", "topics": '["PYTHON"]',
         "last_retrieved": (NOW - timedelta(days=31)).isoformat()},
        {"content": "Used to like Java", "superseded_by": "1", "topics": '["Java"]'},
        {"content": "hello", "kind": "turn", "role": "user"},
        {"content": "Writes tests", "importance": 0.5, "topics": "[broken"},
    ], [("1", "5", "leads to"), ("1", "5", "leads to"), ("1", "3", "replaces"), ("1", "99", "gone"), ("x", "1", "bad"),
        ("1", "1", "self")])


def feature(tmp_path: Path, memory: Any = None, **kw: Any) -> BrainUI:
    config = AppConfig(**kw)
    config.discord.owner_name = "Sam"
    config.paths.requests_log = str(tmp_path / "logs" / "requests.jsonl")
    return setup(FeatureContext(config, model=None, history=ChatHistory(tmp_path / "history", clock=lambda: NOW),
                                memory=memory, memory_dir=tmp_path / "memory", logs_dir=tmp_path / "logs", clock=lambda: NOW))


@asynccontextmanager
async def serving(ui: BrainUI) -> AsyncIterator[tuple[aiohttp.ClientSession, str, str]]:
    server = CompanionService(ui.ctx.config, FakeBrain(), FakeTTS(), features=[ui])
    base = f"http://127.0.0.1:{await server.start(port=0, background=False)}"
    try:
        async with aiohttp.ClientSession(base, headers={"Authorization": f"Bearer {server.token}"}) as session:
            yield session, server.token, base
    finally:
        await server.stop()


# ---------------------------------------------------------------- graph


def test_nodes_people_and_edges(tmp_path: Path) -> None:
    learned(tmp_path / "memory")
    data = feature(tmp_path).snapshot()
    assert set(data) == KEYS and data["version"] == 1 and data["generated_at"] == NOW.isoformat()
    nodes = {node["id"]: node for node in data["nodes"]}
    assert set(nodes) == {"mem:1", "mem:2", "mem:5"}
    pos = nodes["mem:1"].pop("pos")
    assert len(pos) == 3 and all(-1 <= value <= 1 for value in pos)
    flat = nodes["mem:1"].pop("flat")
    assert len(flat) == 2 and all(-1 <= value <= 1 for value in flat)
    assert nodes["mem:1"] == {
        "id": "mem:1", "type": "fact", "label": "Likes Python", "content": "Likes Python", "speaker_id": "owner",
        "importance": 2.5, "retrieve_count": 4, "last_retrieved": (NOW - timedelta(days=2)).isoformat(),
        "created": NOW.isoformat(), "updated_at": NOW.isoformat(), "topics": ["Python", "python", "Code"], "category": None,
        "group": "Python",
    }
    assert data["groups"] == [
        {"name": "Python", "color": "#338CED", "count": 1}, {"name": "PYTHON", "color": "#E76624", "count": 1},
        {"name": "other", "color": "#8A919E", "count": 1},
    ]
    assert (nodes["mem:2"]["importance"], nodes["mem:2"]["retrieve_count"]) == (1.5, 0)
    assert data["people"] == [
        {"speaker_id": "owner", "name": "Sam", "is_owner": True, "fact_count": 2},
        {"speaker_id": "42", "name": "42", "is_owner": False, "fact_count": 1},
    ]
    relations = [edge for edge in data["edges"] if edge["type"] == "relation"]
    assert relations == [{"from": "mem:1", "to": "mem:5", "type": "relation", "label": "leads to", "weight": 1.0}]
    assert "Java" not in json.dumps(data)  # superseded


def test_a_long_fact_has_a_short_label_and_a_later_pass_counts_as_an_update(tmp_path: Path) -> None:
    later = (NOW + timedelta(hours=6)).isoformat()
    row = {"content": "word " * 30, "consolidated_at": later, "category": "hobby"}
    database(tmp_path / "memory", BASE + SPEAKER + LEARNING, [row])
    [node] = feature(tmp_path).snapshot()["nodes"]
    assert len(node["label"]) <= 40 and node["content"] == "word " * 30
    assert (node["updated_at"], node["category"]) == (later, "hobby")


@pytest.mark.parametrize("columns", [BASE, BASE + SPEAKER])
def test_databases_from_before_the_learning(tmp_path: Path, columns: str) -> None:
    rows: list[dict[str, Any]] = [{"content": "Likes tea"}, {"content": "hi", "kind": "turn"}, {"content": "Has a dog"}]
    if columns != BASE:
        rows[2]["speaker_id"] = "123456789"
    database(tmp_path / "memory", columns, rows)
    data = feature(tmp_path).snapshot()
    assert [node["content"] for node in data["nodes"]] == ["Likes tea", "Has a dog"]
    assert all((n["importance"], n["retrieve_count"], n["last_retrieved"]) == (1.5, 0, None) for n in data["nodes"])
    assert [person["name"] for person in data["people"]] == (["Sam"] if columns == BASE else ["Sam", "123456789"])
    assert data["stats"]["facts_total"] == 2 and data["stats"]["avg_importance"] == 1.5


def test_a_missing_database_is_an_empty_answer_and_stays_missing(tmp_path: Path) -> None:
    data = feature(tmp_path).snapshot()
    assert set(data) == KEYS and set(data["stats"]) == STATS
    for key in ("people", "nodes", "edges", "groups", "recent_events", "relationships", "curiosity", "consolidation_history", "diary_entries",
                "mood_history"):
        assert data[key] == []
    assert data["notes_to_self"] == "" and data["mood"] == {"energy": 0.5, "mischief": 0.5}
    assert data["stats"].pop("requests_limit") == 500 and data["stats"].pop("consolidation_last") is None
    assert set(data["stats"].values()) == {0}
    assert not list(tmp_path.iterdir())


def test_groups_keep_their_colour_and_the_rest_is_other() -> None:
    def groups(*categories: str | None, topics: tuple[str, ...] = ()) -> tuple[list[dict[str, Any]], dict[int, str]]:
        return brain_ui.build_groups([
            brain_ui.Fact(n, "x", "owner", NOW, 1.5, None, 0, topics, category, None) for n, category in enumerate(categories, 1)])

    few, _ = groups("pets", "work", "pets")
    many, names = groups("pets", "work", "pets", "a", "b", "c", "d", "e", "e", None)
    assert [group["name"] for group in few] == ["pets", "work"] and [group["count"] for group in few] == [2, 1]
    assert [(g["name"], g["color"]) for g in few] == [(g["name"], g["color"]) for g in many[:2]]
    assert many[-1] == {"name": "other", "color": brain_ui.OTHER_COLOR, "count": 3} and len(many) == len(brain_ui.GROUP_COLORS) + 1
    assert names[8] == names[10] == "other" and sum(group["count"] for group in many) == 10
    assert groups(None, topics=("pinned", "tea"))[1] == {1: "tea"}  # a pin says nothing about the content


def test_an_empty_database_is_an_empty_answer(tmp_path: Path) -> None:
    (tmp_path / "vectors.db").touch()
    assert read_memory(tmp_path / "vectors.db") == Memory()


def test_a_folder_name_with_special_characters(tmp_path: Path) -> None:
    path = learned(tmp_path / "100% me#mory é & co")
    assert len(read_memory(path).facts) == 3
    with closing(sqlite3.connect(brain_ui.read_only_uri(path), uri=True)) as conn:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("DELETE FROM memory_entries")


def test_only_the_most_important_facts_are_nodes_but_all_are_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(brain_ui, "NEW_FACT_EVENTS", 2)
    rows = [{"content": f"fact {n}", "importance": 3.0 if n == 4 else 1.0} for n in range(1, 21)]
    memory = read_memory(database(tmp_path, BASE + SPEAKER + LEARNING, rows, [("4", "5", "x")]))
    nodes, edges, _ = brain_ui.build_graph(memory, limit=4)
    assert [node["id"] for node in nodes] == ["mem:4", "mem:18", "mem:19", "mem:20"]
    assert "relation" not in {edge["type"] for edge in edges}  # its other end is not shown
    assert len(memory.facts) == 20


def test_topics_are_counted_once_and_relations_only_if_shown(tmp_path: Path) -> None:
    database(tmp_path / "memory", BASE + SPEAKER + LEARNING, [
        {"content": "a", "topics": '["Tea", "Cats"]'}, {"content": "b", "topics": '["tea"]', "speaker_id": "42"},
        {"content": "c", "topics": '["Tea", "Music"]'}, {"content": "gone", "topics": '["Java"]', "superseded_by": "1"},
    ], [("1", "2", "x"), ("2", "3", "y"), ("1", "4", "to a hidden one")])
    stats = feature(tmp_path).snapshot()["stats"]
    assert (stats["topics"], stats["relations"]) == (3, 2)


def test_edges_are_capped_and_have_both_ends(tmp_path: Path) -> None:
    rows = [{"content": f"fact {n}"} for n in range(12)]
    relations = [(str(a), str(b), "x") for a in range(1, 13) for b in range(1, 13)]
    ui = feature(tmp_path)
    database(tmp_path / "memory", BASE + SPEAKER + LEARNING, rows, relations)
    data = ui.snapshot()
    assert len(data["edges"]) == 3 * 12
    ids = {node["id"] for node in data["nodes"]}
    assert all(edge["from"] in ids and edge["to"] in ids for edge in data["edges"])


def test_vectors_come_from_the_real_database_and_close_facts_are_neighbours(tmp_path: Path) -> None:
    pytest.importorskip("sqlite_vec")
    config = AppConfig()
    vectors = {"tea": 0, "coffee": 0, "rowing": 1, "climbing": 1}
    noise = np.random.default_rng(1)

    def embed(text: str) -> list[float]:
        return list(np.eye(384)[vectors[text]] + noise.normal(size=384) * 0.002)

    store = MemoryStore(config, embedder=embed, base_dir=tmp_path)
    for text in vectors:
        entry = store.add_fact(text)
        store.connection.execute("UPDATE memory_entries SET category = ? WHERE id = ?", (f"kind {vectors[text]}", entry))
    store.connection.commit()
    store.close()
    memory = read_memory(tmp_path / "memory" / "vectors.db")
    assert set(memory.embeddings) == {1, 2, 3, 4} and all(len(v) == 384 for v in memory.embeddings.values())
    nodes, edges, groups = brain_ui.build_graph(memory)
    assert {(edge["from"], edge["to"]) for edge in edges} == {("mem:1", "mem:2"), ("mem:3", "mem:4")}
    assert all(edge["type"] == "neighbour" and edge["weight"] == 0.4 for edge in edges)
    assert (nodes, edges, groups) == brain_ui.build_graph(read_memory(tmp_path / "memory" / "vectors.db"))


def test_damaged_topics_are_no_topics() -> None:
    for raw in (None, "", "[", "{}", '"a"', "7", '[1, null, " "]', b"[]"):
        assert parse_topics(raw) == ()
    assert parse_topics('["a", 1, " two\\nlines "]') == ("a", "two lines")


# ---------------------------------------------------------------- stats


def test_stats(tmp_path: Path) -> None:
    memory = tmp_path / "memory"
    learned(memory)
    ui = feature(tmp_path)
    history = ui.ctx.history
    chat = history.create_chat("Companion")
    history.append(chat, "user", "hi")
    history.append(chat, "assistant", "hello")
    history._clock = lambda: NOW - timedelta(days=1)  # noqa: SLF001
    history.append(chat, "user", "yesterday")
    (memory / "diary").mkdir()
    for name in ("2026-12-21.md", "2026-12-22.md", "2026-12-22.md.tmp", "notes.md"):
        (memory / "diary" / name).touch()
    (memory / "consolidation.json").write_text('{"last_run": "2026-12-22T03:00:00+02:00"}', encoding="utf-8")
    (tmp_path / "logs").mkdir()
    entries = [{"ts": NOW.isoformat(), "ok": True}, {"ts": NOW.isoformat(), "ok": False}]
    Path(ui.ctx.config.paths.requests_log).write_text("\n".join(map(json.dumps, entries)), encoding="utf-8")
    assert ui.snapshot()["stats"] == {
        "facts_total": 3, "facts_owner": 2, "facts_guest": 1, "facts_retrieved_30d": 1, "avg_importance": 1.5,
        "turns_total": 2, "turns_today": 1, "requests_today": 1, "requests_limit": 500,
        "consolidation_last": "2026-12-22T03:00:00+02:00", "diary_entries": 2, "chats": 1,
        "people": 2, "topics": 2, "relations": 1,
    }


def test_a_chat_is_read_again_only_when_it_changed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ui = feature(tmp_path)
    history = ui.ctx.history
    first, second = history.create_chat("a"), history.create_chat("b")
    history.append(first, "user", "one")
    read: list[str] = []
    load = history.load_entries
    monkeypatch.setattr(history, "load_entries", lambda chat_id: (read.append(chat_id), load(chat_id))[1])
    assert ui.snapshot()["stats"]["turns_total"] == 1 and sorted(read) == sorted([first, second])
    read.clear()
    ui.snapshot()
    assert read == []
    history.append(second, "user", "two")
    assert ui.snapshot()["stats"]["turns_total"] == 2 and read == [second]
    history.delete_chat(first)
    stats = ui.snapshot()["stats"]
    assert (stats["turns_total"], stats["chats"]) == (1, 1)


# ---------------------------------------------------------------- what happened, and what was learned


def test_recent_events(tmp_path: Path) -> None:
    memory, logs = tmp_path / "memory", tmp_path / "logs"
    database(memory, BASE + SPEAKER + LEARNING, [
        {"content": "old", "ts": (NOW - timedelta(days=9)).isoformat(), "last_retrieved": (NOW - timedelta(hours=1)).isoformat()},
        {"content": "new", "ts": (NOW - timedelta(hours=2)).isoformat(), "last_retrieved": (NOW - timedelta(hours=25)).isoformat()},
    ])
    logs.mkdir()
    (logs / "consolidation.log").write_text("\n".join([
        "not json", '{"ts": "nonsense", "ok": true}', "[]",
        json.dumps({"ts": (NOW - timedelta(days=1)).isoformat(), "ok": False, "error": "GeminiError"}),
        json.dumps({"ts": (NOW - timedelta(hours=3)).isoformat(), "ok": True, "new": 1, "applied": {"merges": 2, "relations": 1}}),
    ]), encoding="utf-8")
    (memory / "diary").mkdir()
    entry = memory / "diary" / "2026-12-21.md"
    entry.write_text("---\ndate: 2026-12-21\n---\n\n" + "calm " * 60 + "\n\nThe end.\n", encoding="utf-8")
    at = (NOW - timedelta(days=1, hours=5)).timestamp()
    os.utime(entry, (at, at))
    data = feature(tmp_path).snapshot()
    assert [(e["type"], e["node_id"], e["detail"]) for e in data["recent_events"]] == [
        ("retrieval", "mem:1", "old"), ("new_fact", "mem:2", "new"), ("consolidation", None, "1 new fact: 2 merges, 1 link"),
        ("diary", None, "Entry for 2026-12-21"), ("new_fact", "mem:1", "old"),
    ]
    assert [entry["summary"] for entry in data["consolidation_history"]] == ["1 new fact: 2 merges, 1 link", "Failed (GeminiError)"]
    [diary] = data["diary_entries"]
    assert diary == {"date": "2026-12-21", "text": ("calm " * 60 + "\n\nThe end.")}  # all of it, not only the start


def test_without_a_log_the_facts_know_about_the_passes(tmp_path: Path) -> None:
    nights = [(NOW - timedelta(days=n)).isoformat() for n in (1, 1, 2)]
    database(tmp_path / "memory", BASE + SPEAKER + LEARNING, [{"content": "x", "consolidated_at": night} for night in nights])
    data = feature(tmp_path).snapshot()
    found = [event["detail"] for event in data["recent_events"] if event["type"] == "consolidation"]
    assert found == ["2 facts gone through", "1 fact gone through"] and data["consolidation_history"] == []


def test_there_are_never_more_than_fifty_events(tmp_path: Path) -> None:
    rows = [{"content": f"fact {n}", "last_retrieved": NOW.isoformat()} for n in range(30)]
    facts = read_memory(database(tmp_path, BASE + SPEAKER + LEARNING, rows)).facts
    passes = [{"ts": (NOW - timedelta(days=n)).isoformat(), "ok": True} for n in range(30)]
    diary = [(NOW - timedelta(days=n), f"day {n}") for n in range(30)]
    events = build_events(facts, {"mem:1"}, passes, diary, NOW)
    kinds = [event["type"] for event in events]
    assert len(events) == 50 and kinds.count("new_fact") == kinds.count("retrieval") == 20
    assert {event["node_id"] for event in events} <= {None, "mem:1"}  # the others have no node to open
    times = [datetime.fromisoformat(event["ts"]) for event in events]
    assert times == sorted(times, reverse=True)


def test_what_was_learned(tmp_path: Path) -> None:
    files = Learned(tmp_path / "memory")
    files.write_notes(["Be brief."])
    files.write_relationship("owner", "Good friends.")
    files.write_relationship("42", "Shy.")
    files.write_curiosity({"owner": ["Why tea?"], "42": []})
    (tmp_path / "memory" / "relationships" / "README.md").write_text("not a speaker", encoding="utf-8")
    data = feature(tmp_path).snapshot()
    assert data["notes_to_self"] == "- Be brief."
    assert data["relationships"] == [
        {"speaker_id": "42", "name": "42", "note": "Shy."}, {"speaker_id": "owner", "name": "Sam", "note": "Good friends."},
    ]
    assert data["curiosity"] == [{"speaker_id": "owner", "name": "Sam", "questions": ["Why tea?"]}]


# ---------------------------------------------------------------- the mood


def mood_line(hours: float, energy: Any = 0.5, mischief: Any = 0.4) -> str:
    return json.dumps({"ts": (NOW - timedelta(hours=hours)).isoformat(), "energy": energy, "mischief": mischief})


def mood_file(tmp_path: Path, *lines: str) -> Path:
    path = tmp_path / "memory" / "mood_history.jsonl"
    path.parent.mkdir(exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_the_mood_of_the_last_day_without_the_damaged_lines(tmp_path: Path) -> None:
    damaged = ["", "not json", "[]", "null", '{"ts": "nonsense", "energy": 0.5, "mischief": 0.5}', '{"ts": "2026-12-22T2', mood_line(3, None),
               mood_line(3, "high"), mood_line(3, float("nan")), mood_line(3, mischief=float("inf")), mood_line(3, 7), mood_line(3, -1)]
    mood_file(tmp_path, mood_line(25), mood_line(24), *damaged, mood_line(1, 0.9), mood_line(2, 0.8), mood_line(-1))  # -1: from a wrong clock
    assert feature(tmp_path).snapshot()["mood_history"] == [
        {"ts": (NOW - timedelta(hours=hours)).isoformat(), "energy": energy, "mischief": 0.4} for hours, energy in ((24, 0.5), (2, 0.8), (1, 0.9))
    ]
    for line in ("[" * 100_000, mood_line(3, 10**400)):
        mood_file(tmp_path, mood_line(1), line)
        assert len(feature(tmp_path).snapshot()["mood_history"]) < 2  # and no exception


def test_the_mood_history_is_thinned_and_read_again_only_when_it_changed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    reads: list[int] = []
    monkeypatch.setattr(brain_ui.mood, "read_mood_history", lambda *args, **kw: reads.append(1) or read_mood_history(*args, **kw))
    ui = feature(tmp_path)
    assert ui.snapshot()["mood_history"] == [] and reads == []
    path = mood_file(tmp_path, *(mood_line(minutes / 60) for minutes in range(1400, 0, -1)))
    points = ui.snapshot()["mood_history"]
    assert len(points) == 96 and [points[n]["ts"] for n in (0, -1)] == [(NOW - timedelta(minutes=n)).isoformat() for n in (1400, 1)]
    assert ui.snapshot()["mood_history"] == points and len(reads) == 1
    with path.open("a", encoding="utf-8") as f:
        f.write(mood_line(0, 0.7) + "\n")
    assert ui.snapshot()["mood_history"][-1] == {"ts": NOW.isoformat(), "energy": 0.7, "mischief": 0.4} and len(reads) == 2


def test_thinning_is_even() -> None:
    for n in (0, 1, 96):
        assert brain_ui.thinned(range(n), 96) == list(range(n))
    for n in (97, 143, 1440):
        kept = brain_ui.thinned(range(n), 96)
        gaps = {after - before for before, after in zip(kept, kept[1:])}
        assert (len(kept), kept[0], kept[-1]) == (96, 0, n - 1) and min(gaps) > 0 and max(gaps) - min(gaps) <= 1


# ---------------------------------------------------------------- service


async def test_data_needs_the_token(tmp_path: Path) -> None:
    learned(tmp_path / "memory")
    async with serving(feature(tmp_path)) as (session, token, base):
        async with session.get("/brain/data", headers={"Authorization": "Bearer wrong"}) as r:
            assert r.status == 401 and "nodes" not in await r.text()
        async with session.get("/brain/data") as r:
            assert r.status == 200 and r.headers["Cache-Control"] == "no-store"
            data = await r.json()
        assert set(data) == KEYS and set(data["stats"]) == STATS
        async with aiohttp.ClientSession() as anyone:
            async with anyone.get(f"{base}/brain/data") as r:
                assert r.status == 401
            async with anyone.get(f"{base}/brain") as r:
                assert r.status == 200 and token not in await r.text()


async def test_a_damaged_database_is_an_error_and_not_an_empty_brain(tmp_path: Path) -> None:
    (tmp_path / "memory").mkdir()
    (tmp_path / "memory" / "vectors.db").write_bytes(b"not a database " * 100)
    async with serving(feature(tmp_path)) as (session, *_), session.get("/brain/data") as r:
        assert r.status == 200 and await r.json() == {"error": "database_unreadable"}


async def test_the_layout_is_not_made_on_the_event_loop(tmp_path: Path, store: MemoryStore, monkeypatch: pytest.MonkeyPatch) -> None:
    lay_out, threads = brain_ui.brain_layout.lay_out, []
    monkeypatch.setattr(brain_ui.brain_layout, "lay_out", lambda *args, **kw: threads.append(threading.current_thread()) or lay_out(*args, **kw))
    async with serving(feature(tmp_path, store)) as (session, *_):
        assert await shown(session) == await shown(session) != {}
    assert len(threads) == 2 and threading.current_thread() not in threads  # once for 3D and once for 2D


async def test_static_routes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)  # the files are found next to the module
    async with serving(feature(tmp_path)) as (session, _token, base):
        async with session.get("/brain") as r:
            assert r.status == 200 and r.content_type == "text/html"
            headers = r.headers
        csp = dict(part.split(" ", 1) for part in headers["Content-Security-Policy"].split("; "))
        assert "unsafe" not in headers["Content-Security-Policy"]
        assert csp["script-src"] == csp["connect-src"] == "'self'" and csp["img-src"] == "'self' data:"
        for name in ("default-src", "base-uri", "form-action", "frame-ancestors"):
            assert csp[name] == "'none'"
        assert headers["Referrer-Policy"] == "no-referrer" and headers["X-Content-Type-Options"] == "nosniff"
        assert headers["Cache-Control"] == "no-store"
        assert csp["style-src"] == "'self'"
        for name in ASSETS:
            content_type = "text/css" if name.endswith(".css") else "text/javascript"  # a module needs exactly that
            async with session.get(f"/brain/assets/{name}") as r:
                assert (r.status, r.content_type) == (200, content_type)
                assert await r.read() == ASSETS[name][0].read_bytes()
        for name in ("index.html", "vendor", "LICENSE-three.txt", "test_logic.mjs", "..%2Fbrain_ui.py", "..%5Cbrain_ui.py", "C:%5Cwin.ini"):
            async with session.get(URL(f"{base}/brain/assets/{name}", encoded=True)) as r:
                assert r.status == 404


async def test_disabled_has_no_routes_but_still_records_the_mood(tmp_path: Path) -> None:
    ui = feature(tmp_path, brain_ui=BrainUISection(enabled=False))
    assert feature_routes([ui]) == []
    await ui.tick(NOW)
    assert [point["ts"] for point in read_mood_history(tmp_path / "memory")] == [NOW.isoformat()]


async def test_tick_fills_the_mood_history(tmp_path: Path) -> None:
    ui = feature(tmp_path)
    await ui.tick(NOW)
    await ui.tick(NOW + timedelta(minutes=1))  # nothing changed
    await ui.tick(NOW + timedelta(hours=1))
    history = read_mood_history(tmp_path / "memory")
    assert len(history) == 2 and history[0] == {"ts": NOW.isoformat(), "energy": 0.5, "mischief": 0.5}


# ---------------------------------------------------------------- actions


@pytest.fixture
def store(tmp_path: Path) -> Iterator[MemoryStore]:
    """Four facts and a turn, all of them made up; fact 3 was replaced by fact 1 in a nightly pass."""
    pytest.importorskip("sqlite_vec")
    made = MemoryStore(AppConfig(), embedder=lambda _text: [1.0, 0.0], embedding_dim=2, base_dir=tmp_path)
    for text in ("Likes tea", "Has a cat", "Likes strong tea"):
        made.add_fact(text)
    made.add_turn("user", "hello")
    made.add_fact("Rows a boat", "42")
    made.connection.execute("UPDATE memory_entries SET superseded_by = '1' WHERE id = 3")
    made.connection.commit()
    yield made
    made.close()


def rows(store: MemoryStore) -> dict[int, dict[str, Any]]:
    cursor = store.connection.execute("SELECT * FROM memory_entries")
    names = [column[0] for column in cursor.description]
    return {row[0]: dict(zip(names, row)) for row in cursor}


async def act(session: aiohttp.ClientSession, action: Any, node_id: Any) -> tuple[int, dict[str, Any]]:
    async with session.post("/brain/action", json={"action": action, "node_id": node_id}) as r:
        return r.status, await r.json()


async def shown(session: aiohttp.ClientSession) -> dict[str, dict[str, Any]]:
    async with session.get("/brain/data") as r:
        return {node["id"]: node for node in (await r.json())["nodes"]}


async def test_actions_change_one_fact_and_the_page_shows_it(tmp_path: Path, store: MemoryStore) -> None:
    before = rows(store)
    vectors = store.vector_count()
    async with serving(feature(tmp_path, store)) as (session, *_):
        assert set(await shown(session)) == {"mem:1", "mem:2", "mem:5"}
        for _ in range(2):  # the second time changes nothing more
            assert await act(session, "pin", "mem:1") == (200, {"ok": True})
        assert await act(session, "boost", "mem:2") == (200, {"ok": True})
        nodes = await shown(session)
        assert (nodes["mem:1"]["importance"], nodes["mem:1"]["topics"]) == (5.0, ["pinned"])
        assert nodes["mem:2"]["importance"] == 2.0
        assert await act(session, "forget", "mem:2") == (200, {"ok": True})
        async with session.get("/brain/data") as r:
            assert "Has a cat" not in await r.text()  # nor in the recent events
        assert "Has a cat" not in {item["content"] for item in store.retrieve("cat", 10)}
        expected = {**before, 1: {**before[1], "importance": 5.0, "topics": '["pinned"]'},
                    2: {**before[2], "importance": 2.0, "superseded_by": "manual"}}
        now = rows(store)
        for row in (*now.values(), *expected.values()):  # the search above counts as a use
            del row["last_retrieved"], row["retrieve_count"]
        assert now[2].pop("forgotten_at") and expected[2].pop("forgotten_at") is None
        assert now == expected
        assert await act(session, "restore", "mem:2") == (200, {"ok": True})
        assert set(await shown(session)) == {"mem:1", "mem:2", "mem:5"}
    assert rows(store)[2]["superseded_by"] is None and rows(store)[2]["forgotten_at"] is None and rows(store)[2]["importance"] == 2.0
    assert len(rows(store)) == len(before) and store.vector_count() == vectors


async def test_only_what_the_page_shows_can_be_changed(tmp_path: Path, store: MemoryStore) -> None:
    before = rows(store)
    async with serving(feature(tmp_path, store)) as (session, *_):
        for action in ("pin", "boost", "forget"):
            for node_id in ("mem:3", "mem:4", "mem:99", "mem:999999999999999999"):  # replaced, a turn, unknown
                assert await act(session, action, node_id) == (404, {"error": "not_found"})
        for node_id in ("mem:1", "mem:3", "mem:4", "mem:99"):  # what the nightly pass replaced stays replaced
            assert await act(session, "restore", node_id) == (404, {"error": "not_found"})
    assert rows(store) == before


@pytest.mark.parametrize("importance, topics, pinned, boosted", [
    (None, None, ["pinned"], 2.0), (4.8, '["Tea", "pinned"]', ["Tea", "pinned"], 5.0), (5.0, "[broken", ["pinned"], 5.0),
    (1.0, '{"a": 1}', ["pinned"], 1.5), (1.0, '["\\ud800"]', ["\ud800", "pinned"], 1.5),
])
def test_missing_and_damaged_values(
    store: MemoryStore, importance: float | None, topics: str | None, pinned: list[str], boosted: float
) -> None:
    conn = store.connection
    conn.execute("UPDATE memory_entries SET importance = ?, topics = ? WHERE id = 1", (importance, topics))  # and no commit
    brain_ui.apply_action(conn, "boost", 1)
    assert rows(store)[1]["importance"] == boosted and rows(store)[1]["topics"] == topics
    brain_ui.apply_action(conn, "pin", 1)
    assert rows(store)[1]["importance"] == 5.0 and json.loads(rows(store)[1]["topics"]) == pinned
    assert not conn.in_transaction


async def test_bad_requests(tmp_path: Path, store: MemoryStore) -> None:
    before = rows(store)
    good = {"action": "forget", "node_id": "mem:1"}
    async with serving(feature(tmp_path, store)) as (session, token, base):
        for action in ("delete", "", None, 7, [], {}):
            assert await act(session, action, "mem:1") == (400, {"error": "unknown_action"})
        for node_id in ("1", "mem:", "mem:-1", "mem:1 ", "mem:1 OR 1=1", "mem:\u0661", "mem:" + "9" * 30, None, 1, ["mem:1"]):
            assert await act(session, "forget", node_id) == (400, {"error": "bad_node_id"})
        for body in ("", "{", "[]", "7", "null", "[" * 100_000):
            async with session.post("/brain/action", data=body, headers={"Content-Type": "application/json"}) as r:
                assert (r.status, await r.json()) == (400, {"error": "bad_body"})
        for kind in ("text/plain", "application/x-www-form-urlencoded"):  # what a form of another site can send
            async with session.post("/brain/action", data=json.dumps(good), headers={"Content-Type": kind}) as r:
                assert (r.status, await r.json()) == (400, {"error": "json_required"})
        async with session.get("/brain/action") as r:
            assert r.status == 405
        async with aiohttp.ClientSession(base) as anyone:
            async with anyone.post("/brain/action", json=good) as r:
                assert r.status == 401
            async with anyone.post(f"/brain/action?token={token}", json=good) as r:
                assert (r.status, await r.json()) == (400, {"error": "token_in_address"})
    assert rows(store) == before


async def test_actions_can_be_turned_off(tmp_path: Path, store: MemoryStore) -> None:
    before = rows(store)
    ui = feature(tmp_path, store, brain_ui=BrainUISection(actions_enabled=False, bloom_default=True))
    async with serving(ui) as (session, *_):
        assert await act(session, "forget", "mem:1") == (403, {"error": "actions_disabled"})
        assert len(await shown(session)) == 3
    assert ui.snapshot()["settings"] == {"actions_enabled": False, "bloom_default": True}
    assert rows(store) == before
    assert feature(tmp_path, store).snapshot()["settings"] == {"actions_enabled": True, "bloom_default": False}


async def test_actions_without_a_usable_memory(tmp_path: Path) -> None:
    ui = feature(tmp_path)
    assert ui.snapshot()["settings"]["actions_enabled"] is False
    async with serving(ui) as (session, *_):
        assert await act(session, "pin", "mem:1") == (503, {"error": "memory_unavailable"})
    with closing(sqlite3.connect(database(tmp_path / "memory", BASE + SPEAKER, [{"content": "old"}]))) as conn:
        ui.ctx.memory = SimpleNamespace(enabled=True, connection=conn)
        async with serving(ui) as (session, *_):
            for action in brain_ui.ACTIONS:
                assert await act(session, action, "mem:1") == (409, {"error": "database_too_old"})
    async with serving(ui) as (session, *_):  # closed meanwhile
        assert await act(session, "pin", "mem:1") == (503, {"error": "database_unwritable"})


async def edit(session: aiohttp.ClientSession, node_id: str, content: Any, category: Any) -> tuple[int, dict[str, Any]]:
    body = {"action": "edit", "node_id": node_id, "content": content, "category": category}
    async with session.post("/brain/action", json=body) as r:
        return r.status, await r.json()


async def test_a_fact_gets_another_wording_and_group_and_is_found_by_its_new_words(tmp_path: Path, store: MemoryStore) -> None:
    store._embedder = lambda text: [0.0, 1.0] if "coffee" in text else [1.0, 0.0]
    vectors = store.vector_count()
    async with serving(feature(tmp_path, store)) as (session, *_):
        before = await shown(session)
        assert await edit(session, "mem:1", "  Likes coffee\n now (saved 2026-12-01)", "drinks") == (200, {"ok": True})
        after = await shown(session)
        assert (after["mem:1"]["content"], after["mem:1"]["group"]) == ("Likes coffee now", "drinks")
        assert after["mem:2"]["content"] == before["mem:2"]["content"]
        assert [item["id"] for item in store.retrieve("coffee", 1)] == [1]
        assert await edit(session, "mem:1", "Likes tea", None) == (200, {"ok": True})  # the undo
        back = (await shown(session))["mem:1"]
        assert (back["content"], back["category"], back["group"]) == ("Likes tea", None, "other")
    assert store.vector_count() == vectors and rows(store)[1]["superseded_by"] is None


async def test_what_cannot_be_an_edit(tmp_path: Path, store: MemoryStore) -> None:
    before = rows(store)
    async with serving(feature(tmp_path, store)) as (session, *_):
        for content in (None, 7, "", " \n ", "(saved 2026-12-01)", "x" * 1001):
            assert await edit(session, "mem:1", content, None) == (400, {"error": "bad_content"})
        for category in ("", " ", 7, ["a"], "pinned", "Pinned"):
            assert await edit(session, "mem:1", "Likes tea", category) == (400, {"error": "bad_group"})
        assert await edit(session, "mem:1", "Has a cat", None) == (409, {"error": "already_known"})
        for node_id in ("mem:3", "mem:4", "mem:99"):  # replaced, a turn, unknown
            assert await edit(session, node_id, "Anything", None) == (404, {"error": "not_found"})

        def broken(_text: str) -> list[float]:
            raise RuntimeError("no model")

        store._embedder = broken
        assert await edit(session, "mem:1", "Likes milk", None) == (503, {"error": "memory_unavailable"})
    assert rows(store) == before
    off = feature(tmp_path, store, brain_ui=BrainUISection(actions_enabled=False))
    async with serving(off) as (session, *_):
        assert await edit(session, "mem:1", "Likes milk", None) == (403, {"error": "actions_disabled"})


async def test_an_edit_does_not_embed_on_the_event_loop(tmp_path: Path, store: MemoryStore) -> None:
    threads = []
    store._embedder = lambda _text: (threads.append(threading.current_thread()), [1.0, 0.0])[1]
    async with serving(feature(tmp_path, store)) as (session, *_):
        assert (await edit(session, "mem:1", "Likes milk", None))[0] == 200
    assert threads and threading.main_thread() not in threads


# ---------------------------------------------------------------- why she said that


async def test_the_replies_and_the_memories_behind_them(tmp_path: Path, store: MemoryStore) -> None:
    ui = feature(tmp_path, store)
    history = ui.ctx.history
    chat = history.create_chat("Evening")
    history.append(chat, "user", "what do i drink?")
    history.append(chat, "assistant", "[laugh] Tea.", memories={"found": [1], "always": [2]})
    history.append(chat, "assistant", "And water.", memories={"found": [5]})
    history.append(chat, "assistant", "from before they were noted")
    data = ui.snapshot()
    assert sorted((r["asked"], r["reply"], tuple(r["found"]), tuple(r["always"])) for r in data["replies"]) == [
        ("", "And water.", ("mem:5",), ()), ("what do i drink?", "Tea.", ("mem:1",), ("mem:2",)),
    ]
    assert data["clicked_reply"] is None


@pytest.mark.parametrize("memories", [None, {}, [], "x", {"found": "x"}, {"found": [True, -1, 0, "1", None]}, {"other": [1]}])
def test_damaged_memories_explain_nothing(memories: Any) -> None:
    assert brain_ui.explained({"ts": "", "content": "a", "memories": memories}) is None


async def test_a_reply_that_was_clicked_in_the_app_is_shown_for_a_minute(
    tmp_path: Path, store: MemoryStore, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ui = feature(tmp_path, store)
    async with serving(ui) as (session, token, base):
        async with session.post("/brain/why", json={"reply": "Tea.", "memories": {"found": [1]}}) as r:
            assert (r.status, await r.json()) == (200, {"ok": True})
        clicked = ui.snapshot()["clicked_reply"]
        assert clicked.pop("id") and clicked == {"ts": None, "asked": "", "reply": "Tea.", "found": ["mem:1"], "always": []}
        async with session.post("/brain/why", json={"reply": "Tea."}) as r:
            assert (r.status, await r.json()) == (400, {"error": "no_memories"})
        async with aiohttp.ClientSession(base) as anyone:
            async with anyone.post(f"/brain/why?token={token}", json={"reply": "x", "memories": {"found": [1]}}) as r:
                assert r.status == 400
    monkeypatch.setattr(ui, "_clicked_at", ui._clicked_at - brain_ui.SHOW_REPLY_S)
    assert ui.snapshot()["clicked_reply"] is None


# ---------------------------------------------------------------- the page's files


SCRIPTS = ("app.js", "cloud.js", "dom.js", "logic.mjs", "recap.js", "studio.js")


def test_the_page_is_safe_and_local() -> None:
    own = {name: (ASSETS_DIR / name).read_text(encoding="utf-8") for name in ("index.html", *SCRIPTS, "app.css")}
    for name, text in own.items():
        for unsafe in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "console.log"):
            assert unsafe not in text, (name, unsafe)
        assert not re.search(r"https?:|url\(|@import", text), name
    page = own["index.html"]
    assert not re.search(r"<style|\sstyle=|\son\w+=|<script(?![^>]*\ssrc=)", page)  # the CSP would block them
    linked = {name.rsplit("/", 1)[1] for name in re.findall(r"/brain/assets/[\w.-]+", page)}
    imported = set(re.findall(r'from "\./([\w.-]+)"', "".join(own[name] for name in SCRIPTS)))
    assert linked | imported == set(ASSETS)


def test_every_id_in_the_script_is_on_the_page() -> None:
    page = set(re.findall(r'\sid="([\w-]+)"', (ASSETS_DIR / "index.html").read_text(encoding="utf-8")))
    script = "".join((ASSETS_DIR / name).read_text(encoding="utf-8") for name in SCRIPTS)
    assert set(re.findall(r'(?:\$|setText|draw|perPerson)\("([\w-]+)"', script)) <= page
    assert {"action-pin", "action-boost", "action-forget", "confirm-yes", "confirm-no"} <= page  # some are put together


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node")
@pytest.mark.parametrize("name", SCRIPTS)
def test_the_modules_can_be_parsed(name: str) -> None:
    done = subprocess.run(
        [str(shutil.which("node")), "--input-type=module", "--check"], input=(ASSETS_DIR / name).read_bytes(),
        capture_output=True, timeout=60,
    )
    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")


def test_the_vendored_file_is_the_pinned_version_and_complete() -> None:
    script = ASSETS["three.module.min.js"][0].read_text(encoding="utf-8")
    assert re.search(r'const \w+="170"', script)
    assert not re.search(r'\bfrom ?"|\bimport ?\(', script)  # nothing else to load


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node")
def test_the_logic_of_the_page() -> None:
    done = subprocess.run(
        [str(shutil.which("node")), "--test", str(ASSETS_DIR / "test_logic.mjs")], capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert done.returncode == 0, done.stdout
