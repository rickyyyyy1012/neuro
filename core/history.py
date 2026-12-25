"""Per-chat transcript storage for neuro-chat (stdlib only).

Layout (``history/`` at the repo root, gitignored)::

    history/
        2026-12-20-1430.jsonl     one file per chat
        2026-12-20-1430-2.jsonl   same-minute collision gets a numeric suffix
        last.json                 {"chat_id": "..."} - the chat active at last use

Each chat file starts with a metadata line, followed by one message per line::

    {"type": "meta", "id": "...", "title": "New chat", "created_at": "<iso8601>"}
    {"ts": "<iso8601>", "role": "user", "content": "..."}
    {"ts": "<iso8601>", "role": "assistant", "content": "..."}

``updated_at`` is the timestamp of the last message (or ``created_at`` for an
empty chat) and ``message_count`` is derived by scanning the file, so appending
never rewrites existing lines. Renaming rewrites the file's first line.

A reply that Neuro gave as one of a roleplay's characters also has ``"as": "<name>"``, and one in
another voice than the usual one ``"personality": "<name>"`` (``core.personality``). A message that came with
a picture has ``"image": true``; the picture itself is not kept.

A roleplay chat has two more metadata fields, ``"mode": "roleplay"`` and ``"scenario": "..."``; a chat
without ``mode`` is a normal one.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
from typing import Any

DEFAULT_HISTORY_DIR = Path("history")
DEFAULT_TITLE = "New chat"
LEGACY_TITLE = "Legacy"
TITLE_MAX_CHARS = 50
ROLEPLAY_MODE = "roleplay"
ROLEPLAY_TITLE_MAX_CHARS = 100  # Discord's limit for a thread name
SCENARIO_MAX_CHARS = 2000
SCENARIO_PREVIEW_CHARS = 120
_LAST_FILE = "last.json"
_ID_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-\d{4}(?:-\d+)?$")

Clock = Callable[[], datetime]


def _default_clock() -> datetime:
    return datetime.now().astimezone()


def default_title(text: str, limit: int = TITLE_MAX_CHARS) -> str:
    """First user message squashed to one line, cut at a word boundary to ~``limit`` chars."""
    flat = " ".join(text.split())
    if not flat:
        return DEFAULT_TITLE
    if len(flat) <= limit:
        return flat
    cut = flat[:limit]
    space = cut.rfind(" ")
    if space >= limit // 2:
        cut = cut[:space]
    return cut.rstrip(" .,;:-") + "…"


def one_line(text: str, limit: int) -> str:
    """``text`` on one line, cut hard at ``limit`` characters."""
    return " ".join(text.split())[:limit].rstrip()


@dataclass(frozen=True, slots=True)
class ChatInfo:
    id: str
    title: str
    created_at: datetime
    updated_at: datetime
    message_count: int


class ChatHistory:
    """Stores each chat as ``<base_dir>/<chat_id>.jsonl``."""

    def __init__(self, base_dir: Path | str = DEFAULT_HISTORY_DIR, *, clock: Clock | None = None) -> None:
        self.base_dir = Path(base_dir)
        self._clock = clock or _default_clock

    # ----------------------------------------------------------------- paths

    def _path(self, chat_id: str) -> Path:
        if not _ID_RE.match(chat_id):
            raise ValueError(f"invalid chat id: {chat_id!r}")
        return self.base_dir / f"{chat_id}.jsonl"

    def exists(self, chat_id: str) -> bool:
        try:
            return self._path(chat_id).exists()
        except ValueError:
            return False

    def _now(self) -> datetime:
        now = self._clock()
        return now if now.tzinfo is not None else now.astimezone()

    # ------------------------------------------------------------------- io

    def _read_lines(self, chat_id: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        with self._path(chat_id).open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict):
                    items.append(obj)
        return items

    def _write_lines(self, chat_id: str, items: Sequence[dict[str, Any]]) -> None:
        path = self._path(chat_id)
        tmp = path.with_suffix(".jsonl.tmp")
        with tmp.open("w", encoding="utf-8") as f:
            for item in items:
                f.write(json.dumps(item, ensure_ascii=False) + "\n")
        os.replace(tmp, path)

    # ------------------------------------------------------------------ api

    def get_meta(self, chat_id: str) -> dict[str, Any]:
        """The chat's metadata line, or ``{}`` if there is no such chat or no readable metadata."""
        try:
            with self._path(chat_id).open("r", encoding="utf-8") as f:
                meta = json.loads(f.readline())
        except (OSError, ValueError):  # ValueError: not a chat id, not JSON, or not UTF-8
            return {}
        return meta if isinstance(meta, dict) and meta.get("type") == "meta" else {}

    def roleplay_scenario(self, chat_id: str) -> str | None:
        """The scenario of a roleplay chat; None for a normal (or missing) chat."""
        meta = self.get_meta(chat_id)
        return str(meta.get("scenario") or "") if meta.get("mode") == ROLEPLAY_MODE else None

    def create_chat(self, title: str = DEFAULT_TITLE) -> str:
        """Create an empty chat and return its id (``YYYY-MM-DD-HHMM[-N]``)."""
        return self._create(title)

    def create_roleplay_chat(self, title: str, scenario: str) -> str:
        """Like ``create_chat``, for a chat that is a roleplay of ``scenario``."""
        return self._create(title, mode=ROLEPLAY_MODE, scenario=scenario)

    def _create(self, title: str, **extra: str) -> str:
        self.base_dir.mkdir(parents=True, exist_ok=True)
        now = self._now()
        base = now.strftime("%Y-%m-%d-%H%M")
        chat_id, n = base, 1
        while True:
            try:
                # "x" mode makes the uniqueness check atomic.
                with self._path(chat_id).open("x", encoding="utf-8") as f:
                    meta = {"type": "meta", "id": chat_id, "title": title, "created_at": now.isoformat(), **extra}
                    f.write(json.dumps(meta, ensure_ascii=False) + "\n")
                return chat_id
            except FileExistsError:
                n += 1
                chat_id = f"{base}-{n}"

    def append(
        self, chat_id: str, role: str, content: str, character: str | None = None, personality: str | None = None,
        image: bool = False,
    ) -> None:
        """Append one message. The first user message auto-titles a "New chat". ``character``: see ``core.features.cast``."""
        if role not in ("user", "assistant"):
            raise ValueError(f"role must be 'user' or 'assistant', got {role!r}")
        path = self._path(chat_id)
        if not path.exists():
            raise FileNotFoundError(chat_id)
        entry = {"ts": self._now().isoformat(), "role": role, "content": content}
        if character:
            entry["as"] = character
        if personality:
            entry["personality"] = personality
        if image:
            entry["image"] = True
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        if role == "user" and self.get_meta(chat_id).get("title", DEFAULT_TITLE) == DEFAULT_TITLE:
            self.set_title(chat_id, default_title(content))

    def load_messages(self, chat_id: str) -> list[dict[str, str]]:
        """Return ``[{"role", "content"}]`` in order (metadata and timestamps dropped)."""
        return [
            {"role": str(item["role"]), "content": str(item.get("content", ""))}
            for item in self._read_lines(chat_id)
            if item.get("type") != "meta" and item.get("role") in ("user", "assistant")
        ]

    def load_entries(self, chat_id: str) -> list[dict[str, str]]:
        """Like ``load_messages`` but with each message's stored ``ts``, and ``as``, ``personality`` and ``image`` if it has them."""
        return [
            {"ts": str(item.get("ts", "")), "role": str(item["role"]), "content": str(item.get("content", "")),
             **{key: str(item[key]) for key in ("as", "personality", "image") if item.get(key)}}
            for item in self._read_lines(chat_id)
            if item.get("type") != "meta" and item.get("role") in ("user", "assistant")
        ]

    def set_title(self, chat_id: str, title: str) -> None:
        title = " ".join(title.split()) or DEFAULT_TITLE
        items = self._read_lines(chat_id)
        if items and items[0].get("type") == "meta":
            items[0] = {**items[0], "title": title}
        else:
            items.insert(0, {"type": "meta", "id": chat_id, "title": title, "created_at": self._now().isoformat()})
        self._write_lines(chat_id, items)

    def update_title(self, chat_id: str, new_title: str) -> None:
        """Rewrite the metadata line only: the message lines are kept byte for byte (``set_title`` re-encodes them)."""
        meta = self.get_meta(chat_id)
        if not meta:
            self.set_title(chat_id, new_title)
            return
        path = self._path(chat_id)
        _old, newline, messages = path.read_bytes().partition(b"\n")
        meta["title"] = " ".join(new_title.split()) or DEFAULT_TITLE
        tmp = path.with_suffix(".jsonl.tmp")
        tmp.write_bytes(json.dumps(meta, ensure_ascii=False).encode("utf-8") + newline + messages)
        os.replace(tmp, path)

    def delete_chat(self, chat_id: str) -> None:
        self._path(chat_id).unlink(missing_ok=True)
        if self._read_last() == chat_id:
            (self.base_dir / _LAST_FILE).unlink(missing_ok=True)

    def get_chat(self, chat_id: str) -> ChatInfo:
        items = self._read_lines(chat_id)
        meta = items[0] if items and items[0].get("type") == "meta" else {}
        messages = [i for i in items if i.get("type") != "meta"]
        created = parse_ts(meta.get("created_at")) or _mtime(self._path(chat_id))
        updated = parse_ts(messages[-1].get("ts")) if messages else None
        return ChatInfo(
            id=chat_id,
            title=str(meta.get("title") or DEFAULT_TITLE),
            created_at=created,
            updated_at=updated or created,
            message_count=len(messages),
        )

    def list_chats(self) -> list[ChatInfo]:
        """All chats, most recently updated first (ties broken by id, newest first)."""
        if not self.base_dir.exists():
            return []
        chats = [
            self.get_chat(path.stem)
            for path in self.base_dir.glob("*.jsonl")
            if _ID_RE.match(path.stem)
        ]
        chats.sort(key=lambda c: (c.updated_at, c.id), reverse=True)
        return chats

    # --------------------------------------------------------- active chat

    def find_titled(self, title: str) -> str | None:
        """The most recent chat with this title. Never a roleplay: those are found by id only."""
        for info in self.list_chats():
            if info.title == title and self.roleplay_scenario(info.id) is None:
                return info.id
        return None

    def find_chat(self, chat: str) -> str | None:
        """The chat with this id, or else this title; None if there is none."""
        return chat if self.exists(chat) else self.find_titled(chat)

    def _read_last(self) -> str | None:
        path = self.base_dir / _LAST_FILE
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        chat_id = data.get("chat_id") if isinstance(data, dict) else None
        return chat_id if isinstance(chat_id, str) else None

    def set_last_chat_id(self, chat_id: str) -> None:
        """Remember the active chat in ``history/last.json``."""
        self.base_dir.mkdir(parents=True, exist_ok=True)
        (self.base_dir / _LAST_FILE).write_text(json.dumps({"chat_id": chat_id}), encoding="utf-8")

    def last_chat_id(self) -> str | None:
        """The chat recorded in last.json if it still exists, else the most recently updated one."""
        remembered = self._read_last()
        if remembered and self.exists(remembered):
            return remembered
        chats = self.list_chats()
        return chats[0].id if chats else None


