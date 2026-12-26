"""What is in the backups, and what restoring one would change, for the backups page of the desktop app. It only reads.

- ``GET /backups`` -> ``{"backups": [...]}``, the newest first, then what earlier restores replaced (``"before_restore"``).
  One that was made while a database was damaged has ``missing``, the names of those that it is without.
- ``GET /backups/{name}`` -> ``{"files": [{"path", "size", "modified_at"}], "chats": [...], "facts": [...], "speakers": [...]}``.
  ``facts`` is null if the database of this backup is damaged.
- ``GET /backups/{name}/chat/{chat_id}`` -> ``{"messages": [...]}``.
- ``GET /backups/{name}/file?path=<path in the backup>&side=backup|now`` -> ``{"kind": "text", "text", "truncated"}``,
  ``{"kind": "database", "tables": [{"name", "rows"}]}`` or ``{"kind": "binary"}``. ``now``: the file that a restore would replace.
- ``GET /backups/{name}/changes`` -> what ``core.restore`` would do: ``files``, ``chats`` and ``memories``, see ``compare``.

Errors are ``200 {"error": "unknown_backup" | "unknown_chat" | "unknown_file" | "unreadable"}``. A name from a request is only ever
looked up among those that exist. Backups are read in a thread, the files in use on the event loop: on Windows an open reader
in a thread would make the brain's rename of such a file fail.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
from typing import Any

from aiohttp import web

from core.backups import DATABASES, missing_in
from core.features._registry import FeatureContext, Route
from core.features.brain_ui import COMMON_HEADERS, SQLITE_TIMEOUT_S, Fact, build_people, newest_first, read_memory, read_only_uri
from core.features.memory_list import count_facts, fact_item
from core.history import DEFAULT_TITLE
from core.restore import (
    ASIDE_PREFIX, KEPT_IF_MISSING, files_in_backup, files_in_use, kept_if_missing, list_restorable,
)

TEXT_MAX_BYTES = 256 * 1024
TEXT_SUFFIXES = {".md", ".json", ".jsonl", ".toml", ".txt"}
SIDES = ("backup", "now")


class ViewError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


# ------------------------------------------------------------------- reading


def made_at(name: str) -> str | None:
    """When a backup was made, from the name of its folder (UTC)."""
    stamp = name.removeprefix(ASIDE_PREFIX)
    try:
        made = datetime.strptime(stamp, "%Y-%m-%d-%H%M%S" if name != stamp else "%Y-%m-%d-%H%M")
    except ValueError:
        return None
    return made.replace(tzinfo=timezone.utc).isoformat()


def _all_files(source: Path) -> dict[str, Path]:
    """Every file in the folder, also one that a restore leaves alone."""
    return {file.relative_to(source).as_posix(): file for file in sorted(source.rglob("*")) if file.is_file()}


def describe_backup(source: Path) -> dict[str, Any]:
    files = _all_files(source)
    try:
        memories = count_facts(source / "vectors.db")["facts_total"]
    except sqlite3.Error:
        memories = None
    return {
        "name": source.name, "kind": "before_restore" if source.name.startswith(ASIDE_PREFIX) else "backup",
        "made_at": made_at(source.name), "size": sum(file.stat().st_size for file in files.values()), "files": len(files),
        "chats": sum(name.startswith("history/") for name in files), "memories": memories,
        **({"missing": list(missing)} if (missing := missing_in(source)) else {}),
    }


@dataclass(slots=True)
class Chat:
    title: str = DEFAULT_TITLE
    roleplay: bool = False
    messages: list[dict[str, Any]] = field(default_factory=list)


def parse_chat(raw: bytes) -> Chat:
    chat = Chat()
    for line in raw.decode("utf-8", "replace").splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if not isinstance(item, dict):
            continue
        if item.get("type") == "meta":
            chat.title, chat.roleplay = str(item.get("title") or DEFAULT_TITLE), item.get("mode") == "roleplay"
        else:
            chat.messages.append(item)
    return chat


def describe_chat(chat_id: str, chat: Chat) -> dict[str, Any]:
    last = chat.messages[-1].get("ts") if chat.messages else None
    return {"chat_id": chat_id, "title": chat.title, "roleplay": chat.roleplay, "message_count": len(chat.messages), "updated_at": last}


def _tables(conn: sqlite3.Connection) -> list[str]:
    """The tables with data of our own: not those of SQLite, and not the search index, which cannot be read without its extension."""
    found = conn.execute("SELECT name, sql FROM sqlite_master WHERE type = 'table' ORDER BY name").fetchall()
    virtual = [name for name, sql in found if str(sql or "").upper().startswith("CREATE VIRTUAL")]
    return [name for name, _ in found
            if name not in virtual and not name.startswith(("sqlite_", *(f"{index}_" for index in virtual)))]


def _open(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(read_only_uri(path), uri=True, timeout=SQLITE_TIMEOUT_S)
    conn.text_factory = bytes  # damaged text must not stop us
    return conn


def _quoted(name: bytes | str) -> str:
    text = name.decode("utf-8", "replace") if isinstance(name, bytes) else name
    return '"' + text.replace('"', '""') + '"'


def table_sizes(path: Path) -> list[dict[str, Any]]:
    with closing(_open(path)) as conn:
        conn.text_factory = str
        return [{"name": name, "rows": conn.execute(f"SELECT COUNT(*) FROM {_quoted(name)}").fetchone()[0]} for name in _tables(conn)]


def database_digest(path: Path) -> bytes:
    """The same for two databases with the same rows. The files differ even then."""
    digest = hashlib.sha256()
    with closing(_open(path)) as conn:
        conn.text_factory = str
        names = _tables(conn)
        conn.text_factory = bytes
        conn.execute("BEGIN")
        for name in names:
            digest.update(name.encode())
            for row in conn.execute(f"SELECT * FROM {_quoted(name)} ORDER BY rowid"):
                digest.update(repr(row).encode())
    return digest.digest()


def read_file(path: Path) -> dict[str, Any]:
    if path.suffix == ".db":
        return {"kind": "database", "tables": table_sizes(path)}
    if path.suffix not in TEXT_SUFFIXES:
        return {"kind": "binary"}
    with path.open("rb") as file:
        raw = file.read(TEXT_MAX_BYTES + 1)
    return {"kind": "text", "text": raw[:TEXT_MAX_BYTES].decode("utf-8", "replace"), "truncated": len(raw) > TEXT_MAX_BYTES}


# ----------------------------------------------------------------- comparing


@dataclass(slots=True)
class State:
    """One side of the comparison."""

    contents: dict[str, bytes]  # of a database: its digest
    facts: list[Fact]
    kept: tuple[str, ...] = KEPT_IF_MISSING  # what a restore leaves alone if it is not in ``contents``


def read_state(files: Mapping[str, Path], kept: tuple[str, ...] = KEPT_IF_MISSING) -> State:
    contents = {name: database_digest(file) if name in DATABASES else file.read_bytes() for name, file in files.items()}
    database = files.get("vectors.db")
    return State(contents, read_memory(database, vectors=False).facts if database else [], kept)


def _action(name: str, backup: State, now: State) -> str:
    if name not in now.contents:
        return "add"
    if name not in backup.contents:
        return "keep" if name in backup.kept else "remove"
    return "same" if backup.contents[name] == now.contents[name] else "overwrite"


def _lines(chat: Chat) -> Counter[str]:
    return Counter(json.dumps(message, sort_keys=True) for message in chat.messages)


def compare(backup: State, now: State) -> dict[str, Any]:
    """What a restore would do.

    - ``files``: ``{"path", "action"}`` with ``add``, ``overwrite``, ``remove``, ``same``, or ``keep`` for one that stays although
      the backup has none.
    - ``chats``: the same, with ``lost`` and ``back``: how many messages would go, and come back.
    - ``memories``: ``lost`` and ``back`` are facts; ``changed`` is how many get an older importance, category or topics.
    """
    names = sorted(backup.contents.keys() | now.contents.keys())
    files = [{"path": name, "action": _action(name, backup, now)} for name in names]
    chats = []
    for item in files:
        name = item["path"]
        if not name.startswith("history/"):
            continue
        old, new = (parse_chat(side.contents.get(name, b"")) for side in (backup, now))
        before, after = _lines(old), _lines(new)
        chats.append({
            "chat_id": Path(name).stem, "title": (new if name in now.contents else old).title, "action": item["action"],
            "lost": (after - before).total(), "back": (before - after).total(),
        })
    # An id alone does not say that it is the same fact: after a restore the next ones get the same ids again.
    unchanged = "vectors.db" in backup.kept and "vectors.db" not in backup.contents
    old_facts, new_facts = ({(fact.id, fact.content, fact.speaker_id): fact for fact in side.facts}
                            for side in (now if unchanged else backup, now))
    details = lambda fact: (fact.importance, fact.category, fact.topics)  # noqa: E731
    return {
        "files": files,
        "chats": chats,
        "memories": {
            "lost": [fact_item(fact) for fact in newest_first(new_facts[key] for key in new_facts.keys() - old_facts.keys())],
            "back": [fact_item(fact) for fact in newest_first(old_facts[key] for key in old_facts.keys() - new_facts.keys())],
            "changed": sum(details(old_facts[key]) != details(new_facts[key]) for key in old_facts.keys() & new_facts.keys()),
        },
    }


# ------------------------------------------------------------------- routes


class BackupsView:
    def __init__(self, ctx: FeatureContext) -> None:
        self.ctx = ctx
        # Where memory/, history/ and backups/ are. The config file is in the same folder.
        self.root = Path(ctx.config_path).parent if ctx.config_path is not None else Path(ctx.memory_dir).resolve().parent

    def routes(self) -> list[Route]:
        return [
            Route("GET", "/backups", self._answering(self.listing)),
            Route("GET", "/backups/{name}", self._answering(self.contents)),
            Route("GET", "/backups/{name}/chat/{chat_id}", self._answering(self.chat)),
            Route("GET", "/backups/{name}/file", self._answering(self.file)),
            Route("GET", "/backups/{name}/changes", self._answering(self.changes)),
        ]

    @staticmethod
    def _answering(read: Callable[[web.Request], Awaitable[dict[str, Any]]]) -> Callable[[web.Request], Awaitable[web.Response]]:
        async def handler(request: web.Request) -> web.Response:
            try:
                answer = await read(request)
            except ViewError as exc:
                answer = {"error": exc.code}
            except (OSError, sqlite3.Error) as exc:  # damaged, locked, or rotated away just now
                print(f"backups: not readable ({type(exc).__name__})", file=sys.stderr)
                answer = {"error": "unreadable"}
            return web.json_response(answer, headers=COMMON_HEADERS)

        return handler

    def _source(self, request: web.Request) -> Path:
        wanted = request.match_info["name"]
        for source in list_restorable(self.ctx.config, self.root):
            if source.name == wanted:
                return source
        raise ViewError("unknown_backup")

    async def listing(self, _request: web.Request) -> dict[str, Any]:
        def read() -> list[dict[str, Any]]:
            return [describe_backup(source) for source in list_restorable(self.ctx.config, self.root)]

        return {"backups": await asyncio.to_thread(read)}

    async def contents(self, request: web.Request) -> dict[str, Any]:
        return await asyncio.to_thread(self._contents, self._source(request))

    def _contents(self, source: Path) -> dict[str, Any]:
        files = _all_files(source)
        chats = [describe_chat(file.stem, parse_chat(file.read_bytes()))
                 for name, file in files.items() if name.startswith("history/") and file.suffix == ".jsonl"]
        chats.sort(key=lambda chat: (str(chat["updated_at"] or ""), chat["chat_id"]), reverse=True)
        facts: list[dict[str, Any]] | None = None
        speakers: list[dict[str, Any]] = []
        try:
            memory = read_memory(source / "vectors.db", vectors=False)
        except sqlite3.Error as exc:  # the rest can still be looked at
            print(f"backups: vectors.db not readable ({type(exc).__name__})", file=sys.stderr)
        else:
            facts = [fact_item(fact) for fact in newest_first(memory.facts)]
            speakers = [{"speaker_id": person["speaker_id"], "name": person["name"], "count": person["fact_count"]}
                        for person in build_people(memory, self.ctx.config.discord.owner_name)]
        return {
            "files": [{"path": name, "size": file.stat().st_size,
                       "modified_at": datetime.fromtimestamp(file.stat().st_mtime, timezone.utc).isoformat()}
                      for name, file in files.items()],
            "chats": chats, "facts": facts, "speakers": speakers,
        }

    async def chat(self, request: web.Request) -> dict[str, Any]:
        file = files_in_backup(self._source(request)).get(f"history/{request.match_info['chat_id']}.jsonl")
        if file is None:
            raise ViewError("unknown_chat")
        return {"messages": parse_chat(await asyncio.to_thread(file.read_bytes)).messages}

    async def file(self, request: web.Request) -> dict[str, Any]:
        source, path, side = self._source(request), request.query.get("path", ""), request.query.get("side", SIDES[0])
        if side not in SIDES:
            raise ViewError("unknown_file")
        now = side == "now"
        file = (files_in_use(self.ctx.config, self.root) if now else _all_files(source)).get(path)
        if file is None:
            raise ViewError("unknown_file")
        return read_file(file) if now else await asyncio.to_thread(read_file, file)

    async def changes(self, request: web.Request) -> dict[str, Any]:
        backup = await asyncio.to_thread(lambda source: read_state(files_in_backup(source), kept_if_missing(source)), self._source(request))
        return compare(backup, read_state(files_in_use(self.ctx.config, self.root)))


def setup(ctx: FeatureContext) -> BackupsView:
    return BackupsView(ctx)
