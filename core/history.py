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

A "New chat" takes its first user message as its title. Its metadata line then has ``"auto_title": true``, until somebody
names the chat on purpose. A chat with that field shows its title like any other, but is not found by it (``find_titled``):
a Discord channel finds its chat by the title, and a chat that only began with the same words must not get the channel's
messages. A title that the chat was made with, or that was set by hand, has no such field, nor has a chat from before it existed.

A reply that Neuro gave as one of a roleplay's characters also has ``"as": "<name>"``, and one in
another voice than the usual one ``"personality": "<name>"`` (``core.personality``). A message that came with
a picture has ``"image": true``; the picture itself is not kept.

A roleplay chat has two more metadata fields, ``"mode": "roleplay"`` and ``"scenario": "..."``; a chat
without ``mode`` is a normal one.

What was read is kept in memory until the file changes, because a turn looks at its chat several times. A line that is
damaged, or was cut off by a crash, is skipped and costs no other message.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone, tzinfo
import json
import os
from pathlib import Path
import re
import sys
import time
from typing import Any

from core.files import while_in_use

DEFAULT_HISTORY_DIR = Path("history")
DEFAULT_TITLE = "New chat"
LEGACY_TITLE = "Legacy"
TITLE_MAX_CHARS = 50
ROLEPLAY_MODE = "roleplay"
ROLEPLAY_TITLE_MAX_CHARS = 100  # Discord's limit for a thread name
SCENARIO_MAX_CHARS = 2000
SCENARIO_PREVIEW_CHARS = 120
_LAST_FILE = "last.json"
_CHATS_KEPT = 16  # in memory, with all their messages
_IN_USE_WAITS_S = (0.002, 0.005, 0.01, 0.02, 0.05, 0.1)  # before each new try; short, because they block the event loop
_ID_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-\d{4}(?:-\d+)?$")

Clock = Callable[[], datetime]
_Stamp = tuple[int, int]  # when a file was changed, and its size


def _default_clock() -> datetime:
    return datetime.now().astimezone()


def is_chat_id(name: str) -> bool:
    """Whether this has the form of a chat's id. Whether there is such a chat is another question."""
    return _ID_RE.match(name) is not None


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


def has_auto_title(meta: dict[str, Any]) -> bool:
    """Whether a chat with this metadata line took its title from its first message. Nobody chose that title for it."""
    return meta.get("auto_title") is True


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
    auto_title: bool = False  # the title is the chat's first message: shown, but the chat is not found by it
    roleplay: bool = False


