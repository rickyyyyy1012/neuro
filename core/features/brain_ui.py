"""The brain dashboard ("Constellation Brain"): a page that shows what Neuro remembers, as a cloud of points in 3D or 2D.

- ``GET /brain``                 the page, and ``GET /brain/assets/<name>`` its files. No token: they hold no data.
- ``GET /brain/data``            what it shows (token needed), see ``BrainUI.snapshot``.
  ``200 {"error": "database_unreadable"}`` if ``vectors.db`` is locked or damaged.
- ``POST /brain/action``         what the owner does to one fact (token needed, in the header), see ``BrainUI.action``.
- ``GET /brain/view`` and ``POST /brain/view``   how the page is set up: look, 2D or 3D, dragged memories (``brain_view.py``).
- ``POST /brain/why``            show the memories behind a reply, see ``BrainUI.show_reply``.

The page is opened as ``/brain?token=...`` and sends the token as a header. What it shows is read through a read-only
connection of its own. Only an action uses the memory's connection, on the event loop like everything else that writes.

``recent_events`` are worked out from what is there anyway (facts, ``logs/consolidation.log``, diary files); nothing
is logged for the page.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Iterable, Sequence
from contextlib import closing
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
import json
import math
from pathlib import Path
import re
import sqlite3
import sys
import time
from typing import Any
from urllib.parse import quote
from uuid import uuid4

from aiohttp import web
import numpy as np

from core import mood, quota, telemetry
from core.features import brain_layout
from core.features._registry import FeatureContext, Route
from core.features.brain_view import BrainView
from core.features.consolidation import LABEL_MAX_CHARS, MAX_IMPORTANCE, PINNED, read_topics
from core.features.diary import strip_cues
from core.history import one_line, parse_ts, zone_of
from core.learned import Learned
from core.memory import DEFAULT_IMPORTANCE, OWNER, serialize_vector, without_day

ASSETS_DIR = Path(__file__).resolve().parent / "brain_ui_assets"
ASSETS = {  # everything that is served; a name from a request is only ever looked up here
    "app.js": (ASSETS_DIR / "app.js", "text/javascript"),
    "cloud.js": (ASSETS_DIR / "cloud.js", "text/javascript"),
    "studio.js": (ASSETS_DIR / "studio.js", "text/javascript"),
    "recap.js": (ASSETS_DIR / "recap.js", "text/javascript"),
    "dom.js": (ASSETS_DIR / "dom.js", "text/javascript"),
    "logic.mjs": (ASSETS_DIR / "logic.mjs", "text/javascript"),
    "app.css": (ASSETS_DIR / "app.css", "text/css"),
    "three.module.min.js": (ASSETS_DIR / "vendor" / "three.module.min.js", "text/javascript"),
}
CSP = "; ".join((
    "default-src 'none'",
    "script-src 'self'",
    "style-src 'self'",
    "img-src 'self' data:",
    "connect-src 'self'",
    "base-uri 'none'",
    "form-action 'none'",
    "frame-ancestors 'none'",
))
COMMON_HEADERS = {"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"}
PAGE_HEADERS = {**COMMON_HEADERS, "Content-Security-Policy": CSP, "Referrer-Policy": "no-referrer"}

DATA_VERSION = 1
# Checked for colour blindness next to each other on the page's background; the page also writes the names next to the groups.
GROUP_COLORS = ("#338CED", "#E76624", "#00A888", "#D28E05", "#E24D8B", "#9887EF")
OTHER_GROUP, OTHER_COLOR = "other", "#8A919E"
MAX_FACT_NODES = 600
RETRIEVED_DAYS = 30
BOOST = 0.5
FORGOTTEN = "manual"  # in superseded_by: forgotten on the page, not replaced by another fact
ACTIONS = ("pin", "boost", "forget", "restore")  # and "edit", which needs more than the id: see BrainUI.action
FACT_MAX_CHARS = 1000  # of one that is written on the page: what a prompt has of a memory
REPLIES = 25  # of hers, the newest, with the memories behind them
REPLY_CHARS = 300
ASKED_CHARS = 120
SHOW_REPLY_S = 60  # how long a reply that was clicked in the app waits for the page to open
LABEL_CHARS = 40
DETAIL_CHARS = 120
DIARY_SHOWN = 30  # entries, the newest; whole ones, and the page asks for them every 5 seconds
MOOD_HOURS = 24
MOOD_POINTS = 96
MOOD_LINES = 3000  # the end of the file that is read: more than a day has, even with one line a minute
NEW_FACT_EVENTS = 20
RETRIEVAL_EVENTS = 20
RETRIEVAL_HOURS = 24
CONSOLIDATION_EVENTS = 10
DIARY_EVENTS = 10
MAX_EVENTS = 50
SQLITE_TIMEOUT_S = 0.5  # the event loop waits for it; the page asks again in 5 seconds
PASS_KINDS = {  # what the nightly pass counts -> how the page says it, for one and for more
    "importance": ("rating", "ratings"), "merges": ("merge", "merges"), "topics": ("fact sorted by topic", "facts sorted by topic"),
    "relations": ("link", "links"), "notes_to_self": ("note to self", "notes to self"),
    "relationship_notes": ("relationship note", "relationship notes"), "curiosity": ("question", "questions"),
}
_NODE_ID = re.compile(r"mem:([0-9]{1,18})")
_DIARY_NAME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\.md")
_FRONT_MATTER = re.compile(r"\A---\n.*?\n---\n", re.DOTALL)

# Column -> what stands in for it in a database that does not have it yet.
_COLUMNS = {
    "id": "NULL", "ts": "NULL", "content": "''", "speaker_id": "NULL", "importance": "NULL", "last_retrieved": "NULL",
    "retrieve_count": "0", "topics": "NULL", "category": "NULL", "consolidated_at": "NULL",
}


@dataclass(frozen=True, slots=True)
class Fact:
    id: int
    content: str
    speaker_id: str
    created: datetime | None
    importance: float
    last_retrieved: datetime | None
    retrieve_count: int
    topics: tuple[str, ...]
    category: str | None
    consolidated: datetime | None

    @property
    def node_id(self) -> str:
        return f"mem:{self.id}"

    @property
    def updated(self) -> datetime | None:
        return max((at for at in (self.created, self.consolidated) if at), default=None)

    @property
    def age_key(self) -> tuple[float, int]:
        return (self.created.timestamp() if self.created else 0.0, self.id)


@dataclass(frozen=True, slots=True)
class Memory:
    """What is in ``vectors.db`` at one moment."""

    facts: list[Fact] = field(default_factory=list)  # those that still count, oldest id first
    relations: list[tuple[int, int, str]] = field(default_factory=list)
    embeddings: dict[int, np.ndarray] = field(default_factory=dict)  # of the facts; may lack some, or all
    guests: list[str] = field(default_factory=list)  # everybody who ever said something, in order of appearance


# ---------------------------------------------------------------- reading vectors.db


def read_only_uri(path: Path) -> str:
    """An SQLite URI that never creates the file. ``?``, ``#`` and ``%`` in a folder name must not end the path."""
    posix = path.resolve().as_posix()
    return f"file://{'' if posix.startswith('/') else '/'}{quote(posix, safe='/:')}?mode=ro"


