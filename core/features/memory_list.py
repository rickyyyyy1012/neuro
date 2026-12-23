"""What Neuro remembers as a plain list, for the memory page of the desktop app.

``GET /memory/list?speaker_id=all|owner|<guest's id>&state=active|forgotten`` ->
``{"facts": [...], "speakers": [{"speaker_id", "name", "count"}], "actions_enabled"}``, the newest fact first, see ``fact_item``.

- ``forgotten`` lists what ``POST /brain/action`` can restore. What the nightly pass replaced is never listed.
- ``speakers`` is everybody with facts that still count, the owner first, whatever is asked for.
- ``actions_enabled``: whether ``POST /brain/action`` would change a fact now.
- ``200 {"error": "database_unreadable"}`` if ``vectors.db`` is locked or damaged; 400 ``invalid_speaker``, ``invalid_state``.

It only reads, through a read-only connection of its own, like the brain page.
"""

from __future__ import annotations

from collections.abc import Iterable
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
from typing import Any

from aiohttp import web

from core.features._registry import FeatureContext, Route
from core.features.brain_ui import (
    COMMON_HEADERS, SQLITE_TIMEOUT_S, Fact, _columns, _iso, build_people, newest_first, read_facts, read_memory, read_only_uri,
)
from core.features.consolidation import PINNED
from core.learned import valid_speaker
from core.memory import OWNER

EVERYBODY = "all"
STATES = ("active", "forgotten")
COUNT_TIMEOUT_S = 0.05  # the status is asked for all the time, and the event loop waits for this


def count_facts(path: Path) -> dict[str, int]:
    """How many facts still count, the same numbers as on the brain page. An ``sqlite3.Error`` if there is no database."""
    with closing(sqlite3.connect(read_only_uri(path), uri=True, timeout=COUNT_TIMEOUT_S)) as conn:
        present = _columns(conn, "memory_entries")
        guests = f"SUM(speaker_id NOT IN ('{OWNER}', ''))" if "speaker_id" in present else "0"
        current = " AND superseded_by IS NULL" if "superseded_by" in present else ""
        total, of_guests = conn.execute(f"SELECT COUNT(*), {guests} FROM memory_entries WHERE kind = 'fact'{current}").fetchone()
    return {"facts_total": total, "facts_owner": total - (of_guests or 0), "facts_guest": of_guests or 0}


def read_forgotten(path: Path) -> list[Fact]:
    """The facts that the owner forgot on the brain page or here. No file, or a database from before that: none."""
    if not path.is_file():
        return []
    with closing(sqlite3.connect(read_only_uri(path), uri=True, timeout=SQLITE_TIMEOUT_S)) as conn:
        conn.text_factory = lambda raw: raw.decode("utf-8", "replace")
        return read_facts(conn, forgotten=True)


def fact_item(fact: Fact) -> dict[str, Any]:
    return {
        "node_id": fact.node_id, "content": fact.content, "speaker_id": fact.speaker_id, "created_at": _iso(fact.created),
        "updated_at": _iso(fact.updated), "last_retrieved": _iso(fact.last_retrieved), "retrieve_count": fact.retrieve_count,
        "importance": fact.importance, "category": fact.category,
        "topics": [topic for topic in fact.topics if topic != PINNED], "pinned": PINNED in fact.topics,
    }


class MemoryList:
    def __init__(self, ctx: FeatureContext) -> None:
        self.ctx = ctx
        self.path = Path(ctx.memory_dir) / "vectors.db"

    def routes(self) -> list[Route]:
        return [Route("GET", "/memory/list", self.listing)]

    async def listing(self, request: web.Request) -> web.Response:
        speaker_id, state = request.query.get("speaker_id", EVERYBODY), request.query.get("state", STATES[0])
        if speaker_id != EVERYBODY and not valid_speaker(speaker_id):
            return web.json_response({"error": "invalid_speaker"}, status=400, headers=COMMON_HEADERS)
        if state not in STATES:
            return web.json_response({"error": "invalid_state"}, status=400, headers=COMMON_HEADERS)
        try:
            answer = self.read(speaker_id, state)
        except sqlite3.Error as exc:  # an empty list would look as if she had forgotten everything
            print(f"memory list: vectors.db not readable ({type(exc).__name__})", file=sys.stderr)
            answer = {"error": "database_unreadable"}
        return web.json_response(answer, headers=COMMON_HEADERS)

    def read(self, speaker_id: str = EVERYBODY, state: str = "active") -> dict[str, Any]:
        memory = read_memory(self.path, vectors=False)
        found: Iterable[Fact] = read_forgotten(self.path) if state == "forgotten" else memory.facts
        return {
            "facts": [fact_item(fact) for fact in newest_first(found) if speaker_id in (EVERYBODY, fact.speaker_id)],
            "speakers": [
                {"speaker_id": person["speaker_id"], "name": person["name"], "count": person["fact_count"]}
                for person in build_people(memory, self.ctx.config.discord.owner_name)
            ],
            "actions_enabled": self._actions_enabled(),
        }

    def _actions_enabled(self) -> bool:
        page, memory = self.ctx.config.brain_ui, self.ctx.memory
        return page.enabled and page.actions_enabled and memory is not None and memory.enabled and memory.connection is not None


def setup(ctx: FeatureContext) -> MemoryList:
    return MemoryList(ctx)