def parse_ts(raw: object) -> datetime | None:
    if not isinstance(raw, str):
        return None
    try:
        value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _mtime(path: Path) -> datetime:
    return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)


def migrate_legacy_recent(history: ChatHistory, recent_path: Path) -> str | None:
    """One-time import of a pre-history ``memory/recent.jsonl`` into a "Legacy" chat.

    Only runs when history has no chats yet. Returns the new chat id, or None.
    The recent.jsonl file itself is left in place (it becomes that chat's buffer).
    """
    if history.list_chats() or not recent_path.exists():
        return None
    turns: list[dict[str, str]] = []
    for line in recent_path.read_text(encoding="utf-8").splitlines():
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict) and item.get("role") in ("user", "assistant"):
            turns.append({"role": item["role"], "content": str(item.get("content", ""))})
    if not turns:
        return None
    chat_id = history.create_chat(title=LEGACY_TITLE)
    for turn in turns:
        history.append(chat_id, turn["role"], turn["content"])
    return chat_id


def write_recent_buffer(recent_path: Path, messages: Sequence[dict[str, str]], size: int) -> None:
    """Rewrite memory's recent buffer (recent.jsonl) with the last ``size`` turns of a chat.

    Uses the same line format as ``MemoryStore.add_turn`` (``id`` is None because
    these turns are already indexed in vectors.db from when they were first sent).
    """
    recent_path.parent.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc).isoformat()
    tail = list(messages)[-size:] if size > 0 else []
    with recent_path.open("w", encoding="utf-8") as f:
        for item in tail:
            f.write(json.dumps({"id": None, "ts": now, "role": item["role"], "content": item["content"]}) + "\n")