def _number(raw: object, default: float) -> float:
    try:
        value = float(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return value if math.isfinite(value) else default


def parse_topics(raw: object) -> tuple[str, ...]:
    """The names in a JSON array, each on one line. Anything damaged is no topic."""
    try:
        values = json.loads(raw) if isinstance(raw, str) else None
    except ValueError:
        return ()
    if not isinstance(values, list):
        return ()
    names = (one_line(value, 60) for value in values if isinstance(value, str))
    return tuple(name for name in names if name)


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}


def _read_embeddings(conn: sqlite3.Connection, wanted: Iterable[int]) -> dict[int, np.ndarray]:
    """The stored vectors. Without the table or the sqlite-vec extension there are none, and the layout does without."""
    try:
        import sqlite_vec

        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        conn.enable_load_extension(False)
        # One by one: any other query reads the vectors of all turns as well, and there are far more of those.
        rows = ((key, conn.execute("SELECT embedding FROM memory_vectors WHERE entry_id = ?", (key,)).fetchone())
                for key in wanted)
        return {key: np.frombuffer(row[0], dtype=np.float32) for key, row in rows if row is not None}
    except (ImportError, AttributeError, ValueError, TypeError, sqlite3.Error):
        return {}


def read_facts(conn: sqlite3.Connection, *, forgotten: bool = False) -> list[Fact]:
    """Every fact that still counts, or else those that were forgotten here and can be restored. Oldest id first."""
    present = _columns(conn, "memory_entries")
    if not present or (forgotten and "superseded_by" not in present):
        return []
    wanted = ", ".join(name if name in present else default for name, default in _COLUMNS.items())
    state = " AND superseded_by = ?" if forgotten else " AND superseded_by IS NULL" if "superseded_by" in present else ""
    rows = conn.execute(f"SELECT {wanted} FROM memory_entries WHERE kind = 'fact'{state} ORDER BY id", (FORGOTTEN,) * forgotten).fetchall()
    return [
        Fact(
            id=int(entry_id), content=str(content), speaker_id=str(speaker or OWNER), created=parse_ts(ts),
            importance=_number(importance, DEFAULT_IMPORTANCE), last_retrieved=parse_ts(retrieved),
            retrieve_count=int(_number(count, 0)), topics=parse_topics(topics),
            category=one_line(str(category), 60) if category else None, consolidated=parse_ts(consolidated),
        )
        for entry_id, ts, content, speaker, importance, retrieved, count, topics, category, consolidated in rows
    ]


def read_memory(path: Path, *, vectors: bool = True) -> Memory:
    """Every fact that still counts, with its vector, and the relations. No file, or no table yet: nothing."""
    if not path.is_file():
        return Memory()
    with closing(sqlite3.connect(read_only_uri(path), uri=True, timeout=SQLITE_TIMEOUT_S)) as conn:
        conn.text_factory = lambda raw: raw.decode("utf-8", "replace")
        conn.execute("BEGIN")  # all of it from the same moment
        present = _columns(conn, "memory_entries")
        if not present:
            return Memory()
        facts = read_facts(conn)
        relations: list[tuple[int, int, str]] = []
        if {"src_id", "dst_id", "relation"} <= _columns(conn, "relations"):
            for src, dst, relation in conn.execute("SELECT src_id, dst_id, relation FROM relations ORDER BY rowid"):
                try:
                    relations.append((int(src), int(dst), one_line(str(relation or ""), 60)))
                except (TypeError, ValueError):
                    continue
        guests: list[str] = []
        if "speaker_id" in present:  # rows are never deleted, so this order only ever grows at its end
            speakers = conn.execute("SELECT speaker_id FROM memory_entries GROUP BY speaker_id ORDER BY MIN(id)")
            guests = [str(speaker) for (speaker,) in speakers if speaker and speaker != OWNER]
        embeddings = _read_embeddings(conn, [fact.id for fact in facts]) if vectors else {}
        return Memory(facts, relations, embeddings, guests)


