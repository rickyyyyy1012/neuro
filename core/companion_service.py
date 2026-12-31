"""Always-on local companion service (aiohttp), bound to loopback only.

One process owns the brain, history writes, TTS and the proactive scheduler; the terminal and the
Discord bot are WebSocket clients. It runs until Ctrl+C.

Endpoints (``token`` = random per-start secret, passed as ``?token=`` or
``Authorization: Bearer <token>``):

- ``GET  /health``                    -> ``{"ok": true}`` (no token)
- ``GET  /ws?token=...``              -> WebSocket (see "WS messages"). Bad token -> 401 before upgrade.
                                         ``&client=terminal|discord|other`` tags the client. No tag, or
                                         an unknown one, = ``other``, which behaves like a terminal.
                                         ``&bot=<any id>``: of the bot's process, to tell a new one from one that is back.
- ``GET  /tts/{id}?token=...``        -> ``audio/mpeg`` for a reply id, sent while it is made; 404 if unknown.
- the endpoints of the plug-in features (``core/features/_registry.py``), with the same token. Those of the desktop app:
  ``GET /settings`` and ``POST /settings``, ``POST /keys`` (``settings_api``), ``GET /memory/list`` (``memory_list``),
  and ``GET /backups...`` (``backups_view``).
- ``POST /proactive/test?token=...``  -> runs one proactive turn, broadcasts it, returns it.
- ``GET  /status?token=...``          -> ``{"ok_count", "daily_limit", "remaining", "mood", "model", "requests", "model_limit"}``.
                                         ``requests`` is today's count of each model, which has a limit of ``model_limit``; the
                                         first three are of all models together. ``model`` is the one that answers now.
                                         For the desktop app, which asks every 5 seconds, also ``service_up`` (true),
                                         ``service_started_at``, ``version``, ``thinking_level``, ``requests_today`` and
                                         ``requests_limit`` (= the first two), ``memory`` ``{"facts_total", "facts_owner",
                                         "facts_guest"}`` (null: it is off, or cannot be read now), ``consolidation_last``
                                         (null: never), ``bot_connected``, ``bot_in_voice``, ``voice_muted``, ``active_chat``
                                         ``{"chat_id", "title"}`` (where turns without a chat go; the id is null until that
                                         chat exists), ``chats_count``, and with backups on ``backup`` ``{"last_at", "error"}``
                                         (null: none yet, and nothing is wrong).
- ``GET  /history/list?token=...``    -> ``[{"chat_id", "title", "auto_title", "updated_at", "message_count"}]``, newest
                                         first. ``auto_title`` (true or false): the title is the chat's first message, and
                                         nobody chose it. A title in ``[discord]`` or in a request never means such a chat.
- ``GET  /history/{chat_id}/messages?token=...`` -> ``[{"ts", "role", "content"}]``; 404 if unknown.
- ``POST /history/append`` ``{"chat_id", "speaker", "turns": [{"role", "content"}]}`` -> ``{"ok", "appended"}``: turns without a
                                         model call (the bot's slash commands). ``chat_id`` may be a title, as in a chat
                                         message, but no chat is created: 400 ``unknown_chat``. 400 ``invalid_turns`` too.
- ``POST /history/new``               -> ``{"ok", "chat_id", "title"}``: a new, empty chat, which its first message names.
                                         A chat message for an id that does not exist goes to the active chat.
- ``POST /history/delete`` ``{"chat_id"}`` -> ``{"ok"}``: deletes the chat's file, for good, and what the brain kept of its
                                         turns that failed. Facts and backups keep what they have. 404 ``not_found``; 409 ``busy`` during a turn, which could belong to it.
- ``POST /rp/start``  ``{"scenario", "title"?}`` -> ``{"ok", "chat_id", "title", "scenario"}``: a new roleplay chat.
                                         Without a title the model makes one. 400 for a bad scenario.
- ``POST /rp/rename`` ``{"chat_id", "new_title"}`` -> ``{"ok"}``; 404 if unknown, 400 without a title.
- ``GET  /rp/meta/{chat_id}``         -> ``{"mode", "scenario_preview", "title"}``; ``mode`` is null for a
                                         normal chat; 404 if unknown.

WS messages, client -> server:

- ``{"type": "chat", "text", "image_b64"?, "image_mime"?, "chat_id"?, "request_id"?, "source"?,
  "reply_to"?, "speaker"?, "channel_id"?, "typed"?}`` (``source`` is only honoured from ``other`` clients; the tag decides for the rest).
  ``reply_to`` = ``{"message_id", "author_name", "is_from_bot", "content"}``: the Discord message
  this one answers; it goes into the prompt, not into the saved history.
  ``speaker`` = ``{"id", "name", "is_owner"}``: who wrote it, honoured for Discord turns only (every
  other turn is the owner's). It goes into the system instruction, not into the saved history.
  For Discord and ``watch`` turns ``chat_id`` may be a chat title; the brain creates that chat on first use.
  An id (not a title) of a chat that no longer exists is the error ``unknown_chat``: a roleplay goes by its id, and must not
  go on as a normal chat. Names in ``[discord]`` are always taken as titles.
  ``channel_id`` is the Discord channel or thread it was written in: for the log and for reminders, ``chat_id`` decides.
  ``typed`` is what of ``text`` a Discord user typed themselves, without attached files or forwarded messages. Without it,
  all of ``text`` was; ``""``: nothing was.
  Whether a turn is roleplay follows from the chat's own metadata, whichever client sends it.
- ``{"type": "voice_state", "in_voice", "muted", "channel_id"}`` from the Discord bot: whether it is in a
  voice call (forgotten when that socket closes).

WS messages, server -> client:

- ``{"type": "reply", "id", "reply", "mood", "source": "chat", "request_id", "chat_id", "user_text",
  "has_image", "input_source", "display", "speak", "react"?, "memories"?}`` (broadcast to every client, so each one sees
  every turn; ``request_id`` echoes the sender's, else null, and so does ``chat_id``; ``react`` is an
  emoji the Discord bot puts on the user's message; ``memories`` are the ids of the facts that she had before her,
  ``{"found": [...], "always": [...]}``, see ``memories_of`` in ``core/brain.py``. A ``proactive`` one can have them too)
- ``{"type": "proactive", "id", "reply", "mood", "source": "proactive", "input_source", "display",
  "speak"}`` (broadcast)
- ``{"type": "user_message", "text", "source", "chat_id", "request_id", "has_image", "reply_to"?,
  "speaker"?}``
  before the reply: Discord-typed turns go to every client, terminal-typed turns to Discord clients only.
  ``source`` is ``discord-reaction`` when the user put an emoji on one of the bot's messages (that is kept for the next
  prompt and the nightly reflection, without a model call, and gets no reply), and ``discord-voice`` for something said
  in a Discord call
  A chat message that comes while another one is answered waits for its turn. Plain messages that one person sent to one
  chat meanwhile become one turn, with their texts on lines of their own: it has the ``request_id`` of the last, and
  ``merged`` (also in an error) lists those of the others. One of them may have a picture. ``watch`` never waits,
  because its picture would be old.
  If the message that is answered was typed too, and nothing has come of it yet (no tool was used), then its turn
  starts over with the new one in it, so that three quick messages get one answer. That is why the ``user_message`` of a
  typed turn comes only just before its reply. What the bot asked is also dropped when its connection ends: it asks
  again when it is back. A turn that cannot be dropped any more goes on, and its reply is kept for ``KEEP_ANSWERS_S``: a
  bot that connects gets it, with the ``channel_id`` of the question. If the bot asks the same again meanwhile (the same
  ``request_id``, or while the turn runs, from a bot that was started anew, the same text in the same chat), there is no
  second turn. The one reply has the new ``request_id`` then, and ``merged`` has all the others.
- ``{"type": "error", "error", "detail"?, "request_id"?, "merged"?}`` (to the sender only). ``busy``: too many are waiting. ``timeout``: the turn
  took over two minutes and was given up. ``detail`` is our own Gemini error text, e.g. the invalid-JSON snippet.

Proactive scheduler: the activity signal is chat. The last message from any client (typed, said in a
call, or a reaction; not ``watch``, which is a timer) decides whether the IdleController is awake,
sleepy or asleep; starting the service counts as activity too. Every ``[idle] scheduler_interval_s`` the
server ticks it and, unless a chat is in flight or the last turn (``watch`` included) ended less than
``[idle] quiet_after_s`` ago, asks ``IdleController.maybe_proactive(now, QuotaGuard)`` for a seed (that
call enforces not-asleep, cooldown, the per-hour cap and the daily-quota reserve). So Neuro may speak up
between ``quiet_after_s`` and ``asleep_after_s`` after the last message, then stays quiet until the next one.
Proactive turns go to ``[discord] active_chat_id``; none are made while that is a roleplay chat.

Reply routing (every reply/proactive payload): ``input_source`` is ``terminal`` (typed in the
terminal), ``screenshot``, ``proactive``, ``discord``, ``discord-reaction``, ``discord-voice`` (said in a
Discord call), ``watch`` (the bot's periodic screenshot, always the owner's) or ``brief`` (the daily brief, a
``reply`` that answers nothing: no ``request_id``, an empty ``user_text``); ``display`` is ``terminal``
for terminal-typed turns and ``all`` (terminal + Discord) otherwise. The Discord bot also mirrors
terminal-typed turns unless ``[discord] mirror_terminal = false``.
``speak`` is whether the Discord bot says the reply in its voice call, the only place where Neuro is heard:
true while the bot is in a call and not muted, except for terminal-typed turns, ``discord-reaction``,
``brief`` and emoji-only replies.

Lifetime: the service runs until SIGINT. With ``[service] shutdown_on_last_client = true`` or
``persistent = false`` it sets ``orphaned`` and exits once no client has been connected for
``[companion] orphan_timeout_s``.

Backups: with ``[backup] enabled`` the scheduler loop also copies memory and history every ``every_hours``,
at startup or on a later tick (``backup_tick``, ``core/backups.py``). Never with ``--fake``.

Run with ``python -m core.companion_service [--port N] [--fake] [--service-file PATH] [--config PATH]``.
The port and token are also written to ``<memory_dir>/service.json`` (gitignored) so local clients can
find it; see ``core/service_link.py``. Once listening it prints exactly one machine-parseable line to
stdout and flushes::

    SERVICE_READY port=<PORT> token=<TOKEN>

``--fake`` uses FakeBrain/FakeTTS (no model or TTS calls) for offline checks.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
from collections import OrderedDict, deque
import argparse
from collections.abc import AsyncIterator, Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
import hmac
import json
import os
import re
import secrets
import sqlite3
import sys
import time
import traceback
from typing import Any, Protocol
import uuid

from pathlib import Path

from aiohttp import WSMsgType, web

from core.backups import REPO_ROOT, backup_dir, backup_due, last_backup, log_backup, missing_in, run_backup
from core.config import AppConfig
from core.emoji import strip_emoji
from core.features._registry import (
    FeatureContext, Handler, close_features, feature_routes, load_features, tick_features,
)
from core.history import (
    DEFAULT_TITLE,
    ROLEPLAY_MODE,
    ROLEPLAY_TITLE_MAX_CHARS,
    SCENARIO_MAX_CHARS,
    SCENARIO_PREVIEW_CHARS,
    ChatHistory,
    has_auto_title,
    is_chat_id,
    one_line,
)
from core.process_control import stop_on_ctrl_break
from core.quota import daily_limit, model_now, models, remaining
from core.telemetry import DailyUsage

VERSION = "0.1.0"  # as in pyproject.toml
HOST = "127.0.0.1"
LOOPBACK_HOSTS = ("127.0.0.1", "localhost")
MAX_REPLIES = 64
MAX_IMAGE_BYTES = 6 * 1024 * 1024
MAX_BODY_BYTES = 16 * 1024 * 1024  # of a POST: a document for /doc add
MAX_WAITING_CHATS = 5  # messages that wait while another one is answered; more get ``busy``
MAX_WAITING_PIECES = 15  # the same for one that will share a turn with the last of them, so that nobody waits longer for it
TURN_TIMEOUT_S = 120.0  # everybody waits for a turn, so one that hangs must end. The slowest good answer so far took 52 s
SEND_TIMEOUT_S = 5.0  # a client that takes nothing for this long is dropped
STOP_TURN_S = 5.0  # what a turn that changed something gets to finish when the service stops. The launcher kills after 10 s
STOP_REQUESTS_S = 1.5  # what an HTTP request gets then, such as /diary/today; aiohttp waits twice that long
KEEP_ANSWERS_S = 600.0  # how long a reply waits for the bot that asked for it
MAX_ANSWERS = 20  # that are remembered for that
TYPED_SOURCES = ("terminal", "discord")  # a turn of these starts over with what is typed next
MERGED_SOURCES = ("terminal", "discord", "discord-voice")  # what a person says in pieces
MAX_RESTARTS = 3  # of one turn, for messages that come while the model thinks; each costs a request. More wait
ALLOWED_IMAGE_MIME = {"image/png", "image/jpeg", "image/webp"}
DISCONNECT_POLL_S = 0.05
DEFAULT_PROACTIVE_SEED = "Say hi and check in briefly."
READY_PREFIX = "SERVICE_READY"
WATCHDOG_POLL_S = 1.0
BACKUP_RETRY_S = 3600.0  # after a failed backup; retrying on every tick would flood the log
DISCORD_SOURCES = ("discord", "discord-reaction", "discord-voice")  # typed, an emoji, said in a call
BOT_SOURCES = (*DISCORD_SOURCES, "watch")  # what the bot may send; "watch" is its periodic capture of the owner's screen
INPUT_SOURCES = ("terminal", "screenshot", "proactive", "brief", *BOT_SOURCES)
UNSPOKEN_SOURCES = ("terminal", "discord-reaction", "brief")  # text only, also during a call
CLIENT_KINDS = ("terminal", "discord", "other")
SELF_DECLARED_SOURCES = ("terminal", "screenshot", *BOT_SOURCES)
MAX_SPEAKER_NAME_CHARS = 64
TITLE_TIMEOUT_S = 20.0  # /rp/start then falls back to the start of the scenario
FALLBACK_TITLE_CHARS = 40
LATE_NOTE = re.compile(r"\[written \d+ (?:minutes|hours) ago, while you were offline\]")  # by ``Bridge.on_missed``

Entry = tuple[web.WebSocketResponse, dict[str, Any]]  # a chat message and the client that sent it


def ready_line(port: int, token: str) -> str:
    """The one stdout line that says where the service listens."""
    return f"{READY_PREFIX} port={port} token={token}"


class Brain(Protocol):
    async def companion_turn(
        self,
        user_text: str,
        chat_id: str | None = None,
        image: Any = None,
        input_source: str = "terminal",
        reply_to: dict[str, Any] | None = None,
        speaker: dict[str, Any] | None = None,
        channel_id: int | None = None,
        *,
        typed: str | None = None,  # only passed if it differs from ``user_text``
    ) -> Any: ...
    async def note_reaction(self, text: str, chat_id: str | None = None, speaker: dict[str, Any] | None = None) -> None: ...
    async def proactive_turn(self, seed_text: str, chat_id: str | None = None, image: Any = None) -> Any: ...
    async def roleplay_title(self, scenario: str) -> str: ...
    async def record_turns(self, chat: str, turns: Any, speaker: dict[str, Any]) -> int | None: ...
    def forget_chat(self, chat_id: str) -> None: ...


class TTS(Protocol):
    async def synthesize(self, text: str, voice_id: str | None = None) -> bytes: ...
    def stream(self, text: str, voice_id: str | None = None) -> AsyncIterator[bytes]: ...


class Workers(ThreadPoolExecutor):
    """The threads of ``asyncio.to_thread``. ``asyncio.run`` does not wait for them when the service ends: see ``main``."""

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        super().shutdown(wait=False, cancel_futures=True)


class Speech:
    """The audio of one reply: made once, in its own task, and read by any number of requests while it is made."""

    def __init__(self, chunks: AsyncIterator[bytes]) -> None:
        self.audio = bytearray()
        self.error: Exception | None = None
        self.listeners = 0
        self._more = asyncio.Event()  # replaced each time it is set
        self.task = asyncio.create_task(self._run(chunks))
        self.task.add_done_callback(lambda _task: self._more.set())

    async def _run(self, chunks: AsyncIterator[bytes]) -> None:
        try:
            async for chunk in chunks:
                self.audio += chunk
                self._more.set()
                self._more = asyncio.Event()
            if not self.audio:
                raise RuntimeError("no_audio")
        except Exception as exc:  # noqa: BLE001 - whoever asks for the audio is told
            self.error = exc

    @property
    def complete(self) -> bool:
        return self.task.done() and not self.task.cancelled() and self.error is None

    async def wait(self, have: int, timeout: float) -> bool:
        """Wait up to ``timeout`` for more than ``have`` bytes, or the end. False if there is neither."""
        if len(self.audio) <= have and not self.task.done():
            try:
                await asyncio.wait_for(self._more.wait(), timeout)
            except asyncio.TimeoutError:
                return False
        return True


@dataclass(slots=True)
class Answer:
    """The reply to a Discord message, for a bot that was not there to get it, or that asks again."""

    entry: Entry  # without its picture
    event: dict[str, Any]
    at: float
    got_by: set[web.WebSocketResponse]


class Quota(Protocol):
    def can_proactive(self, now: Any = None) -> bool: ...


def routing(input_source: str) -> dict[str, Any]:
    """Where a reply is shown: terminal-typed turns in the terminal, everything else everywhere."""
    source = input_source if input_source in INPUT_SOURCES else "terminal"
    return {"input_source": source, "display": "terminal" if source == "terminal" else "all"}


def client_kind(tag: str | None) -> str:
    """``?client=`` -> a client kind; no tag or an unknown one is ``other``."""
    return tag if tag in CLIENT_KINDS else "other"


def _short_error(exc: BaseException) -> str:
    return type(exc).__name__


def _place(exc: BaseException) -> str:
    """Where it was raised, for the log. The text of an exception can hold what the user said."""
    frames = traceback.extract_tb(exc.__traceback__)
    return f"{Path(frames[-1].filename).name}:{frames[-1].lineno}" if frames else "?"


def _error_detail(exc: BaseException) -> str | None:
    """Our own Gemini error messages (e.g. the invalid-JSON snippet) are safe to show; nothing else."""
    if type(exc).__name__.startswith("Gemini") and str(exc):
        return str(exc)[:200]
    return None


def _error_event(code: str, data: dict[str, Any], exc: BaseException | None = None) -> dict[str, Any]:
    event: dict[str, Any] = {"type": "error", "error": code}
    detail = _error_detail(exc) if exc is not None else None
    if detail:
        event["detail"] = detail
    request_id = data.get("request_id")
    if request_id:
        event["request_id"] = str(request_id)
    if data.get("merged"):
        event["merged"] = data["merged"]
    return event


async def _json_body(request: web.Request) -> dict[str, Any]:
    """The request's JSON object; ``{}`` if it is not one."""
    try:
        data = await request.json()
    except (ValueError, LookupError, RecursionError):  # LookupError: an unknown charset
        return {}
    return data if isinstance(data, dict) else {}


