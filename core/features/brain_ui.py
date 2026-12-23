"""The brain dashboard: a page that shows what Neuro remembers, as a graph.

- ``GET /brain``                 the page, and ``GET /brain/assets/<name>`` its files. No token: they hold no data.
- ``GET /brain/data``            what it shows (token needed): ``nodes``, ``edges``, ``stats``, ``mood_history``,
  ``recent_facts``. ``200 {"error": "database_unreadable"}`` if ``vectors.db`` is locked or damaged.

The page is opened as ``/brain?token=...`` and sends the token as a header. It only reads: ``vectors.db`` is opened
read-only for every request, so the memory's own connection is never shared.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timedelta
import json
import math
from pathlib import Path
import re
import sqlite3
import sys
from typing import Any
from urllib.parse import quote

from aiohttp import web

from core import mood, telemetry
from core.features._registry import FeatureContext, Route
from core.history import one_line, parse_ts
from core.memory import OWNER

ASSETS_DIR = Path(__file__).resolve().parent / "brain_ui_assets"
ASSETS = {  # everything that is served; a name from a request is only ever looked up here
    "app.js": (ASSETS_DIR / "app.js", "text/javascript"),
    "app.css": (ASSETS_DIR / "app.css", "text/css"),
    "vis-network.min.js": (ASSETS_DIR / "vendor" / "vis-network.min.js", "text/javascript"),
}
# vis-network adds seven <style> elements when it is loaded, first empty (the first hash) and then with their text.
# A hash allows exactly that text, and nothing else.
# They belong to version 10.3.4: after an update of the file, the browser console names the new ones.
VIS_STYLE_HASHES = (
    "sha256-47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU=",
    "sha256-OutIf5hnp68ctx4ThtV5J02g5HTJ5bbu/hkNfqVXWWo=",
    "sha256-4cgFR0//m8/eHo2G/esYsuZetUHlzCUWYM59sfgE9zY=",
    "sha256-uepMTym1NwItBa/XV6ef6fQobLL0A0CNVDM5km5L+nQ=",
    "sha256-gGUn/VMBXCeWm86qX/pOf+4ZDSbe0JcaXXb4rJjw1mA=",
    "sha256-QuPewnJYr+SnQiTnCNHFBw99ExTsz9f8w5320PimEPw=",
    "sha256-IY7YKNHjbzQ1NfAKrBZvBZohgXMtxrqB9PaqhAaT3vg=",
    "sha256-QE7TOEDW7YIlMzvUUnm8boDWeNBN7PBbaaYJjnp34WI=",
)
CSP = "; ".join((
    "default-src 'none'",
    "script-src 'self'",
    f"style-src 'self' {' '.join(repr(value) for value in VIS_STYLE_HASHES)}",
    "img-src 'self' data:",
    "connect-src 'self'",
    "base-uri 'none'",
    "form-action 'none'",
    "frame-ancestors 'none'",
))
COMMON_HEADERS = {"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"}
PAGE_HEADERS = {**COMMON_HEADERS, "Content-Security-Policy": CSP, "Referrer-Policy": "no-referrer"}

MAX_FACT_NODES = 600
RECENT_FACTS = 12
RETRIEVED_DAYS = 30
DEFAULT_IMPORTANCE = 1.5
LABEL_CHARS = 26
SQLITE_TIMEOUT_S = 0.5  # the event loop waits for it; the page asks again in 15 seconds
_DIARY_NAME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\.md")

# Column -> what stands in for it in a database that does not have it yet.
_COLUMNS = {
    "id": "NULL", "ts": "NULL", "content": "''", "speaker_id": "NULL", "importance": "NULL", "last_retrieved": "NULL",
    "retrieve_count": "0", "topics": "NULL",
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

    @property
    def node_id(self) -> str:
        return f"fact:{self.id}"

    @property
    def age_key(self) -> tuple[float, int]:
        return (self.created.timestamp() if self.created else 0.0, self.id)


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


def read_memory(path: Path) -> tuple[list[Fact], list[tuple[int, int, str]]]:
    """Every fact that still counts, oldest id first, and the relations. No file, or no table yet: nothing."""
    if not path.is_file():
        return [], []
    with closing(sqlite3.connect(read_only_uri(path), uri=True, timeout=SQLITE_TIMEOUT_S)) as conn:
        conn.text_factory = lambda raw: raw.decode("utf-8", "replace")
        present = _columns(conn, "memory_entries")
        if not present:
            return [], []
        wanted = ", ".join(name if name in present else default for name, default in _COLUMNS.items())
        current = " AND superseded_by IS NULL" if "superseded_by" in present else ""
        rows = conn.execute(f"SELECT {wanted} FROM memory_entries WHERE kind = 'fact'{current} ORDER BY id").fetchall()
        facts = [
            Fact(
                id=int(entry_id), content=str(content), speaker_id=str(speaker or OWNER), created=parse_ts(ts),
                importance=_number(importance, DEFAULT_IMPORTANCE), last_retrieved=parse_ts(retrieved),
                retrieve_count=int(_number(count, 0)), topics=parse_topics(topics),
            )
            for entry_id, ts, content, speaker, importance, retrieved, count, topics in rows
        ]
        relations: list[tuple[int, int, str]] = []
        if {"src_id", "dst_id", "relation"} <= _columns(conn, "relations"):
            for src, dst, relation in conn.execute("SELECT src_id, dst_id, relation FROM relations ORDER BY rowid"):
                try:
                    relations.append((int(src), int(dst), one_line(str(relation or ""), 60)))
                except (TypeError, ValueError):
                    continue
        return facts, relations


# ---------------------------------------------------------------- the graph


def shown_facts(facts: list[Fact], limit: int = MAX_FACT_NODES) -> list[Fact]:
    """The newest few, because the page lists them, then the most important and recent; oldest id first."""
    newest = sorted(facts, key=lambda fact: fact.age_key, reverse=True)[:RECENT_FACTS]
    ranked = sorted(facts, key=lambda fact: (fact.importance, fact.age_key), reverse=True)
    chosen: dict[int, Fact] = {}
    for fact in (*newest, *ranked):
        if len(chosen) >= limit:
            break
        chosen[fact.id] = fact
    return [chosen[key] for key in sorted(chosen)]


def _shorten(text: str, limit: int = LABEL_CHARS) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"


def person_label(speaker_id: str, owner_name: str) -> str:
    """No names of guests are stored, so theirs is the end of their id."""
    if speaker_id == OWNER:
        return owner_name
    return f"Guest {speaker_id}" if len(speaker_id) <= 6 else f"Guest …{speaker_id[-4:]}"


def _iso(moment: datetime | None) -> str | None:
    return moment.isoformat() if moment else None


def build_graph(
    facts: list[Fact], relations: Iterable[tuple[int, int, str]], owner_name: str, limit: int = MAX_FACT_NODES
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    shown = shown_facts(facts, limit)
    speakers = dict.fromkeys([OWNER, *(fact.speaker_id for fact in facts)])
    nodes: list[dict[str, Any]] = [
        {"id": f"person:{speaker}", "type": "person", "label": person_label(speaker, owner_name), "speaker_id": speaker}
        for speaker in speakers
    ]
    topics: dict[str, str] = {}  # without case -> as the oldest fact writes it, so that a label does not change
    edges: list[dict[str, Any]] = []
    for fact in shown:
        nodes.append({
            "id": fact.node_id, "type": "fact", "label": _shorten(fact.content), "speaker_id": fact.speaker_id,
            "importance": fact.importance, "content": fact.content, "created": _iso(fact.created),
            "last_retrieved": _iso(fact.last_retrieved), "retrieve_count": fact.retrieve_count,
        })
        edges.append({"from": fact.node_id, "to": f"person:{fact.speaker_id}", "type": "speaker"})
        for name in fact.topics:
            topics.setdefault(name.casefold(), name)
        for key in dict.fromkeys(name.casefold() for name in fact.topics):
            edges.append({"from": fact.node_id, "to": f"topic:{key}", "type": "topic"})
    nodes += [{"id": f"topic:{key}", "type": "topic", "label": name} for key, name in topics.items()]
    ids = {fact.id for fact in shown}
    for src, dst, relation in dict.fromkeys(relations):
        if src != dst and src in ids and dst in ids:
            edges.append({"from": f"fact:{src}", "to": f"fact:{dst}", "type": "relation", "label": relation})
    return nodes, edges


# ---------------------------------------------------------------- the feature

_Stamp = tuple[int, int]  # mtime and size of a file


def _stamp(path: Path) -> _Stamp | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return stat.st_mtime_ns, stat.st_size


class BrainUI:
    def __init__(self, ctx: FeatureContext) -> None:
        self.ctx = ctx
        self.memory_dir = Path(ctx.memory_dir)
        # The page asks every 15 seconds, and these files only grow: read again what has changed.
        self._chats: dict[str, tuple[_Stamp, Counter[date]]] = {}  # chat id -> user messages per local day
        self._requests: tuple[tuple[_Stamp | None, date], int] | None = None

    async def tick(self, now: datetime) -> None:
        mood.record_mood(self.memory_dir, now)

    def routes(self) -> list[Route]:
        if not self.ctx.config.brain_ui.enabled:
            return []
        return [
            Route("GET", "/brain", self.page, public=True),
            Route("GET", "/brain/assets/{name}", self.asset, public=True),
            Route("GET", "/brain/data", self.data),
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
            answer = self.snapshot()
        except sqlite3.Error as exc:  # an empty graph would look as if she had forgotten everything
            print(f"brain dashboard: vectors.db not readable ({type(exc).__name__})", file=sys.stderr)
            answer = {"error": "database_unreadable"}
        return web.json_response(answer, headers=COMMON_HEADERS)

    def snapshot(self) -> dict[str, Any]:
        now = self.ctx.clock()
        facts, relations = read_memory(self.memory_dir / "vectors.db")
        nodes, edges = build_graph(facts, relations, self.ctx.config.discord.owner_name)
        newest = sorted(facts, key=lambda fact: fact.age_key, reverse=True)[:RECENT_FACTS]
        return {
            "nodes": nodes,
            "edges": edges,
            "stats": {**self._fact_stats(facts, now), **self._activity_stats(now)},
            "mood_history": [
                point for point in mood.read_mood_history(self.memory_dir)
                if math.isfinite(point["energy"]) and math.isfinite(point["mischief"])
            ],
            "recent_facts": [
                {"id": fact.node_id, "content": fact.content, "created": _iso(fact.created), "speaker_id": fact.speaker_id}
                for fact in newest
            ],
        }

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
            "avg_importance": round(sum(fact.importance for fact in facts) / len(facts), 2) if facts else None,
        }

    def _activity_stats(self, now: datetime) -> dict[str, Any]:
        self._read_changed_chats(now)
        days: Counter[date] = Counter()
        for _stamp_, per_day in self._chats.values():
            days.update(per_day)
        return {
            "turns_total": days.total(),
            "turns_today": days[now.date()],
            "requests_today": self._requests_today(now),
            "requests_limit": self.ctx.config.quota.daily_limit,
            "consolidation_last": self._last_consolidation(),
            "diary_entries": sum(
                _DIARY_NAME.fullmatch(path.name) is not None for path in (self.memory_dir / "diary").glob("*.md")
            ),
            "chats": len(self._chats),
        }

    def _read_changed_chats(self, now: datetime) -> None:
        """Read inline, not in a thread: see ``CompanionService.history_list``."""
        history = self.ctx.history
        if history is None:
            return
        seen: dict[str, tuple[_Stamp, Counter[date]]] = {}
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
                known = (stamp, Counter(at.astimezone(now.tzinfo).date() if at else date.min for at in moments))
            seen[path.stem] = known
        self._chats = seen

    def _requests_today(self, now: datetime) -> int:
        path = Path(self.ctx.config.paths.requests_log)
        key = (_stamp(path), telemetry.quota_day(now))
        if self._requests is None or self._requests[0] != key:
            self._requests = (key, telemetry.today_ok_count(path, now=now))
        return self._requests[1]

    def _last_consolidation(self) -> str | None:
        try:
            last = json.loads((self.memory_dir / "consolidation.json").read_text(encoding="utf-8"))["last_run"]
        except (OSError, ValueError, KeyError, TypeError):
            return None
        return last if isinstance(last, str) else None


def setup(ctx: FeatureContext) -> BrainUI:
    return BrainUI(ctx)