# ---------------------------------------------------------------- changing one fact


class ActionError(Exception):
    """An action that was not done. The code is for the page, the status for HTTP."""

    def __init__(self, code: str, status: int) -> None:
        super().__init__(code)
        self.code, self.status = code, status


async def read_change(request: web.Request, enabled: bool) -> dict[str, Any]:
    """The body of a request that changes the memory, once it is certain that it comes from one of our own pages."""
    if not enabled:
        raise ActionError("actions_disabled", 403)
    # The service takes the token from the address too, which any other site could link or post a form to. Without it
    # there, it was the header that the service has checked. Another site can send neither that nor JSON.
    if "token" in request.query:
        raise ActionError("token_in_address", 400)
    if request.content_type != "application/json":
        raise ActionError("json_required", 400)
    try:
        body = await request.json()
    except (ValueError, LookupError, RecursionError):  # LookupError: an unknown charset
        raise ActionError("bad_body", 400) from None
    if not isinstance(body, dict):
        raise ActionError("bad_body", 400)
    return body


def _open_for_change(conn: sqlite3.Connection, needed: set[str]) -> set[str]:
    """The columns of the facts, once it is certain that one can be changed."""
    present = _columns(conn, "memory_entries")
    if not needed <= present:
        raise ActionError("database_too_old", 409)
    if conn.in_transaction:  # left open by a write that failed, see consolidation.apply_to_database
        conn.commit()
    return present


def read_edit(body: dict[str, Any]) -> tuple[str, str | None]:
    """The new wording and group of a fact. Null is no group of its own: then its first topic is its group again."""
    content, category = body.get("content"), body.get("category")
    if not isinstance(content, str) or not (content := without_day(" ".join(content.split())).strip()) or len(content) > FACT_MAX_CHARS:
        raise ActionError("bad_content", 400)
    if category is not None:
        category = one_line(category, LABEL_MAX_CHARS) if isinstance(category, str) else ""
        if not category or category.lower() == PINNED:
            raise ActionError("bad_group", 400)
    return content, category


def apply_edit(conn: sqlite3.Connection, entry_id: int, content: str, category: str | None, vector: bytes) -> None:
    """Give a fact another wording and another group, in a transaction. It keeps its id, so its links and its place stay.

    ``vector`` is the embedding of ``content``: without a new one the fact would still be found by what it said before.
    """
    _open_for_change(conn, {"category", "superseded_by", "speaker_id"})
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT content, speaker_id FROM memory_entries WHERE id = ? AND kind = 'fact' AND superseded_by IS NULL", (entry_id,)
        ).fetchone()
        if row is None:
            raise ActionError("not_found", 404)
        if content != row[0]:
            if conn.execute(
                "SELECT 1 FROM memory_entries WHERE kind = 'fact' AND superseded_by IS NULL AND content = ? AND speaker_id = ? AND id != ?",
                (content, row[1], entry_id),
            ).fetchone():
                raise ActionError("already_known", 409)
            conn.execute("DELETE FROM memory_vectors WHERE entry_id = ?", (entry_id,))
            conn.execute("INSERT INTO memory_vectors (entry_id, embedding) VALUES (?, ?)", (entry_id, vector))
        conn.execute("UPDATE memory_entries SET content = ?, category = ? WHERE id = ?", (content, category, entry_id))


def apply_action(conn: sqlite3.Connection, action: str, entry_id: int) -> None:
    """Pin, boost, forget or restore one fact, in a transaction. No row is ever deleted.

    Only a fact that still counts can be changed, and only one that was forgotten here can be restored: what the nightly
    pass replaced stays replaced.
    """
    present = _open_for_change(conn, {"importance", "topics", "superseded_by"})
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        state, value = ("superseded_by = ?", (FORGOTTEN,)) if action == "restore" else ("superseded_by IS NULL", ())
        row = conn.execute(
            f"SELECT importance, topics FROM memory_entries WHERE id = ? AND kind = 'fact' AND {state}", (entry_id, *value)
        ).fetchone()
        if row is None:
            raise ActionError("not_found", 404)
        if action == "pin":
            topics = read_topics(row[1])
            if PINNED not in topics:
                topics.append(PINNED)
            changes: dict[str, Any] = {"importance": MAX_IMPORTANCE, "topics": json.dumps(topics)}
        elif action == "boost":
            changes = {"importance": min(MAX_IMPORTANCE, _number(row[0], DEFAULT_IMPORTANCE) + BOOST)}
        else:
            changes = {"superseded_by": FORGOTTEN if action == "forget" else None}
            if "forgotten_at" in present:
                changes["forgotten_at"] = datetime.now(timezone.utc).isoformat() if action == "forget" else None
        names = ", ".join(f"{name} = ?" for name in changes)
        conn.execute(f"UPDATE memory_entries SET {names} WHERE id = ?", (*changes.values(), entry_id))