def _if_readable(read: Callable[[], Any], otherwise: Any = None) -> Any:
    """What ``read`` returns, or ``otherwise`` if what it reads is missing, locked or damaged, or a package is not installed."""
    try:
        return read()
    except (ImportError, OSError, ValueError, LookupError, TypeError, sqlite3.Error):
        return otherwise


def _reply_to(data: dict[str, Any]) -> dict[str, Any] | None:
    """The chat payload's ``reply_to`` with every field present and typed, or None."""
    raw = data.get("reply_to")
    if not isinstance(raw, dict):
        return None
    return {
        "message_id": str(raw.get("message_id") or ""),
        "author_name": str(raw.get("author_name") or "unknown"),
        "is_from_bot": raw.get("is_from_bot") is True,
        "content": str(raw.get("content") or ""),
    }


def _discord_speaker(data: dict[str, Any]) -> dict[str, Any] | None:
    """The chat payload's ``speaker`` with every field present and typed, or None.

    The name is chosen by whoever is on Discord and ends up in the system instruction: one short line.
    """
    raw = data.get("speaker")
    if not isinstance(raw, dict):
        return None
    return {
        "id": str(raw.get("id") or ""),
        "name": " ".join(str(raw.get("name") or "").split())[:MAX_SPEAKER_NAME_CHARS] or "someone",
        "is_owner": raw.get("is_owner") is True,
    }