class ChatHistory:
    """Stores each chat as ``<base_dir>/<chat_id>.jsonl``."""

    def __init__(self, base_dir: Path | str = DEFAULT_HISTORY_DIR, *, clock: Clock | None = None) -> None:
        self.base_dir = Path(base_dir)
        self._clock = clock or _default_clock
        self._lines: dict[str, tuple[_Stamp, list[dict[str, Any]]]] = {}  # the last used ones, the newest at the end
        self._infos: dict[str, tuple[_Stamp, ChatInfo]] = {}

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

    def _stamp(self, chat_id: str) -> _Stamp:
        info = self._path(chat_id).stat()
        return info.st_mtime_ns, info.st_size

    def _read_lines(self, chat_id: str) -> list[dict[str, Any]]:
        """The readable lines of a chat, metadata included. They are kept for the next caller: do not change them."""
        stamp = self._stamp(chat_id)  # before reading: what is added meanwhile makes it out of date, not wrong
        kept = self._lines.pop(chat_id, None)
        if kept is None or kept[0] != stamp:
            items, damaged = _parse(self._path(chat_id).read_bytes())
            if damaged:
                print(f"history warning: skipped {damaged} damaged line(s) of chat {chat_id}", file=sys.stderr)
            kept = (stamp, items)
        self._lines[chat_id] = kept
        while len(self._lines) > _CHATS_KEPT:
            del self._lines[next(iter(self._lines))]
        return kept[1]

    def _forget_lines(self, chat_id: str) -> None:
        self._lines.pop(chat_id, None)
        self._infos.pop(chat_id, None)

    # ------------------------------------------------------------------ api

    def get_meta(self, chat_id: str) -> dict[str, Any]:
        """The chat's metadata line, or ``{}`` if there is no such chat or its first line is damaged.

        Raises OSError for a chat that is there but cannot be read now, as on Windows while another program has it open:
        it may be a roleplay, and must not be taken for a normal chat.
        """

        def first_line() -> bytes:
            with self._path(chat_id).open("rb") as f:
                return f.readline()

        try:
            meta = json.loads(while_in_use(first_line))
        except (FileNotFoundError, ValueError):  # ValueError: not a chat id, not JSON, or not UTF-8
            return {}
        return meta if isinstance(meta, dict) and meta.get("type") == "meta" else {}

    def roleplay_scenario(self, chat_id: str) -> str | None:
        """The scenario of a roleplay chat; None for a normal (or missing) chat. Raises OSError like ``get_meta``."""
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
        image: bool = False, memories: dict[str, list[int]] | None = None,
    ) -> None:
        """Append one message. The first user message auto-titles a "New chat". ``character``: see ``core.features.cast``.

        ``memories``: the facts that Neuro had before her when she wrote it, see ``memories_of`` in ``core.brain``.
        """
        if role not in ("user", "assistant"):
            raise ValueError(f"role must be 'user' or 'assistant', got {role!r}")
        path = self._path(chat_id)
        entry = {"ts": self._now().isoformat(), "role": role, "content": content}
        if character:
            entry["as"] = character
        if personality:
            entry["personality"] = personality
        if image:
            entry["image"] = True
        if memories:
            entry["memories"] = memories
        size, size_now = _add_line(path, _to_line(entry))
        self._keep_appended(chat_id, entry, size, size_now)
        if role == "user":
            try:
                if self.get_meta(chat_id).get("title", DEFAULT_TITLE) == DEFAULT_TITLE:
                    title = default_title(content)
                    self.set_title(chat_id, title, auto=title != DEFAULT_TITLE)  # a message without words gave no title
            except OSError as exc:
                # On Windows the file cannot be replaced while anything reads it, even our own backup. The message is
                # saved, so the append has not failed: the next user message names the chat.
                print(f"history warning: could not name chat {chat_id} ({type(exc).__name__})", file=sys.stderr)
                try:
                    path.with_suffix(".jsonl.tmp").unlink(missing_ok=True)  # what set_title could not put in its place
                except OSError:
                    pass  # in use as well: the next title overwrites it

    def _keep_appended(self, chat_id: str, entry: dict[str, Any], size_before: int, size_now: int) -> None:
        """Add a new message to what is kept of its chat, so that the next turn need not read everything again."""
        kept = self._lines.pop(chat_id, None)
        stamp = self._stamp(chat_id)
        if kept is not None and kept[0][1] == size_before and stamp[1] == size_now:
            self._lines[chat_id] = (stamp, [*kept[1], entry])

    def load_messages(self, chat_id: str) -> list[dict[str, str]]:
        """Return ``[{"role", "content"}]`` in order (metadata and timestamps dropped)."""
        return [
            {"role": str(item["role"]), "content": str(item.get("content", ""))}
            for item in self._read_lines(chat_id)
            if item.get("type") != "meta" and item.get("role") in ("user", "assistant")
        ]

    def load_entries(self, chat_id: str) -> list[dict[str, Any]]:
        """Like ``load_messages`` but with each message's stored ``ts``, and ``as``, ``personality``, ``image`` and ``memories``
        if it has them. All are text, except ``memories``."""
        return [
            {"ts": str(item.get("ts", "")), "role": str(item["role"]), "content": str(item.get("content", "")),
             **{key: str(item[key]) for key in ("as", "personality", "image") if item.get(key)},
             **({"memories": item["memories"]} if isinstance(item.get("memories"), dict) else {})}
            for item in self._read_lines(chat_id)
            if item.get("type") != "meta" and item.get("role") in ("user", "assistant")
        ]

    def set_title(self, chat_id: str, title: str, *, auto: bool = False) -> None:
        """Rewrite the metadata line only: the message lines are kept byte for byte.

        A title is a name that somebody chose, and the chat is found by it from now on. ``auto``: it is what the chat
        began with instead, and is marked so that ``find_titled`` leaves the chat out.
        """
        path = self._path(chat_id)
        raw = path.read_bytes()
        meta = self.get_meta(chat_id)
        if meta:
            _old, _newline, raw = raw.partition(b"\n")
        else:
            meta = {"type": "meta", "id": chat_id, "created_at": self._now().isoformat()}
        meta["title"] = " ".join(title.split()) or DEFAULT_TITLE
        if auto:
            meta["auto_title"] = True
        else:
            meta.pop("auto_title", None)
        tmp = path.with_suffix(".jsonl.tmp")
        tmp.write_bytes(_to_line(meta) + raw)
        os.replace(tmp, path)
        self._forget_lines(chat_id)

    update_title = set_title  # as the service calls it

    def delete_chat(self, chat_id: str) -> None:
        self._path(chat_id).unlink(missing_ok=True)
        self._forget_lines(chat_id)
        if self._read_last() == chat_id:
            try:
                (self.base_dir / _LAST_FILE).unlink(missing_ok=True)
            except OSError:
                pass  # in use. The chat is gone all the same, and the name of one that is gone counts for nothing

    def get_chat(self, chat_id: str) -> ChatInfo:
        stamp = self._stamp(chat_id)
        known = self._infos.get(chat_id)
        if known is None or known[0] != stamp:
            known = self._infos[chat_id] = (stamp, self._describe(chat_id))
        return known[1]

    def _describe(self, chat_id: str) -> ChatInfo:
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
            auto_title=has_auto_title(meta),
            roleplay=meta.get("mode") == ROLEPLAY_MODE,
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
        """The most recent chat that was given this title. Never a roleplay: those are found by id only.

        Nor a chat that took the title from its first message: it only began with these words, and must not get what
        is meant for the chat of that name, such as a Discord channel's messages.
        """
        for info in self.list_chats():
            if info.title == title and not info.auto_title and not info.roleplay:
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