# ---------------------------------------------------------------- the graph


def newest_first(facts: Iterable[Fact]) -> list[Fact]:
    return sorted(facts, key=lambda fact: fact.age_key, reverse=True)


def shown_facts(facts: list[Fact], limit: int = MAX_FACT_NODES) -> list[Fact]:
    """The newest few, because the page lists them, then the most important and recent; oldest id first."""
    ranked = sorted(facts, key=lambda fact: (fact.importance, fact.age_key), reverse=True)
    chosen: dict[int, Fact] = {}
    for fact in (*newest_first(facts)[:NEW_FACT_EVENTS], *ranked):
        if len(chosen) >= limit:
            break
        chosen[fact.id] = fact
    return [chosen[key] for key in sorted(chosen)]


def _shorten(text: str, limit: int) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"


def _iso(moment: datetime | None) -> str | None:
    return moment.isoformat() if moment else None


def person_name(speaker_id: str, owner_name: str) -> str:
    """No names of guests are stored anywhere, so theirs is their id."""
    return owner_name if speaker_id == OWNER else speaker_id


def build_people(memory: Memory, owner_name: str) -> list[dict[str, Any]]:
    """Everybody with facts, the owner first."""
    counts = Counter(fact.speaker_id for fact in memory.facts)
    return [
        {
            "speaker_id": speaker, "name": person_name(speaker, owner_name), "is_owner": speaker == OWNER,
            "fact_count": counts[speaker],
        }
        for speaker in (OWNER, *memory.guests) if counts[speaker]
    ]


def group_name(fact: Fact) -> str:
    """What a fact is about, in one word: the category from the nightly pass, else its first topic."""
    return next((name for name in (fact.category, *fact.topics) if name and name != PINNED), "") or OTHER_GROUP


def build_groups(facts: Sequence[Fact]) -> tuple[list[dict[str, Any]], dict[int, str]]:
    """The groups that are shown, and the name of each fact's. In the order of their oldest fact, so that a group keeps
    its colour and place when others come. Those that would need more colours than there are, are "other"."""
    names = {fact.id: group_name(fact) for fact in facts}
    order = [name for name in dict.fromkeys(names[key] for key in sorted(names)) if name != OTHER_GROUP]
    colors = dict(zip(order, GROUP_COLORS))
    names = {key: name if name in colors else OTHER_GROUP for key, name in names.items()}
    counts = Counter(names.values())
    colors[OTHER_GROUP] = OTHER_COLOR
    return [{"name": name, "color": color, "count": counts[name]} for name, color in colors.items() if counts[name]], names


def build_edges(
    facts: Sequence[Fact], relations: Iterable[tuple[int, int, str]], positions: Places,
    groups: dict[int, str],
) -> list[dict[str, Any]]:
    """The relations, then the close pairs of one group that have none, up to ``EDGES_PER_NODE`` for each fact on average."""
    edges: list[dict[str, Any]] = []
    joined: set[tuple[int, int]] = set()
    for src, dst, relation in dict.fromkeys(relations):
        if src != dst and src in positions and dst in positions:
            edges.append({"from": f"mem:{src}", "to": f"mem:{dst}", "type": "relation", "label": relation, "weight": 1.0})
            joined.add((min(src, dst), max(src, dst)))
    for pair in brain_layout.neighbours(((fact.id, fact.speaker_id) for fact in facts), positions):
        if pair not in joined and groups[pair[0]] == groups[pair[1]] != OTHER_GROUP:
            edges.append({
                "from": f"mem:{pair[0]}", "to": f"mem:{pair[1]}", "type": "neighbour",
                "weight": brain_layout.NEIGHBOUR_WEIGHT,
            })
    return edges[: brain_layout.EDGES_PER_NODE * len(facts)]


Places = dict[int, tuple[float, ...]]


class Layout:
    """The last layout in 3D and in 2D, kept while the same facts are shown: with some hundred of them it takes a third of a second.

    Two threads may use it at once, so what belongs together is replaced together.
    """

    def __init__(self) -> None:
        self._last: tuple[object, tuple[Places, Places]] = (None, ({}, {}))

    def of(self, shown: Sequence[Fact], memory: Memory, groups: dict[int, int]) -> tuple[Places, Places]:
        facts = [(fact.id, fact.speaker_id) for fact in shown]
        speakers = {speaker for _, speaker in facts}
        guests = [guest for guest in memory.guests if guest in speakers]
        # The vector of a fact changes only with its wording.
        key = (facts, guests, set(memory.embeddings), groups, [fact.content for fact in shown])
        known, positions = self._last
        if key != known:
            positions = (
                brain_layout.lay_out(facts, memory.embeddings, guests, groups),
                brain_layout.lay_out(facts, memory.embeddings, guests, groups, flat=True),
            )
            self._last = key, positions
        return positions


Graph = tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]