def _channel_id(data: dict[str, Any]) -> int | None:
    raw = data.get("channel_id")
    return raw if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0 else None


def _typed(data: dict[str, Any]) -> str | None:
    """The chat payload's ``typed``, or None: then all of its text was typed."""
    raw = data.get("typed")
    return raw if isinstance(raw, str) else None


def _lines(*texts: str) -> str:
    return "\n".join(text for text in texts if text)


def _request_ids(data: dict[str, Any]) -> list[str]:
    """Of the message, and of those that became one turn with it. The newest is last."""
    return [*data.get("merged", ()), *([str(data["request_id"])] if data.get("request_id") else ())]


def _same_request(asked: dict[str, Any], data: dict[str, Any]) -> bool:
    return bool(data.get("request_id")) and str(data["request_id"]) in _request_ids(asked)


def _asked_as(data: dict[str, Any], asked: dict[str, Any]) -> dict[str, Any]:
    """The ids for the answer to ``asked`` if it goes to ``data``: that one, and all the others, which it answers too."""
    ids = dict.fromkeys([*_request_ids(asked), *_request_ids(data)])
    return {"request_id": data.get("request_id"), "merged": [one for one in ids if one != str(data.get("request_id"))]}


def _question(data: dict[str, Any]) -> tuple[Any, ...]:
    """What stays the same if the bot is started anew and asks once more: its request ids do not."""
    text = "\n".join(line.strip() for line in str(data.get("text") or "").splitlines() if not LATE_NOTE.fullmatch(line.strip()))
    return data.get("source") or "discord", data.get("chat_id"), (_discord_speaker(data) or {}).get("id"), text.strip()


def warm_up(*loads: Callable[[], Any]) -> None:
    """Load what the first message would wait for: over a second of imports, and the embedding model. For a thread.

    A failure is no matter here: whoever needs it meets it again, and tells the user.
    """
    for load in loads:
        try:
            load()
        except Exception as exc:  # noqa: BLE001
            print(f"companion service: something is not loaded yet ({_short_error(exc)})", file=sys.stderr)