def _to_line(item: dict[str, Any]) -> bytes:
    # "replace": half of an emoji, which a cut-off model reply can end with, is not worth losing the message.
    return json.dumps(item, ensure_ascii=False).encode("utf-8", "replace") + b"\n"


def _add_line(path: Path, line: bytes) -> tuple[int, int]:
    """Write ``line`` at the end of a chat's file, once. Returns the size of the file before and after.

    On Windows a file that another program has open (a backup, a sync, a virus scanner) cannot be opened or written
    for a moment: PermissionError, and that is tried again. If it is still so after the last wait, it is raised. Every
    other error is raised at once: no wait makes a chat that does not exist.
    """
    waits = iter(_IN_USE_WAITS_S)
    while True:
        size: int | None = None  # of the file, as soon as it is open
        try:
            with path.open("r+b") as f:  # FileNotFoundError if there is no such chat
                size = f.seek(0, os.SEEK_END)
                start = b""
                if size:
                    f.seek(-1, os.SEEK_END)
                    if f.read(1) != b"\n":  # a crash cut the last line off: this message must not become part of it
                        start = b"\n"
                f.write(start + line)
            return size, size + len(start) + len(line)
        except PermissionError:
            wait = next(waits, None)
            # A refused write can leave a part of the line in the file: written again, the message would be there twice.
            if wait is None or (size is not None and path.stat().st_size != size):
                raise
            time.sleep(wait)


def _parse(raw: bytes) -> tuple[list[dict[str, Any]], int]:
    """The JSON objects in ``raw``, one a line, and how many lines are something else."""
    items: list[dict[str, Any]] = []
    damaged = 0
    for line in raw.split(b"\n"):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except ValueError:  # not JSON, or not UTF-8
            item = None
        if isinstance(item, dict):
            items.append(item)
        else:
            damaged += 1
    return items, damaged


def parse_ts(raw: object) -> datetime | None:
    if not isinstance(raw, str):
        return None
    try:
        value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def zone_of(now: datetime) -> tzinfo | None:
    """The time zone in which to show other moments to somebody for whom it is ``now``; for ``astimezone``.

    ``datetime.now().astimezone()`` knows only the PC's offset of today. A moment from before the clocks changed had another
    one, so for that it is None: the PC's own zone. That offset has a name too; one without it, or another one, is somebody else's.
    """
    here = now.astimezone()
    ours = isinstance(now.tzinfo, timezone) and (now.utcoffset(), now.tzname()) == (here.utcoffset(), here.tzname())
    return None if ours else now.tzinfo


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