def build_graph(memory: Memory, limit: int = MAX_FACT_NODES, layout: Layout | None = None) -> Graph:
    """The nodes, the edges and the groups."""
    shown = shown_facts(memory.facts, limit)
    groups, names = build_groups(shown)
    slots = {group["name"]: n for n, group in enumerate(groups) if group["name"] != OTHER_GROUP}
    places = {key: slots[name] for key, name in names.items() if name in slots}
    positions, flat = (layout or Layout()).of(shown, memory, places)
    nodes = [
        {
            "id": fact.node_id, "type": "fact", "label": _shorten(fact.content, LABEL_CHARS), "content": fact.content,
            "speaker_id": fact.speaker_id, "importance": fact.importance, "retrieve_count": fact.retrieve_count,
            "last_retrieved": _iso(fact.last_retrieved), "created": _iso(fact.created), "updated_at": _iso(fact.updated),
            "topics": list(fact.topics), "category": fact.category, "group": names[fact.id], "pos": list(positions[fact.id]),
            "flat": list(flat[fact.id]),
        }
        for fact in shown
    ]
    return nodes, build_edges(shown, memory.relations, positions, names), groups


# ---------------------------------------------------------------- why she said that


def _node_ids(raw: object) -> list[str]:
    ids = raw if isinstance(raw, list) else []
    return [f"mem:{entry_id}" for entry_id in dict.fromkeys(ids[:100]) if type(entry_id) is int and entry_id > 0]


def explained(entry: dict[str, Any], asked: str = "") -> dict[str, Any] | None:
    """A reply with the memories behind it, for the page. None without any, as one from before they were noted."""
    memories = entry.get("memories")
    if not isinstance(memories, dict):
        return None
    found, always = _node_ids(memories.get("found")), _node_ids(memories.get("always"))
    if not found and not always:
        return None
    return {
        "ts": entry["ts"], "asked": _shorten(strip_cues(asked), ASKED_CHARS), "reply": _shorten(strip_cues(entry["content"]), REPLY_CHARS),
        "found": found, "always": always,
    }