def ignore_lost_connections(loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
    """On Windows asyncio logs a traceback if a client was gone before its connection was closed here. That is nothing."""
    gone = isinstance(context.get("exception"), (ConnectionResetError, ConnectionAbortedError))
    if not (gone and "_call_connection_lost" in str(context.get("message"))):
        loop.default_exception_handler(context)


class CompanionService:
    def __init__(
        self,
        config: AppConfig,
        brain: Brain,
        tts: TTS,
        *,
        token: str | None = None,
        seed_source: Any | None = None,
        status_source: Callable[[], dict[str, Any]] | None = None,
        idle: Any | None = None,
        quota: Quota | None = None,
        clock: Callable[[], float] = time.time,
        history: ChatHistory | None = None,
        shutdown_on_last_client: bool = False,
        backup_root: Path | None = None,
        features: Sequence[Any] = (),
    ) -> None:
        self.config = config
        self.brain = brain
        self.tts = tts
        self.token = token or secrets.token_urlsafe(32)
        self.seed_source = seed_source  # callable () -> str, e.g. idle seed picker
        self.status_source = status_source or self._default_status
        self.idle = idle  # core.idle.IdleController; None disables the proactive scheduler
        self.quota = quota  # core.quota.QuotaGuard
        self._usage = DailyUsage(config.paths.requests_log)
        self.clock = clock
        self._busy = asyncio.Lock()  # one turn at a time; it lets those who wait in one after the other
        self._waiting: list[Entry] = []  # chat messages without a turn yet
        self._thinking: tuple[Entry, asyncio.Task[Any]] | None = None  # the turn that the model thinks about
        self._may_restart = False  # whether that turn may start over with what else its writer says
        self._broken_off = False  # whether we cancelled it ourselves
        self._answers: deque[Answer] = deque(maxlen=MAX_ANSWERS)
        self._turns: set[asyncio.Task[None]] = set()  # every chat message that is not finished, also those that wait
        self._stopping = False
        self._replies: OrderedDict[str, str] = OrderedDict()
        self._voices: dict[str, str] = {}  # reply id -> the voice of a roleplay character, if one says it
        self._speeches: dict[str, Speech] = {}  # reply id -> its audio, finished or being made
        self._sockets: set[web.WebSocketResponse] = set()
        self._transports: dict[web.WebSocketResponse, asyncio.Transport | None] = {}
        self._kinds: dict[web.WebSocketResponse, str] = {}  # socket -> CLIENT_KINDS entry
        # Discord voice, as reported by the bot; belongs to the socket that reported it
        self.bot_in_voice = False
        self.bot_voice_muted = False
        self.bot_voice_channel_id: int | None = None
        self._voice_ws: web.WebSocketResponse | None = None
        self.history = history if history is not None else ChatHistory()  # only /rp/*, /history/new and /history/delete write here
        self._titles: dict[str, tuple[tuple[int, int], str | None]] = {}  # see _chat_titles
        self._runner: web.AppRunner | None = None
        self._tasks: list[asyncio.Task[Any]] = []
        self.port: int | None = None
        # proactive scheduler: chat is the only sign that the user is there
        self._started_at = clock()
        self._last_user_message_at = self._started_at  # any client's message, but not the /watch timer's
        self._last_chat_at: float | None = None  # start or end of the last turn, whoever caused it
        self.backup_root = backup_root  # folder holding memory/ and history/; None (tests, --fake) = no backups
        self._backup_retry_at = 0.0
        self._backup_error: str | None = None  # why the last try failed
        self.features = features  # from load_features(); none in tests and with --fake
        self.warming: asyncio.Future[Any] | None = None  # ``warm_up`` at work; a turn waits for it, the event loop does not
        # last-client watchdog
        self.shutdown_on_last_client = shutdown_on_last_client
        self.orphaned = asyncio.Event()
        self._ever_connected = False
        self._empty_since: float | None = None

    # ---------------------------------------------------------------- app

    def make_app(self) -> web.Application:
        app = web.Application(client_max_size=MAX_BODY_BYTES)
        app.router.add_get("/health", self.health)
        app.router.add_get("/status", self.status)
        app.router.add_get("/history/list", self.history_list)
        app.router.add_get("/history/{chat_id}/messages", self.history_messages)
        app.router.add_post("/history/append", self.history_append)
        app.router.add_post("/history/new", self.history_new)
        app.router.add_post("/history/delete", self.history_delete)
        app.router.add_post("/rp/start", self.rp_start)
        app.router.add_post("/rp/rename", self.rp_rename)
        app.router.add_get("/rp/meta/{chat_id}", self.rp_meta)
        app.router.add_get("/ws", self.ws)
        app.router.add_get("/tts/{id}", self.tts_audio)
        app.router.add_post("/proactive/test", self.proactive_test)
        for route in feature_routes(self.features):
            app.router.add_route(route.method, route.path, route.handler if route.public else self._guarded(route.handler))
        return app

    def _guarded(self, handler: Handler) -> Handler:
        async def guarded(request: web.Request) -> web.StreamResponse:
            if not self._authorized(request):
                return web.json_response({"error": "unauthorized"}, status=401)
            return await handler(request)

        return guarded

    async def start(self, port: int | None = None, *, background: bool = True) -> int:
        """Bind to ``[service] host`` (port 0 = ephemeral) and return the bound port.

        ``background`` starts the scheduler loop (proactive turns when ``idle`` is set, backups) and, with
        ``shutdown_on_last_client``, the last-client watchdog; tests drive ``scheduler_tick`` / ``watchdog_check`` directly instead.
        """
        host = self.config.service.host
        if host not in LOOPBACK_HOSTS:
            raise ValueError(f"[service] host must be one of {', '.join(LOOPBACK_HOSTS)}, not {host!r}")
        self._runner = web.AppRunner(self.make_app(), shutdown_timeout=STOP_REQUESTS_S)
        await self._runner.setup()
        site = web.TCPSite(self._runner, host, self.config.service.port if port is None else port)
        await site.start()
        server = site._server  # noqa: SLF001
        self.port = server.sockets[0].getsockname()[1] if server and server.sockets else port
        if background:
            if (self.idle is not None and self.quota is not None) or self.backup_root is not None or self.features:
                self._tasks.append(asyncio.create_task(self._scheduler_loop()))
            if self.shutdown_on_last_client and self.config.companion.orphan_timeout_s > 0:
                self._tasks.append(asyncio.create_task(self._watchdog_loop()))
        return int(self.port or 0)

    async def stop(self) -> None:
        self._stopping = True
        tasks, self._tasks = self._tasks, []
        await self._cancel(tasks)
        await self._end_turns()
        await self._cancel([speech.task for speech in self._speeches.values()])  # last: a turn may have begun one
        close_features(self.features)  # before the cleanup, which waits for running requests such as /doc/add
        for ws in list(self._sockets):
            await ws.close()
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None

    @staticmethod
    async def _cancel(tasks: Sequence[asyncio.Task[Any]]) -> None:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _end_turns(self) -> None:
        """A turn that changed something already, or is being sent, may finish: else its tool ran, but nobody knows of it."""
        self._waiting.clear()
        turns = list(self._turns)
        droppable = self._thinking is not None and getattr(self.brain, "can_start_over", True)
        if turns and not droppable:
            await asyncio.wait(turns, timeout=STOP_TURN_S)
        await self._cancel(turns)

    # ---------------------------------------------------------------- auth

    def _authorized(self, request: web.Request) -> bool:
        supplied = request.query.get("token", "")
        auth = request.headers.get("Authorization", "")
        if not supplied and auth.startswith("Bearer "):
            supplied = auth[len("Bearer ") :]
        return bool(supplied) and hmac.compare_digest(supplied.encode(), self.token.encode())

    # ------------------------------------------------------------- replies

    def _remember(self, text: str, voice_id: str | None = None) -> str:
        reply_id = uuid.uuid4().hex
        self._replies[reply_id] = text
        if voice_id:
            self._voices[reply_id] = voice_id
        while len(self._replies) > MAX_REPLIES:
            old, _ = self._replies.popitem(last=False)
            self._speeches.pop(old, None)
            self._voices.pop(old, None)
        return reply_id

    def _event(self, result: Any, event_type: str = "reply", input_source: str = "terminal") -> dict[str, Any]:
        reply_id = self._remember(result.reply, result.voice_id)
        event = {
            "type": event_type,
            "id": reply_id,
            "reply": result.reply,
            "mood": result.mood,
            "source": result.source,
        }
        event.update(routing(input_source))
        event["speak"] = self._speak(event["input_source"], result.reply)
        if result.react is not None:
            event["react"] = result.react
        if result.memories:
            event["memories"] = result.memories
        return event

    def _speak(self, input_source: str, reply: str) -> bool:
        """Whether the Discord bot says this reply in its voice call."""
        if not self.bot_in_voice or self.bot_voice_muted or input_source in UNSPOKEN_SOURCES:
            return False
        return bool(strip_emoji(reply))  # an emoji-only reply has nothing to say aloud

    def _set_voice_state(self, ws: web.WebSocketResponse | None, data: dict[str, Any]) -> None:
        self._voice_ws = ws
        self.bot_in_voice = data.get("in_voice") is True
        self.bot_voice_muted = data.get("muted") is True
        channel_id = data.get("channel_id")
        self.bot_voice_channel_id = channel_id if self.bot_in_voice and isinstance(channel_id, int) else None

    async def _broadcast(self, event: dict[str, Any], *, only: str | None = None) -> set[web.WebSocketResponse]:
        """Send to every client, or just to clients of kind ``only``. Returns those that it was sent to."""
        if event.get("speak"):
            self._speech(event["id"])  # start now: the bot asks for it in a moment
        got = set()
        for ws in list(self._sockets):
            if (only is None or self._kinds.get(ws) == only) and await self._send(ws, event):
                got.add(ws)
        return got

    async def _send(self, ws: web.WebSocketResponse, event: dict[str, Any]) -> bool:
        """Whether it was sent. Never raises, and never waits for long: a client that is closing, or takes nothing any more,
        must not stop a turn."""
        if ws.closed:
            return False
        try:
            async with asyncio.timeout(SEND_TIMEOUT_S):
                await ws.send_json(event)
            return True
        except TimeoutError:
            print(f"companion service: dropped a client that does not read ({self._kinds.get(ws)})", file=sys.stderr)
            self._sockets.discard(ws)
            transport = self._transports.get(ws)
            if transport is not None:
                transport.abort()  # ends its handler, which does the rest
        except (ConnectionError, RuntimeError):
            pass
        return False

    def discord_connected(self) -> bool:
        return "discord" in self._kinds.values()

    async def announce(self, text: str, input_source: str, chat_id: str) -> bool:
        """Post a message that no turn made, such as the daily brief, and add it to its chat's history.

        ``chat_id`` may be a title; the bot posts it in the channel of that chat, else in the main one. No chat is
        created for it, and a roleplay does not get it in its history. False (nothing sent) without the bot.
        """
        if not self.discord_connected():
            return False
        known = self.history.find_chat(chat_id)
        if known is not None and self.history.roleplay_scenario(known) is None:
            self.history.append(known, "assistant", text)
        await self._broadcast({
            "type": "reply",
            "id": self._remember(text),
            "reply": text,
            "mood": {},
            "source": input_source,
            **routing(input_source),
            "speak": False,
            "request_id": None,
            "chat_id": chat_id or None,
            "user_text": "",
            "has_image": False,
        })
        return True

    # ------------------------------------------------------------ handlers

    def _default_status(self) -> dict[str, Any]:
        from core.mood import MoodState

        config, used = self.config, self._usage.today()
        titles = _if_readable(self._chat_titles, {})
        active = config.discord.active_chat_id
        status = {
            "service_up": True,
            "service_started_at": datetime.fromtimestamp(self._started_at, timezone.utc).isoformat(),
            "version": VERSION,
            "ok_count": used.total(),
            "daily_limit": daily_limit(config),
            "remaining": remaining(config, used),
            "requests": {model: used[model] for model in models(config)},
            "model_limit": config.quota.daily_limit,
            "mood": MoodState.load(Path(self.config.paths.memory_dir) / "mood.json").to_dict(),
            "model": model_now(config, used),
            "thinking_level": config.model.thinking_level,
            "requests_today": used.total(),
            "requests_limit": daily_limit(config),
            "memory": _if_readable(self._fact_counts),
            "consolidation_last": _if_readable(self._last_consolidation),
            "bot_connected": self.discord_connected(),
            "bot_in_voice": self.bot_in_voice,
            "voice_muted": self.bot_voice_muted,
            "active_chat": _if_readable(lambda: self._active_chat(titles), {"chat_id": None, "title": active}),
            "chats_count": len(titles),
        }
        if self.backup_root is not None and config.backup.enabled:
            status["backup"] = _if_readable(self._backup_status, {"last_at": None, "error": self._backup_error})
        return status

    def _backup_status(self) -> dict[str, str | None]:
        """When the last backup was made, and what is wrong: with the last try, or with that backup."""
        assert self.backup_root is not None
        last = last_backup(backup_dir(self.config, self.backup_root), datetime.fromtimestamp(self.clock(), timezone.utc))
        error = self._backup_error
        if error is None and last is not None and (missing := missing_in(last[0])):
            error = f"{' and '.join(missing)} could not be read, so the last backup is without it"
        return {"last_at": last[1].isoformat() if last is not None else None, "error": error}

    def _fact_counts(self) -> dict[str, int] | None:
        """How many facts there are. None if the memory is off; an error if ``vectors.db`` is missing, locked or damaged."""
        from core.features.memory_list import count_facts

        return count_facts(Path(self.config.paths.memory_dir) / "vectors.db") if self.config.memory.enabled else None

    def _last_consolidation(self) -> str | None:
        state = json.loads((Path(self.config.paths.memory_dir) / "consolidation.json").read_text(encoding="utf-8"))
        return state["last_run"] if isinstance(state["last_run"], str) else None

    def _chat_titles(self) -> dict[str, str | None]:
        """The id of every chat -> the title that it is found by: None for a roleplay, and for a chat that took its
        title from its first message (``ChatHistory.find_titled``).

        ``list_chats`` reads every message of every chat, which is too much for a status. This lists the folder, and reads
        the first line of what has changed since the last time.
        """
        seen: dict[str, tuple[tuple[int, int], str | None]] = {}
        for file in list(os.scandir(self.history.base_dir)):
            chat_id, suffix = os.path.splitext(file.name)
            known = self._titles.get(chat_id)
            if suffix != ".jsonl" or (known is None and not self.history.exists(chat_id)):  # not the name of a chat
                continue
            info = file.stat()
            stamp = (info.st_mtime_ns, info.st_size)
            if known is None or known[0] != stamp:
                try:
                    meta = self.history.get_meta(chat_id)
                except OSError:  # in use: what is known of it, with its old stamp, so that it is read again the next time
                    seen[chat_id] = known or ((0, 0), None)
                    continue
                by_id_only = meta.get("mode") == ROLEPLAY_MODE or has_auto_title(meta)
                known = (stamp, None if by_id_only else str(meta.get("title") or DEFAULT_TITLE))
            seen[chat_id] = known
        self._titles = seen
        return {chat_id: title for chat_id, (_stamp, title) in seen.items()}

    def _active_chat(self, titles: dict[str, str | None]) -> dict[str, str | None]:
        """The chat that ``CompanionBrain.companion_chat_id`` would choose now, but it is never created here."""
        wanted = self.config.discord.active_chat_id
        if self.history.exists(wanted):
            meta = _if_readable(lambda: self.history.get_meta(wanted), {})
            return {"chat_id": wanted, "title": str(meta.get("title") or DEFAULT_TITLE)}
        found = [chat_id for chat_id, title in titles.items() if title == wanted]
        if len(found) > 1:  # rare, so only then whole chats are read: the most recent one, as in ``ChatHistory.find_titled``
            found = [max(found, key=lambda chat_id: (self.history.get_chat(chat_id).updated_at, chat_id))]
        return {"chat_id": found[0] if found else None, "title": wanted}

    async def status(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        try:
            return web.json_response(self.status_source())
        except Exception as exc:  # noqa: BLE001
            return web.json_response({"error": _short_error(exc)}, status=500)

    # ``history`` files are read inline, not in a thread: on Windows an open reader would make a
    # concurrent rename of the same file (ChatHistory.set_title) fail and lose the brain's write.
    async def history_list(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        return web.json_response(
            [
                {
                    "chat_id": chat.id,
                    "title": chat.title,
                    "auto_title": chat.auto_title,
                    "updated_at": chat.updated_at.isoformat(),
                    "message_count": chat.message_count,
                }
                for chat in self.history.list_chats()
            ]
        )

    async def history_messages(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        chat_id = request.match_info["chat_id"]
        if not self.history.exists(chat_id):  # also rejects ids that are not chat ids
            return web.json_response({"error": "not_found"}, status=404)
        return web.json_response(self.history.load_entries(chat_id))

    async def history_append(self, request: web.Request) -> web.Response:
        """Append turns as they are: no model call, no mood, no facts, and nothing is broadcast."""
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        data = await _json_body(request)
        turns, speaker = data.get("turns"), _discord_speaker(data)
        usable = isinstance(turns, list) and turns and all(
            isinstance(turn, dict) and turn.get("role") in ("user", "assistant") and isinstance(turn.get("content"), str)
            for turn in turns
        )
        # A guest without an id would be taken for the owner.
        if not usable or speaker is None or not (speaker["is_owner"] or speaker["id"]):
            return web.json_response({"error": "invalid_turns"}, status=400)
        try:
            appended = await self.brain.record_turns(str(data.get("chat_id") or ""), turns, speaker)
        except Exception as exc:  # noqa: BLE001
            return web.json_response({"error": _short_error(exc)}, status=500)
        if appended is None:
            return web.json_response({"error": "unknown_chat"}, status=400)
        return web.json_response({"ok": True, "appended": appended})

    async def history_new(self, request: web.Request) -> web.Response:
        """Create an empty chat, for a client that is not at the terminal.

        ``last.json`` stays as it is: it names the chat that is open in the terminal, the one that ``recent.jsonl`` belongs to.
        """
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        # No title from the client: a Discord channel finds its chat by the title, and would take the new one.
        return web.json_response({"ok": True, "chat_id": self.history.create_chat(), "title": DEFAULT_TITLE})

    async def history_delete(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        chat_id = str((await _json_body(request)).get("chat_id") or "")
        if not self.history.exists(chat_id):  # by id only: a title can belong to more than one chat
            return web.json_response({"error": "not_found"}, status=404)
        if self._busy.locked():  # the answer would be lost, and what waits would go to the active chat
            return web.json_response(
                {"error": "busy", "message": "Neuro is answering a message. Try again in a moment."}, status=409)
        try:
            self.history.delete_chat(chat_id)
        except OSError as exc:  # on Windows also while another program has the file open
            print(f"companion service: could not delete a chat ({type(exc).__name__})", file=sys.stderr)
            return web.json_response(
                {"error": "not_deleted", "message": "The chat's file could not be deleted. Try again in a moment."}, status=500)
        self.brain.forget_chat(chat_id)
        return web.json_response({"ok": True})

    async def rp_start(self, request: web.Request) -> web.Response:
        """Create a roleplay chat. Nothing is said in it yet."""
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        data = await _json_body(request)
        scenario = str(data.get("scenario") or "").strip()
        if not scenario or len(scenario) > SCENARIO_MAX_CHARS:
            return web.json_response({"error": "invalid_scenario"}, status=400)
        title = one_line(str(data.get("title") or ""), ROLEPLAY_TITLE_MAX_CHARS) or await self._title_for(scenario)
        chat_id = self.history.create_roleplay_chat(title, scenario)
        return web.json_response({"ok": True, "chat_id": chat_id, "title": title, "scenario": scenario})

    async def _title_for(self, scenario: str) -> str:
        try:
            title = await asyncio.wait_for(self.brain.roleplay_title(scenario), TITLE_TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001 - a title is not worth failing for
            print(f"companion service: no title for a roleplay ({_short_error(exc)})", file=sys.stderr)
            title = ""
        return one_line(title, ROLEPLAY_TITLE_MAX_CHARS) or one_line(scenario, FALLBACK_TITLE_CHARS)

    async def rp_rename(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        data = await _json_body(request)
        chat_id = str(data.get("chat_id") or "")
        title = one_line(str(data.get("new_title") or ""), ROLEPLAY_TITLE_MAX_CHARS)
        if not self.history.exists(chat_id):
            return web.json_response({"error": "not_found"}, status=404)
        if not title:
            return web.json_response({"error": "invalid_title"}, status=400)
        self.history.update_title(chat_id, title)
        return web.json_response({"ok": True})

    async def rp_meta(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        chat_id = request.match_info["chat_id"]
        if not self.history.exists(chat_id):
            return web.json_response({"error": "not_found"}, status=404)
        meta = self.history.get_meta(chat_id)
        return web.json_response(
            {
                "mode": meta.get("mode"),
                "scenario_preview": one_line(str(meta.get("scenario") or ""), SCENARIO_PREVIEW_CHARS),
                "title": meta.get("title"),
            }
        )

    async def health(self, request: web.Request) -> web.Response:
        return web.json_response({"ok": True})

    async def ws(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        ws = web.WebSocketResponse(max_msg_size=MAX_IMAGE_BYTES * 2)
        await ws.prepare(request)
        self._sockets.add(ws)
        self._transports[ws] = request.transport
        self._kinds[ws] = kind_tag = client_kind(request.query.get("client"))
        self._ever_connected = True
        self._empty_since = None
        try:
            if kind_tag == "discord":
                await self._hand_over(ws)
            async for msg in ws:
                if msg.type != WSMsgType.TEXT or self._stopping:
                    continue
                try:
                    data = json.loads(msg.data)
                except ValueError:
                    await self._send(ws, {"type": "error", "error": "invalid_json"})
                    continue
                kind = data.get("type") if isinstance(data, dict) else None
                if kind == "voice_state":
                    if kind_tag == "discord":
                        self._set_voice_state(ws, data)
                    continue
                if kind != "chat":
                    await self._send(ws, {"type": "error", "error": "unknown_type"})
                    continue
                data["bot"] = request.query.get("bot")
                data["client"] = kind_tag  # it may be gone when its message has its turn
                source = self._input_source(kind_tag, data)
                is_watch, is_reaction = source == "watch", source == "discord-reaction"
                if kind_tag == "discord" and not (is_watch or is_reaction) and await self._asked_before((ws, data)):
                    continue
                if self._busy.locked() and not is_reaction and (is_watch or self._full((ws, data))):
                    await self._send(ws, _error_event("busy", data))
                    continue
                now = self.clock()
                self._last_chat_at = now
                if not is_watch:  # a timer, not a sign that the user is there
                    self._last_user_message_at = now
                # A reaction needs no model, so it takes no place in the queue, where it would stand between two messages.
                task = asyncio.create_task(self._note_reaction((ws, data)) if is_reaction else self._handle_chat((ws, data)))
                self._turns.add(task)
                task.add_done_callback(self._turns.discard)
                await asyncio.sleep(0)  # let the task take the lock before the next message
        finally:
            self._sockets.discard(ws)
            self._kinds.pop(ws, None)
            self._transports.pop(ws, None)
            if kind_tag == "discord":  # it asks again when it is back: an answer now would be lost, or be one of two
                self._waiting = [entry for entry in self._waiting if entry[0] is not ws]
                if self._thinking is not None and self._thinking[0][0] is ws:
                    self._break_off()
            if ws is self._voice_ws:
                self._set_voice_state(None, {})
            if not self._sockets:
                self._empty_since = self.clock()
        return ws

    async def _hand_over(self, ws: web.WebSocketResponse) -> None:
        """Give a bot that has just connected the replies that no bot was there for."""
        now = self.clock()
        for answer in list(self._answers):
            if not answer.got_by and now - answer.at <= KEEP_ANSWERS_S:
                answer.got_by.add(ws)
                answer.at = now
                if not await self._send(ws, answer.event):
                    answer.got_by.discard(ws)

    async def _asked_before(self, entry: Entry) -> bool:
        """Whether the bot, after a lost connection, asks what is being answered or just was: it gets that one answer."""
        ws, data = entry
        if self._thinking is not None and self._is_repeated(self._thinking[0], data):
            (_, asked), task = self._thinking
            # The answer goes by the id that the bot knows now, so it finds the channel and the message.
            self._thinking = (ws, {**asked, **_asked_as(data, asked)}), task
            return True
        now = self.clock()
        for answer in self._answers:
            # Only by the id: once a bot has the reply, the same words are a new message.
            if now - answer.at > KEEP_ANSWERS_S or not _same_request(answer.entry[1], data):
                continue
            if ws not in answer.got_by:
                answer.got_by.add(ws)
                await self._send(ws, {**answer.event, **_asked_as(data, answer.entry[1])})
            return True
        return False

    def _is_repeated(self, entry: Entry, data: dict[str, Any]) -> bool:
        """Whether ``data`` asks the same as ``entry``. By its text only if another bot process asked
        that, and is gone: people do say things twice."""
        asker, asked = entry
        if asked.get("client") != "discord":
            return False
        if _same_request(asked, data):
            return True
        if data.get("bot") and data["bot"] == asked.get("bot"):
            return False  # that bot still knows its ids, so this is a new message
        # A picture without a word looks like any other.
        return asker not in self._sockets and _question(asked) == _question(data) and bool(_question(data)[-1])

    async def _note_reaction(self, entry: Entry) -> None:
        await self._run_chat(entry)

    async def _handle_chat(self, entry: Entry) -> None:
        self._waiting.append(entry)
        if self._may_restart and self._thinking is not None and self._belong_together(self._thinking[0], self._waiting[0]):
            self._break_off()
        try:
            await self._busy.acquire()
        except BaseException:
            self._waiting = [other for other in self._waiting if other is not entry]
            raise
        try:
            if any(other is entry for other in self._waiting):  # else it went along with an earlier one, or its bot has gone
                turn: Entry | None = (entry[0], self._take(entry))
                restarts = 0
                while turn is not None:
                    turn = await self._run_chat(turn, may_restart=restarts < MAX_RESTARTS)
                    if turn is not None:
                        ws, data = turn
                        # Only the bot asks again. What was sent from the PC is answered, whether or not its window is still open.
                        turn = (ws, self._with_more(turn)) if ws in self._sockets or data.get("client") != "discord" else None
                        restarts += 1
        finally:
            self._busy.release()

    def _break_off(self) -> None:
        """Stop the turn that the model thinks about, unless something has come of it already."""
        if self._thinking is not None and getattr(self.brain, "can_start_over", True):
            self._broken_off = True
            self._thinking[1].cancel()

    def _full(self, entry: Entry) -> bool:
        shares = bool(self._waiting) and self._belong_together(self._waiting[-1], entry)
        return len(self._waiting) >= (MAX_WAITING_PIECES if shares else MAX_WAITING_CHATS)

    def _take(self, entry: Entry) -> dict[str, Any]:
        """The message whose turn it is, together with those right behind it that belong to the same thought."""
        start = next(i for i, other in enumerate(self._waiting) if other is entry)
        del self._waiting[start]
        return self._with_more(entry, start)

    def _with_more(self, entry: Entry, start: int = 0) -> dict[str, Any]:
        """The message of ``entry``, and those from ``start`` in the queue that belong to it."""
        ws, data = entry
        while start < len(self._waiting) and self._belong_together((ws, data), self._waiting[start]):
            _, more = self._waiting.pop(start)
            texts = [str(one.get("text") or "") for one in (data, more)]
            typed = [_typed(one) for one in (data, more)]
            data = {
                **data, **more,  # the picture of whichever has one
                "text": _lines(*texts),
                "typed": None if typed == [None, None] else _lines(*(text if own is None else own for text, own in zip(texts, typed))),
                "reply_to": data.get("reply_to"),  # only the first can have one
                "merged": _request_ids(data),
            }
        return data

    def _belong_together(self, one: Entry, other: Entry) -> bool:
        def key(entry: Entry) -> tuple[Any, ...]:
            ws, data = entry
            source = self._input_source(data.get("client", "other"), data)
            return ws, source, data.get("chat_id"), data.get("channel_id"), (_discord_speaker(data) or {}).get("id")

        plain = not other[1].get("reply_to")  # what follows a reply can belong to it, but another reply is about something else
        one_picture = not all(data.get("image_b64") for _, data in (one, other))
        return plain and one_picture and key(one) == key(other) and key(one)[1] in MERGED_SOURCES

    def _is_lost(self, chat_id: Any) -> bool:
        """Whether this is the id of a chat that is gone, and not a title from ``[discord]`` that only looks like an id."""
        discord = self.config.discord
        named = (discord.active_chat_id, discord.voice_chat_id, *discord.channels.values())
        return isinstance(chat_id, str) and is_chat_id(chat_id) and chat_id not in named and not self.history.exists(chat_id)

    async def _run_chat(self, entry: Entry, *, may_restart: bool = False) -> Entry | None:
        """One turn. If it was broken off, because more came that belongs to it, or the bot that asked has gone, it is returned."""
        ws, data = entry
        try:
            image = self._decode_image(data)
        except ValueError as exc:
            await self._send(ws, _error_event(str(exc), data))
            return None
        text = str(data.get("text") or "")
        input_source = self._input_source(data.get("client", "other"), data)
        chat_id = data.get("chat_id")
        reply_to = _reply_to(data)
        speaker = self._speaker(input_source, data)
        if data.get("channel_id"):
            print(f"companion service: {input_source} turn, chat {chat_id!r}, channel {data['channel_id']!r}",
                  file=sys.stderr)
        if input_source in BOT_SOURCES and self._is_lost(chat_id):  # the brain would make a normal chat with this name
            if input_source != "discord-reaction":
                await self._send(ws, _error_event("unknown_chat", data))
            return None

        async def announce() -> None:
            await self._announce_user_message(
                input_source, text, data, has_image=image is not None, reply_to=reply_to, speaker=speaker
            )

        if input_source not in TYPED_SOURCES:  # the text of those can still grow
            await announce()
        if input_source == "discord-reaction":  # feedback for her to learn from: a reply would be a second message
            await self.brain.note_reaction(text, str(chat_id) if chat_id else None, speaker)
            return None
        typed = _typed(data) if input_source in DISCORD_SOURCES else None

        async def think() -> Any:
            if self.warming is not None:
                await asyncio.wait({self.warming})
            return await self.brain.companion_turn(
                text, chat_id=chat_id, image=image, input_source=input_source, reply_to=reply_to,
                speaker=speaker, channel_id=_channel_id(data) if input_source in BOT_SOURCES else None,
                **({} if typed is None else {"typed": typed}),
            )

        thinking = asyncio.create_task(think())
        self._thinking, self._broken_off = (entry, thinking), False
        self._may_restart = may_restart and input_source in TYPED_SOURCES
        limit = asyncio.timeout(TURN_TIMEOUT_S)
        result, failed = None, None
        try:
            async with limit:
                result = await thinking
        except asyncio.CancelledError:
            if not self._broken_off or asyncio.current_task().cancelling():  # type: ignore[union-attr]
                raise  # the service stops
            return self._thinking[0]
        except Exception as exc:  # noqa: BLE001
            failed = exc
        finally:
            ws, data = self._thinking[0]  # the bot may have asked again meanwhile
            self._thinking = None
            self._last_chat_at = self.clock()  # the quiet window starts when the reply lands
        if failed is not None:
            if input_source in TYPED_SOURCES:
                await announce()
            code = "timeout" if limit.expired() else _short_error(failed)
            print(f"companion service: a turn failed ({code if limit.expired() else f'{code} in {_place(failed)}'})", file=sys.stderr)
            await self._send(ws, _error_event(code, data, failed))
            return None
        event = self._event(result, input_source=input_source)
        request_id = data.get("request_id")
        event["request_id"] = str(request_id) if request_id else None
        event["chat_id"] = str(chat_id) if chat_id else None
        event["user_text"] = text
        event["has_image"] = image is not None
        if data.get("merged"):
            event["merged"] = data["merged"]
        answer = self._keep_answer((ws, data), event) if input_source in ("discord", "discord-voice") else None
        if input_source in TYPED_SOURCES:
            await announce()
        # Every client gets every turn; ``display`` tells each one whether to show it.
        if answer is None:
            await self._broadcast(event)
            return None
        if ws not in self._sockets:  # another bot does not know where this was asked
            event["channel_id"] = _channel_id(data)
        expected = set(answer.got_by)
        answer.got_by -= expected - await self._broadcast(event)
        return None

    def _keep_answer(self, entry: Entry, event: dict[str, Any]) -> Answer:
        """Remember it before it is sent, so that whoever asks or connects at this moment does not start a second turn."""
        ws, data = entry
        kept = {**event, "speak": False, "channel_id": _channel_id(data)}  # it is too late to say it in a call
        slim = {name: value for name, value in data.items() if name not in ("image_b64", "image_mime")}
        bots = {other for other, kind in self._kinds.items() if kind == "discord"}
        self._answers.append(answer := Answer((ws, slim), kept, self.clock(), bots))
        return answer

    @staticmethod
    def _input_source(kind: str, data: dict[str, Any]) -> str:
        if kind == "other" and data.get("source") in SELF_DECLARED_SOURCES:
            return str(data["source"])
        if kind == "discord":
            return str(data["source"]) if data.get("source") in BOT_SOURCES else "discord"
        return "terminal"

    def _speaker(self, input_source: str, data: dict[str, Any]) -> dict[str, Any] | None:
        """Who is talking. Everyone at the PC is the owner; Discord clients say who it is."""
        if input_source in DISCORD_SOURCES:
            return _discord_speaker(data)
        return {"id": None, "name": self.config.discord.owner_name, "is_owner": True}

    async def _announce_user_message(
        self,
        input_source: str,
        text: str,
        data: dict[str, Any],
        *,
        has_image: bool,
        reply_to: dict[str, Any] | None = None,
        speaker: dict[str, Any] | None = None,
    ) -> None:
        """Show a typed message to the clients that did not see it being typed.

        Terminals get terminal-typed text from the reply's ``user_text``, so only Discord needs
        the event for those. The sender recognises its own by ``request_id``.
        """
        if input_source not in ("terminal", *DISCORD_SOURCES):
            return
        request_id, chat_id = data.get("request_id"), data.get("chat_id")
        event = {
            "type": "user_message",
            "text": text,
            "source": input_source,
            "chat_id": str(chat_id) if chat_id else None,
            "request_id": str(request_id) if request_id else None,
            "has_image": has_image,
        }
        if reply_to is not None:
            event["reply_to"] = reply_to
        if speaker is not None:
            event["speaker"] = speaker
        await self._broadcast(event, only="discord" if input_source == "terminal" else None)

    def _decode_image(self, data: dict[str, Any]) -> tuple[bytes, str] | None:
        b64 = data.get("image_b64")
        if not b64:
            return None
        mime = str(data.get("image_mime") or "image/png")
        if mime not in ALLOWED_IMAGE_MIME:
            raise ValueError("unsupported_image_mime")
        try:
            raw = base64.b64decode(str(b64), validate=True)
        except (binascii.Error, ValueError):
            raise ValueError("invalid_image") from None
        if len(raw) > MAX_IMAGE_BYTES:
            raise ValueError("image_too_large")
        return raw, mime

    async def tts_audio(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        reply_id = request.match_info["id"]
        if reply_id not in self._replies:
            return web.json_response({"error": "not_found"}, status=404)
        speech = self._speech(reply_id)
        speech.listeners += 1
        try:
            return await self._send_speech(request, speech)
        except ConnectionResetError:  # the client went away: nobody gets this
            return web.Response()
        finally:
            speech.listeners -= 1
            if not speech.listeners and not speech.complete:  # nobody listens any more, or it failed: the next one starts again
                speech.task.cancel()
                if self._speeches.get(reply_id) is speech:
                    del self._speeches[reply_id]

    def _speech(self, reply_id: str) -> Speech:
        """The audio of a reply. Two clients may ask for it at once: it is synthesized only once."""
        speech = self._speeches.get(reply_id)
        if speech is None:
            speech = Speech(self.tts.stream(self._replies[reply_id], self._voices.get(reply_id)))
            self._speeches[reply_id] = speech
        return speech

    async def _send_speech(self, request: web.Request, speech: Speech) -> web.StreamResponse:
        """The audio, passed on while it is made. An error before the first byte is a 502; later the connection breaks off."""

        async def more(have: int) -> None:
            while not await speech.wait(have, DISCONNECT_POLL_S):
                if request.transport is None or request.transport.is_closing():
                    raise ConnectionResetError  # the client went away

        await more(0)
        if speech.complete:
            return web.Response(body=bytes(speech.audio), content_type="audio/mpeg")
        if not speech.audio:
            return web.json_response({"error": _short_error(speech.error or RuntimeError("cancelled"))}, status=502)
        response = web.StreamResponse()
        response.content_type = "audio/mpeg"
        await response.prepare(request)
        sent = 0
        while sent < len(speech.audio) or not speech.task.done():
            chunk = bytes(speech.audio[sent:])
            if chunk:
                await response.write(chunk)
                sent += len(chunk)
            await more(sent)
        if not speech.complete:
            print(f"companion service: speech broke off ({_short_error(speech.error or RuntimeError('cancelled'))})",
                  file=sys.stderr)
            if request.transport is not None:
                request.transport.close()  # without the end of the chunked body, so the client knows
            return response
        await response.write_eof()
        return response

    async def proactive_test(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        if self._busy.locked():
            return web.json_response({"type": "error", "error": "busy"}, status=409)
        seed = self.seed_source() if self.seed_source else DEFAULT_PROACTIVE_SEED
        async with self._busy:
            try:
                async with asyncio.timeout(TURN_TIMEOUT_S):
                    result = await self.brain.proactive_turn(seed)
            except Exception as exc:  # noqa: BLE001
                return web.json_response({"type": "error", "error": _short_error(exc)}, status=502)
        event = self._event(result, "proactive", input_source="proactive")
        await self._broadcast(event)
        return web.json_response(event)

    # ---------------------------------------------------- proactive scheduler

    def _proactive_blocked(self, now: float) -> bool:
        """The user is mid-conversation: do not interrupt."""
        if self._busy.locked():
            return True
        last_chat = self._last_chat_at
        return last_chat is not None and now - last_chat < self.config.idle.quiet_after_s

    def _proactive_chat_is_roleplay(self) -> bool:
        """Whether an unprompted remark would land in a roleplay.

        A proactive turn names no chat, so it goes to ``[discord] active_chat_id``. That is a roleplay only if it
        is the id of one: a title never resolves to a roleplay chat (``CompanionBrain._chat_titled``).
        """
        return self.history.roleplay_scenario(self.config.discord.active_chat_id) is not None

    async def scheduler_tick(self, now: float | None = None) -> dict[str, Any] | None:
        """One scheduler step. Returns the broadcast proactive event, or None."""
        if self.idle is None or self.quota is None or not self._sockets:
            return None
        now = self.clock() if now is None else now
        self.idle.tick(now, self._last_user_message_at)
        if self._proactive_blocked(now) or self._proactive_chat_is_roleplay():
            return None
        seed_text = self.idle.maybe_proactive(now, self.quota)  # not-asleep, cooldown, cap, quota
        if not seed_text:
            return None
        async with self._busy:
            try:
                async with asyncio.timeout(TURN_TIMEOUT_S):
                    result = await self.brain.proactive_turn(seed_text)
            except Exception as exc:  # noqa: BLE001
                print(f"companion service: proactive turn failed ({_short_error(exc)})", file=sys.stderr)
                return None
        event = self._event(result, "proactive", input_source="proactive")
        await self._broadcast(event)
        return event

    async def _scheduler_loop(self) -> None:
        interval = max(1.0, self.config.idle.scheduler_interval_s)
        self.backup_tick()
        while True:
            await asyncio.sleep(interval)
            self.backup_tick()
            try:
                await self.scheduler_tick()
            except Exception as exc:  # noqa: BLE001 - the loop must survive anything
                print(f"companion service: scheduler error ({_short_error(exc)})", file=sys.stderr)
            await tick_features(self.features, datetime.fromtimestamp(self.clock()).astimezone())

    # -------------------------------------------------------------- backups

    def backup_tick(self) -> Path | None:
        """Make a backup if the last one is ``every_hours`` old. Never raises; returns the new folder, or None.

        The folder names in ``backups/`` are the record of what was backed up when, so there is no state to
        save.

        Not in a thread on purpose: every write to memory and history happens on this event loop, and on
        Windows a file being copied by a thread would make the brain's rename of it fail.
        """
        config = self.config
        if self.backup_root is None or not config.backup.enabled:
            return None
        now_s = self.clock()
        if now_s < self._backup_retry_at:
            return None
        now = datetime.fromtimestamp(now_s, timezone.utc)
        try:
            dest = backup_dir(config, self.backup_root)
            if not backup_due(dest, now, config.backup.every_hours):
                return None
            path = run_backup(dest, now, config=config, root=self.backup_root)
            size = log_backup(path, self.backup_root / config.paths.logs_dir / "backups.log", now)
        except Exception as exc:  # noqa: BLE001 - a failed backup must not stop the loop
            self._backup_retry_at = now_s + BACKUP_RETRY_S
            self._backup_error = f"{type(exc).__name__}: {exc}"[:200]
            print(f"companion service: backup failed\n{traceback.format_exc()}", file=sys.stderr)
            return None
        self._backup_error = None  # that one is incomplete is in the backup itself
        print(f"companion service: backup made: {path} ({size} bytes)", file=sys.stderr)
        return path

    # ------------------------------------------------------------- watchdog

    def watchdog_check(self, now: float | None = None) -> bool:
        """Set ``orphaned`` once no client has been connected for ``orphan_timeout_s``.

        Only armed after the first client connected.
        """
        timeout = self.config.companion.orphan_timeout_s
        if timeout <= 0 or not self._ever_connected or self._sockets or self._empty_since is None:
            return False
        now = self.clock() if now is None else now
        if now - self._empty_since >= timeout:
            self.orphaned.set()
            return True
        return False

    async def _watchdog_loop(self) -> None:
        poll = min(WATCHDOG_POLL_S, max(0.05, self.config.companion.orphan_timeout_s / 4))
        while not self.orphaned.is_set():
            await asyncio.sleep(poll)
            self.watchdog_check()


# ------------------------------------------------------------------- main


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m core.companion_service")
    parser.add_argument("--port", type=int, default=None, help="default: [service] port; 0 = ephemeral")
    parser.add_argument("--fake", action="store_true", help="FakeBrain + FakeTTS, no model/TTS calls")
    parser.add_argument("--service-file", default=None,
                        help="where to publish port + token (default: <memory_dir>/service.json; none with --fake)")
    parser.add_argument("--config", default="config.toml", help="config.toml to read")
    return parser.parse_args(argv)


async def _serve(args: argparse.Namespace) -> int:  # pragma: no cover - exercised via subprocess test
    from core.config import _read_toml, load_config, not_toml
    from core.idle import IdleController
    from core.quota import QuotaGuard
    from core.service_link import remove_service_file, service_file, write_service_file
    from core.settings_schema import unread, usable

    try:
        config = load_config(args.config)
        raw, problems = usable(_read_toml(args.config))
    except ValueError as exc:
        print(f"companion service: not started. {not_toml(args.config, exc)}", file=sys.stderr)
        return 1
    if ignored := unread(raw):
        print(f"companion service: nothing reads these settings: {', '.join(ignored)}", file=sys.stderr)
    for problem in problems:
        print(f"companion service: {problem}", file=sys.stderr)
    if not args.fake:
        from core.restore import RestoreError, finish_interrupted

        try:
            finish_interrupted(REPO_ROOT)  # before anything reads or writes the memory
        except RestoreError as exc:
            print(f"companion service: not started. {exc}", file=sys.stderr)
            return 1
    memory_dir = Path(config.paths.memory_dir)
    loop = asyncio.get_running_loop()
    loop.set_exception_handler(ignore_lost_connections)
    # Requests that nobody waits for any more keep their thread for up to 30 s. The usual 8 threads would run out while Google is
    # slow and the user adds to a message, and the next request would have to wait for one.
    loop.set_default_executor(Workers(32, "worker"))
    # Before numpy is imported: for each processor OpenBLAS sets aside 30 MB, for matrices far larger than any here.
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
    ahead: list[Callable[[], Any]] = []
    closers: list[Callable[[], Any]] = []
    quota = QuotaGuard(config)
    features: list[Any] = []
    context: FeatureContext | None = None
    if args.fake:
        from core.fakes import FakeBrain, FakeTTS

        brain: Any = FakeBrain(delay_s=0.4)
        tts: Any = FakeTTS()
        idle = IdleController(config, state_path=memory_dir / "idle_state.fake.json", start=time.time())
    else:
        from core.brain import CompanionBrain
        from core.history import ChatHistory
        from core.memory import DamagedMemory, MemoryStore
        from core.tools import ToolBox
        from core.tts import FishTTS
        from providers.gemini import GeminiProvider

        try:
            memory = MemoryStore(config)
        except DamagedMemory as exc:
            print(f"companion service: not started. {exc}", file=sys.stderr)
            return 1
        model, history = GeminiProvider(config), ChatHistory()
        brain = CompanionBrain(config, model, history, memory, mood_path=memory_dir / "mood.json")
        tts = FishTTS(config)
        context = FeatureContext(
            config, model, history, memory, embed=memory.embed, memory_dir=memory_dir,
            logs_dir=Path(config.paths.logs_dir), quota=quota, tts=tts, config_path=Path(args.config).resolve(),
        )
        features = load_features(context)
        brain.tools = ToolBox(context)
        idle = IdleController(config, state_path=memory_dir / "idle_state.json", start=time.time())
        closers += [tts.close, memory.close]
        ahead = [lambda: brain.schema, lambda: model._get_client(), memory.preload]  # noqa: SLF001

    def seed() -> str:
        candidates = idle.available_seeds()
        return idle.rng.choice(candidates).text if candidates else DEFAULT_PROACTIVE_SEED

    transient = config.service.shutdown_on_last_client or not config.service.persistent
    server = CompanionService(
        config, brain, tts, seed_source=seed, idle=idle, quota=quota,
        shutdown_on_last_client=transient, backup_root=None if args.fake else REPO_ROOT, features=features,
    )
    if context is not None:
        context.listening, context.announce = server.discord_connected, server.announce
        warming = asyncio.create_task(context.model.warm_up())  # noqa: F841 - a task that nobody holds may be dropped
    info_path = Path(args.service_file) if args.service_file else None if args.fake else service_file(config)
    try:
        try:
            port = await server.start(args.port)
        except OSError as exc:
            wanted = config.service.port if args.port is None else args.port
            print(f"companion service: cannot listen on port {wanted} ({_short_error(exc)}). "
                  "Is it already running?", file=sys.stderr)
            return 1
        if info_path is not None:
            write_service_file(info_path, port, server.token)
        mode = "fake" if args.fake else "live"
        life = "until its last client leaves" if transient else "until Ctrl+C"
        print(f"companion service on http://{config.service.host}:{port} ({mode}), runs {life}", file=sys.stderr)
        print(ready_line(port, server.token), flush=True)
        if ahead:
            server.warming = asyncio.ensure_future(asyncio.to_thread(warm_up, *ahead))
        await server.orphaned.wait()
        print("companion service: no client left, shutting down", file=sys.stderr)
        return 0
    finally:
        if info_path is not None:
            remove_service_file(info_path, server.token)
        await server.stop()
        for close in closers:
            result = close()
            if asyncio.iscoroutine(result):
                await result


def main() -> None:  # pragma: no cover - exercised via subprocess test
    """Run the service, and end the process as soon as everything is put away.

    Python would wait for every thread first, and one that waits for Gemini takes up to 30 s (120 s in the background): the
    launcher kills after 10. Nothing in a thread has to finish. They ask Gemini, load, read, embed or compute. Memory, history
    and backups are written on the event loop, and a key is stored within the request that ``stop`` waits for.
    """
    stop_on_ctrl_break()
    args = _parse_args()
    code = 1
    try:
        code = asyncio.run(_serve(args))  # its end cancels what still waits for a thread, which logs those requests
    except KeyboardInterrupt:
        code = 0
    except Exception:  # noqa: BLE001 - as Python would print it
        traceback.print_exc()
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except (AttributeError, OSError, ValueError):  # there is none, or nobody reads it any more
            pass
    os._exit(code)


if __name__ == "__main__":  # pragma: no cover
    main()
