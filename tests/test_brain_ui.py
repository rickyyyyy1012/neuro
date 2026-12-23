"""The brain dashboard: its data, its page and its place in the service. Offline, in temporary folders."""

from __future__ import annotations

import base64
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from typing import Any

import aiohttp
import pytest
from yarl import URL

from core.companion_service import CompanionService
from core.config import AppConfig, BrainUISection
from core.fakes import FakeBrain, FakeTTS
from core.features import brain_ui
from core.features._registry import FeatureContext, feature_routes
from core.features.brain_ui import ASSETS, ASSETS_DIR, BrainUI, parse_topics, read_memory, setup
from core.history import ChatHistory
from core.mood import read_mood_history

ZONE = timezone(timedelta(hours=2))
NOW = datetime(2026, 12, 22, 21, 0, tzinfo=ZONE)
STATS = {
    "facts_total", "facts_owner", "facts_guest", "facts_retrieved_30d", "avg_importance", "turns_total", "turns_today",
    "requests_today", "requests_limit", "consolidation_last", "diary_entries", "chats",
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


def feature(tmp_path: Path, **kw: Any) -> BrainUI:
    config = AppConfig(**kw)
    config.discord.owner_name = "Sam"
    config.paths.requests_log = str(tmp_path / "logs" / "requests.jsonl")
    return setup(FeatureContext(config, model=None, history=ChatHistory(tmp_path / "history", clock=lambda: NOW),
                                memory_dir=tmp_path / "memory", logs_dir=tmp_path / "logs", clock=lambda: NOW))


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


def test_nodes_and_edges(tmp_path: Path) -> None:
    learned(tmp_path / "memory")
    data = feature(tmp_path).snapshot()
    nodes = {node["id"]: node for node in data["nodes"]}
    assert set(nodes) == {"person:owner", "person:42", "fact:1", "fact:2", "fact:5", "topic:python", "topic:code"}
    assert nodes["person:owner"]["label"] == "Sam" and nodes["person:42"]["label"] == "Guest 42"
    assert nodes["topic:python"] == {"id": "topic:python", "type": "topic", "label": "Python"}
    assert nodes["fact:1"] == {
        "id": "fact:1", "type": "fact", "label": "Likes Python", "speaker_id": "owner", "importance": 2.5,
        "content": "Likes Python", "created": NOW.isoformat(), "last_retrieved": (NOW - timedelta(days=2)).isoformat(),
        "retrieve_count": 4,
    }
    assert (nodes["fact:2"]["importance"], nodes["fact:2"]["retrieve_count"]) == (1.5, 0)
    edges = [(edge["from"], edge["to"], edge["type"], edge.get("label")) for edge in data["edges"]]
    assert sorted(edges, key=str) == sorted([
        ("fact:1", "person:owner", "speaker", None), ("fact:2", "person:42", "speaker", None),
        ("fact:5", "person:owner", "speaker", None),
        ("fact:1", "topic:python", "topic", None), ("fact:1", "topic:code", "topic", None),
        ("fact:2", "topic:python", "topic", None),
        ("fact:1", "fact:5", "relation", "leads to"),
    ], key=str)
    assert "Java" not in json.dumps(data)  # superseded
    assert [fact["id"] for fact in data["recent_facts"]] == ["fact:5", "fact:2", "fact:1"]
    assert set(data["recent_facts"][0]) == {"id", "content", "created", "speaker_id"}


@pytest.mark.parametrize("columns", [BASE, BASE + SPEAKER])
def test_databases_from_before_the_learning(tmp_path: Path, columns: str) -> None:
    rows: list[dict[str, Any]] = [{"content": "Likes tea"}, {"content": "hi", "kind": "turn"}, {"content": "Has a dog"}]
    if columns != BASE:
        rows[2]["speaker_id"] = "123456789"
    database(tmp_path / "memory", columns, rows)
    data = feature(tmp_path).snapshot()
    facts = [node for node in data["nodes"] if node["type"] == "fact"]
    assert [fact["content"] for fact in facts] == ["Likes tea", "Has a dog"]
    assert all((f["importance"], f["retrieve_count"], f["last_retrieved"]) == (1.5, 0, None) for f in facts)
    people = [node["label"] for node in data["nodes"] if node["type"] == "person"]
    assert people == (["Sam"] if columns == BASE else ["Sam", "Guest …6789"])
    assert {edge["type"] for edge in data["edges"]} == {"speaker"}
    assert data["stats"]["facts_total"] == 2 and data["stats"]["avg_importance"] == 1.5


def test_a_missing_database_is_an_empty_answer_and_stays_missing(tmp_path: Path) -> None:
    data = feature(tmp_path).snapshot()
    assert [node["id"] for node in data["nodes"]] == ["person:owner"]
    assert data["edges"] == data["mood_history"] == data["recent_facts"] == []
    assert set(data["stats"]) == STATS
    assert data["stats"]["facts_total"] == data["stats"]["turns_total"] == data["stats"]["requests_today"] == 0
    assert data["stats"]["avg_importance"] is None and data["stats"]["consolidation_last"] is None
    assert not list(tmp_path.iterdir())


def test_an_empty_database_is_an_empty_answer(tmp_path: Path) -> None:
    (tmp_path / "vectors.db").touch()
    assert read_memory(tmp_path / "vectors.db") == ([], [])


def test_a_folder_name_with_special_characters(tmp_path: Path) -> None:
    path = learned(tmp_path / "100% me#mory é & co")
    assert len(read_memory(path)[0]) == 3
    with closing(sqlite3.connect(brain_ui.read_only_uri(path), uri=True)) as conn:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("DELETE FROM memory_entries")


def test_only_the_most_important_facts_are_nodes_but_all_are_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(brain_ui, "RECENT_FACTS", 2)
    rows = [{"content": f"fact {n}", "importance": 3.0 if n == 4 else 1.0} for n in range(1, 21)]
    facts, relations = read_memory(database(tmp_path, BASE + SPEAKER + LEARNING, rows, [("4", "5", "x")]))
    nodes, edges = brain_ui.build_graph(facts, relations, "Sam", limit=4)
    assert [node["id"] for node in nodes[1:]] == ["fact:4", "fact:18", "fact:19", "fact:20"]
    assert len(edges) == 4  # and no relation to a fact that is not shown
    assert len(facts) == 20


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


# ---------------------------------------------------------------- service


async def test_data_needs_the_token(tmp_path: Path) -> None:
    learned(tmp_path / "memory")
    async with serving(feature(tmp_path)) as (session, token, base):
        async with session.get("/brain/data", headers={"Authorization": "Bearer wrong"}) as r:
            assert r.status == 401 and "nodes" not in await r.text()
        async with session.get("/brain/data") as r:
            assert r.status == 200 and r.headers["Cache-Control"] == "no-store"
            data = await r.json()
        assert set(data) == {"nodes", "edges", "stats", "mood_history", "recent_facts"} and set(data["stats"]) == STATS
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
        for name, content_type in {"app.js": "text/javascript", "app.css": "text/css",
                                   "vis-network.min.js": "text/javascript"}.items():
            async with session.get(f"/brain/assets/{name}") as r:
                assert (r.status, r.content_type) == (200, content_type)
                assert await r.read() == ASSETS[name][0].read_bytes()
        for name in ("index.html", "vendor", "LICENSE-MIT", "..%2Fbrain_ui.py", "..%5Cbrain_ui.py", "C:%5Cwin.ini"):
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
    history = ui.snapshot()["mood_history"]
    assert len(history) == 2 and history[0] == {"ts": NOW.isoformat(), "energy": 0.5, "mischief": 0.5}


# ---------------------------------------------------------------- the page's files


def test_the_page_is_safe_and_local() -> None:
    names = ("index.html", "app.js", "app.css")
    page, script, style = ((ASSETS_DIR / name).read_text(encoding="utf-8") for name in names)
    for unsafe in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "title:"):
        assert unsafe not in script
    for text in (page, script, style):
        assert not re.search(r"https?:|url\(|@import", text)
    assert not re.search(r"<style|\sstyle=|\son\w+=|<script(?![^>]*\ssrc=)", page)  # the CSP would block them
    assert {name.rsplit("/", 1)[1] for name in re.findall(r"/brain/assets/[\w.-]+", page)} == set(ASSETS)


def test_the_style_hashes_belong_to_the_vendored_file() -> None:
    """The short styles have no escapes in the script, so their hashes can be computed from its text."""
    script = ASSETS["vis-network.min.js"][0].read_text(encoding="utf-8")
    hashes = {
        "sha256-" + base64.b64encode(hashlib.sha256(style.encode()).digest()).decode()
        for style in re.findall(r'\bA\("([^"\\]+)"\);', script)
    }
    assert "vis-overlay" in script and len(hashes & set(brain_ui.VIS_STYLE_HASHES)) >= 2