def explained_replies(entries: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """The newest replies of one chat that have memories behind them, oldest first. Each with what was said before it."""
    found, asked = [], ""
    for entry in entries:
        if entry["role"] == "user":
            asked = entry["content"]
            continue
        if reply := explained(entry, asked):
            found.append(reply)
        asked = ""  # a second reply in a row, such as one that nobody asked for
    return found[-REPLIES:]


# ---------------------------------------------------------------- what happened


def read_consolidation_log(path: Path) -> list[dict[str, Any]]:
    """The passes in ``logs/consolidation.log``, oldest first. Lines that cannot be read are left out."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    passes: list[dict[str, Any]] = []
    for line in lines:
        try:
            raw = json.loads(line)
        except ValueError:
            continue
        if isinstance(raw, dict) and parse_ts(raw.get("ts")) is not None:
            passes.append(raw)
    return passes


def describe_pass(entry: dict[str, Any]) -> str:
    """``15 new facts: 3 ratings, 4 merges``."""
    if not entry.get("ok"):
        return f"Failed ({one_line(str(entry.get('error') or 'unknown error'), 60)})"
    new = int(_number(entry.get("new"), 0))
    text = f"{new} new fact{'' if new == 1 else 's'}"
    applied = entry.get("applied")
    counts = {str(kind): int(_number(n, 0)) for kind, n in applied.items()} if isinstance(applied, dict) else {}
    done = ", ".join(f"{n} {PASS_KINDS.get(kind, (kind, kind))[n != 1]}" for kind, n in counts.items() if n > 0)
    return f"{text}: {done}" if done else text


def consolidation_events(passes: Iterable[dict[str, Any]], facts: Iterable[Fact]) -> list[tuple[datetime, str]]:
    """The passes that worked, newest first. Without a log, the facts still know when they were gone through."""
    found = [(at, describe_pass(entry)) for entry in passes if entry.get("ok") and (at := parse_ts(entry["ts"]))]
    if not found:
        times = Counter(fact.consolidated for fact in facts if fact.consolidated)
        found = [(at, f"{n} fact{'' if n == 1 else 's'} gone through") for at, n in times.items()]
    return sorted(found, reverse=True)[:CONSOLIDATION_EVENTS]


def build_events(
    facts: list[Fact], shown: set[str], passes: Iterable[dict[str, Any]], diary: Iterable[tuple[datetime, str]],
    now: datetime,
) -> list[dict[str, Any]]:
    """The newest ``MAX_EVENTS``. ``shown``: the ids of the nodes, so that no event leads nowhere. ``diary``: when, which day."""
    events: list[tuple[datetime, str, str | None, str]] = []

    def about(at: datetime, kind: str, fact: Fact) -> None:
        events.append((at, kind, fact.node_id if fact.node_id in shown else None, _shorten(fact.content, DETAIL_CHARS)))

    for fact in newest_first(facts)[:NEW_FACT_EVENTS]:
        if fact.created:
            about(fact.created, "new_fact", fact)
    since = now - timedelta(hours=RETRIEVAL_HOURS)
    used = [(fact.last_retrieved, fact.id, fact) for fact in facts if fact.last_retrieved and fact.last_retrieved >= since]
    for at, _id, fact in sorted(used, key=lambda item: item[:2], reverse=True)[:RETRIEVAL_EVENTS]:
        about(at, "retrieval", fact)
    events += [(at, "consolidation", None, text) for at, text in consolidation_events(passes, facts)]
    events += [(at, "diary", None, f"Entry for {day}") for at, day in sorted(diary, reverse=True)[:DIARY_EVENTS]]
    events.sort(key=lambda event: event[0], reverse=True)
    return [
        {"ts": at.isoformat(), "type": kind, "node_id": node_id, "detail": detail}
        for at, kind, node_id, detail in events[:MAX_EVENTS]
    ]


# ---------------------------------------------------------------- the feature

_Stamp = tuple[int, int]  # mtime and size of a file


def _stamp(path: Path) -> _Stamp | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return stat.st_mtime_ns, stat.st_size


def thinned(points: Sequence[Any], limit: int) -> list[Any]:
    """At most ``limit`` of them, evenly, always with the first and the last."""
    if len(points) <= limit:
        return list(points)
    step = (len(points) - 1) / (limit - 1)
    return [points[round(n * step)] for n in range(limit)]


class BrainUI:
    def __init__(self, ctx: FeatureContext) -> None:
        self.ctx = ctx
        self.memory_dir = Path(ctx.memory_dir)
        self.learned = Learned(self.memory_dir)
        self.view = BrainView(self.memory_dir)
        self._layout = Layout()
        self._clicked: dict[str, Any] | None = None  # the reply that was clicked in the app last, see show_reply
        self._clicked_at = 0.0
        # The page asks every 5 seconds, and these files only grow: read again what has changed.
        # chat id -> user messages per local day, and the replies that can be explained
        self._chats: dict[str, tuple[_Stamp, Counter[date], list[dict[str, Any]]]] = {}
        self._requests: tuple[tuple[_Stamp | None, date], int] | None = None
        self._diary: dict[str, tuple[_Stamp, str]] = {}  # day -> its entry
        self._mood: tuple[_Stamp | None, list[tuple[datetime, dict[str, Any]]]] = (None, [])  # when, and the point

    async def tick(self, now: datetime) -> None:
        mood.record_mood(self.memory_dir, now)

    def routes(self) -> list[Route]:
        if not self.ctx.config.brain_ui.enabled:
            return []
        return [
            Route("GET", "/brain", self.page, public=True),
            Route("GET", "/brain/assets/{name}", self.asset, public=True),
            Route("GET", "/brain/data", self.data),
            Route("POST", "/brain/action", self.action),
            Route("GET", "/brain/view", self.get_view),
            Route("POST", "/brain/view", self.post_view),
            Route("POST", "/brain/why", self.show_reply),
        ]

    async def page(self, _request: web.Request) -> web.Response:
        body = (ASSETS_DIR / "index.html").read_bytes()
        return web.Response(body=body, content_type="text/html", charset="utf-8", headers=PAGE_HEADERS)

    async def asset(self, request: web.Request) -> web.Response:
        found = ASSETS.get(request.match_info["name"])
        if found is None:
            return web.json_response({"error": "not_found"}, status=404, headers=COMMON_HEADERS)
        path, content_type = found
        return web.Response(body=path.read_bytes(), content_type=content_type, charset="utf-8", headers=COMMON_HEADERS)

    async def data(self, _request: web.Request) -> web.Response:
        try:
            memory = read_memory(self.memory_dir / "vectors.db")
            # In a thread, because the bot asks every minute for the numbers in here: with a new fact the layout is made again,
            # and that must not hold up an answer.
            answer = self.snapshot(memory, await asyncio.to_thread(build_graph, memory, layout=self._layout))
        except sqlite3.Error as exc:  # an empty graph would look as if she had forgotten everything
            print(f"brain dashboard: vectors.db not readable ({type(exc).__name__})", file=sys.stderr)
            answer = {"error": "database_unreadable"}
        return web.json_response(answer, headers=COMMON_HEADERS)

    async def action(self, request: web.Request) -> web.Response:
        """``{"action": "pin" | "boost" | "forget" | "restore", "node_id": "mem:<id>"}`` -> ``{"ok": true}``, and
        ``{"action": "edit", "node_id", "content", "category"}`` with what the fact shall say and be about.

        Otherwise ``{"error": "<code>"}`` with a status that fits. The page asks for the data again after it, and nothing
        has to be dropped for that: only the layout is kept, and it notices when a fact comes or goes.
        """
        try:
            body = await read_change(request, self.ctx.config.brain_ui.actions_enabled)
            action, entry_id = self._read_action(body)
            edit = read_edit(body) if action == "edit" else None
            if self._connection() is None:
                raise ActionError("memory_unavailable", 503)
            vector = await self._vector(edit[0]) if edit else b""
            conn = self._connection()  # again: the service may have closed it meanwhile
            if conn is None:
                raise ActionError("memory_unavailable", 503)
            if edit:
                apply_edit(conn, entry_id, *edit, vector)
            else:
                apply_action(conn, action, entry_id)
        except ActionError as exc:
            return web.json_response({"error": exc.code}, status=exc.status, headers=COMMON_HEADERS)
        except sqlite3.Error as exc:
            print(f"brain dashboard: action not done ({type(exc).__name__})", file=sys.stderr)
            return web.json_response({"error": "database_unwritable"}, status=503, headers=COMMON_HEADERS)
        return web.json_response({"ok": True}, headers=COMMON_HEADERS)

    async def _vector(self, text: str) -> bytes:
        """In a thread: the first one after a start loads the model, which takes seconds."""
        try:
            return serialize_vector(await asyncio.to_thread(self.ctx.memory.embed, text))
        except Exception as exc:  # noqa: BLE001 - no model, no network for its download, or anything else that it raises
            print(f"brain dashboard: no embedding for a changed fact ({type(exc).__name__})", file=sys.stderr)
            raise ActionError("memory_unavailable", 503) from None

    async def get_view(self, _request: web.Request) -> web.Response:
        """How the page is set up: ``core/features/brain_view.py``. ``revision`` is also in ``/brain/data``."""
        try:
            return web.json_response({"revision": self.view.revision(), "view": self.view.read()}, headers=COMMON_HEADERS)
        except OSError as exc:
            return self._view_failed(exc)

    async def post_view(self, request: web.Request) -> web.Response:
        """Replace some parts of it: ``{"flat"?, "look"?, "places"?, "presets"?}`` -> ``{"ok": true, "revision"}``.

        It changes no memory, so it does not ask for ``actions_enabled``.
        """
        try:
            revision = self.view.change(await read_change(request, enabled=True))
        except ActionError as exc:
            return web.json_response({"error": exc.code}, status=exc.status, headers=COMMON_HEADERS)
        except OSError as exc:
            return self._view_failed(exc)
        return web.json_response({"ok": True, "revision": revision}, headers=COMMON_HEADERS)

    @staticmethod
    def _view_failed(exc: OSError) -> web.Response:
        print(f"brain dashboard: its view could not be read or saved ({type(exc).__name__})", file=sys.stderr)
        return web.json_response({"error": "view_in_use"}, status=503, headers=COMMON_HEADERS)

    async def show_reply(self, request: web.Request) -> web.Response:
        """The page that is open, or opens within a minute, shows the memories behind this reply: ``{"reply", "memories"}``.

        The desktop app sends it before it opens the page. It cannot tell the page itself, which is another webview.
        """
        try:
            body = await read_change(request, enabled=True)
        except ActionError as exc:
            return web.json_response({"error": exc.code}, status=exc.status, headers=COMMON_HEADERS)
        text = body.get("reply")
        found = explained({"ts": None, "content": text if isinstance(text, str) else "", "memories": body.get("memories")})
        if found is None:
            return web.json_response({"error": "no_memories"}, status=400, headers=COMMON_HEADERS)
        self._clicked, self._clicked_at = {**found, "id": uuid4().hex}, time.monotonic()
        return web.json_response({"ok": True}, headers=COMMON_HEADERS)

    def _read_action(self, body: dict[str, Any]) -> tuple[str, int]:
        action, node_id = body.get("action"), body.get("node_id")
        if action not in (*ACTIONS, "edit"):
            raise ActionError("unknown_action", 400)
        found = _NODE_ID.fullmatch(node_id) if isinstance(node_id, str) else None
        if found is None:
            raise ActionError("bad_node_id", 400)
        return action, int(found[1])

    def _connection(self) -> sqlite3.Connection | None:
        memory = self.ctx.memory
        return memory.connection if memory is not None and memory.enabled else None

    def snapshot(self, memory: Memory | None = None, graph: Graph | None = None) -> dict[str, Any]:
        now = self.ctx.clock()
        owner_name = self.ctx.config.discord.owner_name
        memory = memory or read_memory(self.memory_dir / "vectors.db")
        nodes, edges, groups = graph or build_graph(memory, layout=self._layout)
        people = build_people(memory, owner_name)
        passes = read_consolidation_log(Path(self.ctx.logs_dir) / "consolidation.log")
        self._read_changed_diary()
        written = [
            (datetime.fromtimestamp(stamp[0] / 1e9, tz=now.tzinfo), day) for day, (stamp, _text) in self._diary.items()
        ]
        feeling = mood.MoodState.load(self.memory_dir / mood.DEFAULT_MOOD_PATH.name)
        feeling.decay(now)
        return {
            "version": DATA_VERSION,
            "generated_at": now.isoformat(),
            "settings": {
                "actions_enabled": self.ctx.config.brain_ui.actions_enabled and self._connection() is not None,
                "bloom_default": self.ctx.config.brain_ui.bloom_default,
            },
            "stats": {
                **self._fact_stats(memory.facts, now), **self._activity_stats(now), "people": len(people),
                "topics": len({topic.casefold() for node in nodes for topic in node["topics"]}),  # "Tea" and "tea" are one
                "relations": sum(edge["type"] == "relation" for edge in edges),
            },
            "people": people,
            "nodes": nodes,
            "edges": edges,
            "groups": groups,
            "view_revision": self.view.revision(),
            "clicked_reply": self._clicked if time.monotonic() - self._clicked_at < SHOW_REPLY_S else None,
            "replies": sorted(  # of the chats that the stats above have just read
                (reply for _stamp_, _per_day, replies in self._chats.values() for reply in replies), key=lambda reply: reply["ts"], reverse=True,
            )[:REPLIES],
            "mood": {"energy": round(feeling.energy, 4), "mischief": round(feeling.mischief, 4)},
            "mood_history": self._mood_history(now),
            "recent_events": build_events(memory.facts, {node["id"] for node in nodes}, passes, written, now),
            "notes_to_self": self.learned.notes(),
            "relationships": [
                {"speaker_id": speaker, "name": person_name(speaker, owner_name), "note": note}
                for speaker in self.learned.relationship_speakers() if (note := self.learned.relationship(speaker))
            ],
            "curiosity": [
                {"speaker_id": speaker, "name": person_name(speaker, owner_name), "questions": questions}
                for speaker, questions in self.learned.curiosity().items() if questions
            ],
            "consolidation_history": [{"ts": entry["ts"], "summary": describe_pass(entry)} for entry in reversed(passes)],
            "diary_entries": [
                {"date": day, "text": text} for day, (_stamp_, text) in sorted(self._diary.items(), reverse=True)[:DIARY_SHOWN]
            ],
        }

    def _read_changed_diary(self) -> None:
        seen: dict[str, tuple[_Stamp, str]] = {}
        for path in (self.memory_dir / "diary").glob("*.md"):
            stamp = _stamp(path)
            if stamp is None or not _DIARY_NAME.fullmatch(path.name):
                continue
            known = self._diary.get(path.stem)
            if known is None or known[0] != stamp:
                try:
                    text = path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                known = (stamp, _FRONT_MATTER.sub("", text, count=1).strip())
            seen[path.stem] = known
        self._diary = seen

    def _mood_history(self, now: datetime) -> list[dict[str, Any]]:
        """How the mood moved in the last day, oldest first."""
        stamp = _stamp(self.memory_dir / mood.MOOD_HISTORY_NAME)
        if stamp != self._mood[0]:
            try:
                points = mood.read_mood_history(self.memory_dir, limit=MOOD_LINES)
            except (OverflowError, RecursionError):  # damage that it does not expect must not cost the whole page
                points = []
            # Only real shares: a NaN is not JSON, and the page could read nothing of the answer.
            sound = [point for point in points if 0 <= point["energy"] <= 1 and 0 <= point["mischief"] <= 1]
            moments = [(datetime.fromisoformat(point["ts"]), point) for point in sound]
            self._mood = stamp, sorted(moments, key=lambda moment: moment[0])  # the clock may have been set back
        since = now - timedelta(hours=MOOD_HOURS)
        return thinned([point for at, point in self._mood[1] if since <= at <= now], MOOD_POINTS)

    # --------------------------------------------------------------- stats

    @staticmethod
    def _fact_stats(facts: list[Fact], now: datetime) -> dict[str, Any]:
        since = now - timedelta(days=RETRIEVED_DAYS)
        owners = sum(fact.speaker_id == OWNER for fact in facts)
        return {
            "facts_total": len(facts),
            "facts_owner": owners,
            "facts_guest": len(facts) - owners,
            "facts_retrieved_30d": sum(fact.last_retrieved is not None and fact.last_retrieved >= since for fact in facts),
            "avg_importance": round(sum(fact.importance for fact in facts) / len(facts), 2) if facts else 0.0,
        }

    def _activity_stats(self, now: datetime) -> dict[str, Any]:
        self._read_changed_chats(now)
        days: Counter[date] = Counter()
        for _stamp_, per_day, _replies in self._chats.values():
            days.update(per_day)
        return {
            "turns_total": days.total(),
            "turns_today": days[now.date()],
            "requests_today": self._requests_today(now),
            "requests_limit": quota.daily_limit(self.ctx.config),
            "consolidation_last": self._last_consolidation(),
            "diary_entries": len(self._diary),
            "chats": len(self._chats),
        }

    def _read_changed_chats(self, now: datetime) -> None:
        """Read inline, not in a thread: see ``CompanionService.history_list``."""
        history = self.ctx.history
        if history is None:
            return
        zone = zone_of(now)
        seen: dict[str, tuple[_Stamp, Counter[date], list[dict[str, Any]]]] = {}
        for path in Path(history.base_dir).glob("*.jsonl"):
            stamp = _stamp(path)
            if stamp is None or not history.exists(path.stem):  # gone meanwhile, or not the name of a chat
                continue
            known = self._chats.get(path.stem)
            if known is None or known[0] != stamp:
                try:
                    entries = history.load_entries(path.stem)
                except (OSError, ValueError):  # ValueError: not UTF-8
                    entries = []
                moments = (parse_ts(entry["ts"]) for entry in entries if entry["role"] == "user")
                per_day = Counter(at.astimezone(zone).date() if at else date.min for at in moments)
                known = (stamp, per_day, explained_replies(entries))
            seen[path.stem] = known
        self._chats = seen

    def _requests_today(self, now: datetime) -> int:
        path = Path(self.ctx.config.paths.requests_log)
        key = (_stamp(path), telemetry.quota_day(now))
        if self._requests is None or self._requests[0] != key:
            self._requests = (key, telemetry.requests_today(path, now=now))
        return self._requests[1]

    def _last_consolidation(self) -> str | None:
        try:
            last = json.loads((self.memory_dir / "consolidation.json").read_text(encoding="utf-8"))["last_run"]
        except (OSError, ValueError, KeyError, TypeError):
            return None
        return last if isinstance(last, str) else None


def setup(ctx: FeatureContext) -> BrainUI:
    return BrainUI(ctx)
