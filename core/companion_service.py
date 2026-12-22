"""Always-on local companion service (aiohttp), bound to loopback only.

One process owns the brain, history writes, TTS, STT and the proactive scheduler; the terminal,
the desktop orb and the Discord bot are WebSocket clients. It runs until Ctrl+C.

Endpoints (``token`` = random per-start secret, passed as ``?token=`` or
``Authorization: Bearer <token>``):

- ``GET  /health``                    -> ``{"ok": true}`` (no token)
- ``GET  /ws?token=...``              -> WebSocket (see "WS messages"). Bad token -> 401 before upgrade.
                                         ``&client=terminal|orb|discord|other`` tags the client. No
                                         tag = the orb renderer (it does not tag itself); an unknown
                                         tag = ``other``, which behaves like a terminal.
- ``GET  /tts/{id}?token=...``        -> ``audio/mpeg`` for a reply id; 404 if unknown.
- ``POST /proactive/test?token=...``  -> runs one proactive turn, broadcasts it, returns it.
- ``GET  /status?token=...``          -> ``{"ok_count", "daily_limit", "remaining", "mood", "model"}``.
- ``GET  /history/list?token=...``    -> ``[{"chat_id", "title", "updated_at", "message_count"}]``, newest first.
- ``GET  /history/{chat_id}/messages?token=...`` -> ``[{"ts", "role", "content"}]``; 404 if unknown.

WS messages, client -> server:

- ``{"type": "chat", "text", "image_b64"?, "image_mime"?, "chat_id"?, "request_id"?, "source"?,
  "reply_to"?, "speaker"?}`` (``source`` is only honoured from ``other`` clients; the tag decides for the rest).
  ``reply_to`` = ``{"message_id", "author_name", "is_from_bot", "content"}``: the Discord message
  this one answers; it goes into the prompt, not into the saved history.
  ``speaker`` = ``{"id", "name", "is_owner"}``: who wrote it, honoured for Discord turns only (every
  other turn is the owner's). It goes into the system instruction, not into the saved history.
  For Discord and ``watch`` turns ``chat_id`` may be a chat title; the brain creates that chat on first use.
- ``{"type": "activity", "last_interaction_ms", "cursor_speed", "orb_hovered"}`` every few seconds;
  ``last_interaction_ms`` is how long ago (ms) the user last moved the cursor or used the orb.
- ``{"type": "screenshot", "id", "ok", "image_b64"?, "image_mime"?}`` answering ``request_screenshot``.
- ``{"type": "settings_get"}`` / ``{"type": "settings_set", "theme"?, "muted"?}``.
- ``{"type": "playback_started" | "playback_ended", "id"}`` around TTS playback (echo guard).
- ``{"type": "active_chat", "chat_id"}`` from the terminal link: the chat voice turns go to.
- ``{"type": "voice_state", "in_voice", "muted", "channel_id"}`` from the Discord bot: whether it is in a
  voice call (forgotten when that socket closes).

WS messages, server -> client:

- ``{"type": "reply", "id", "reply", "emotion", "sfx", "mood", "source": "chat",
  "request_id", "chat_id", "user_text", "has_image", "input_source", "display", "speak",
  "speak_to", "react"?}`` (broadcast to
  every client, so the terminal and the orb both see every turn; ``request_id`` echoes the
  sender's, else null, and so does ``chat_id``; ``react`` is an emoji the Discord bot puts on the user's message)
- ``{"type": "proactive", "id", "reply", "emotion", "sfx", "mood", "source": "proactive",
  "input_source", "display", "speak", "speak_to"}`` (broadcast)
- ``{"type": "voice_transcript", "text", "input_source": "voice"}`` (broadcast before a voice reply)
- ``{"type": "user_message", "text", "source", "chat_id", "request_id", "has_image", "reply_to"?,
  "speaker"?}``
  before the reply: Discord-typed turns go to every client, terminal-typed turns to Discord clients only.
  ``source`` is ``discord-reaction`` when the user put an emoji on one of the bot's messages, and
  ``discord-voice`` for something said in a Discord call
- ``{"type": "orb_state", "state": "listening" | "hearing" | "thinking" | "speaking" | "idle"}``
- ``{"type": "idle", "state": "awake" | "sleepy" | "asleep"}`` (broadcast on change)
- ``{"type": "request_screenshot", "id"}`` (only when ``[idle] screen_checkin = true``)
- ``{"type": "settings", "theme", "muted"}``
- ``{"type": "error", "error", "detail"?, "request_id"?}`` (to the sender only; a failed voice turn
  has no sender, so its error is broadcast with ``"input_source": "voice"``). ``detail`` is our own
  Gemini error text, e.g. the invalid-JSON snippet.

Proactive scheduler: every ``[idle] scheduler_interval_s`` the server ticks the IdleController
and, unless a chat is in flight, the orb is hovered/in use, or the last orb chat was less than
``[idle] quiet_after_s`` ago, asks ``IdleController.maybe_proactive(now, QuotaGuard)`` for a seed
(that call enforces not-asleep, cooldown, the per-hour cap and the daily-quota reserve).

Reply routing (every reply/proactive payload): ``input_source`` is ``terminal`` (typed in the
terminal), ``voice`` (STT), ``screenshot`` (the orb's screenshot button), ``proactive``,
``discord``, ``discord-reaction``, ``discord-voice`` (said in a Discord call) or ``watch`` (the bot's periodic
screenshot, always the owner's); ``display`` is ``terminal`` for terminal-typed turns (the orb shows no bubble),
``both`` (terminal + orb) for voice, and ``all`` (terminal + orb + Discord) otherwise; ``speak``
is true (the orb plays TTS unless muted) except for ``discord-reaction`` and emoji-only replies.
``speak_to`` lists who plays the audio, ``orb`` and/or ``discord``, and ``speak`` is just whether it is
non-empty: while the bot is in a call and not muted it speaks everything but terminal-typed turns, and
the orb stays silent unless ``[discord] voice_mute_orb = false``.
The Discord bot also mirrors terminal-typed
turns unless ``[discord] mirror_terminal = false``.

Voice (``[stt]``, sidecar in ``core/stt_sidecar.py``): ready -> listening, speech_start ->
hearing, transcript -> thinking (a voice turn; ignored while a chat is in flight), reply ->
speaking. Echo guard: STT is paused when a spoken reply is broadcast (unless muted), stays
paused while the renderer reports playback, and resumes ``[stt] resume_delay_ms`` after
``playback_ended``, or right away if playback has not started within
``PLAYBACK_START_TIMEOUT_S`` (the clock is held while ``/tts`` is synthesizing that reply).
While the Discord bot is in a call (``voice_state``) STT stays paused, whoever speaks: the call is the way to
talk to Neuro then. ``orb_state`` does not show it.

Lifetime: the service runs until SIGINT. With ``--shutdown-on-last-client`` (how F6 starts it when
no service is running) or ``[service] shutdown_on_last_client = true`` / ``persistent = false`` it
sets ``orphaned`` and exits once no client has been connected for ``[companion] orphan_timeout_s``.

In always-on mode the microphone is only open while an orb is connected: the STT sidecar starts
with the first orb client and stops ``ORB_GONE_GRACE_S`` after the last one leaves.

``/tts`` and ``/status`` send ``Access-Control-Allow-Origin: *`` so the Electron page
(a ``file://`` origin) can ``fetch`` them; the token still gates every response.

Run with ``python -m core.companion_service [--port N] [--fake] [--shutdown-on-last-client]
[--service-file PATH] [--config PATH]``. The port and token are also written to
``<memory_dir>/service.json`` (gitignored) so local clients can find it; see ``core/service_link.py``.
Once listening it prints exactly one machine-parseable line to stdout and flushes::

    ORB_READY port=<PORT> token=<TOKEN>

``core.orb_launcher.OrbSession`` reads that line. ``--fake`` uses FakeBrain/FakeTTS
(no model or TTS calls) for offline checks.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
from collections import OrderedDict
import argparse
from collections.abc import Callable
import hmac
import json
import secrets
import sys
import time
from typing import Any, Protocol
import uuid

from pathlib import Path

from aiohttp import WSMsgType, web

from core.config import AppConfig
from core.emoji import strip_emoji
from core.history import ChatHistory
from core.process_control import stop_on_ctrl_break

HOST = "127.0.0.1"
LOOPBACK_HOSTS = ("127.0.0.1", "localhost")
MAX_REPLIES = 64
MAX_IMAGE_BYTES = 6 * 1024 * 1024
ALLOWED_IMAGE_MIME = {"image/png", "image/jpeg", "image/webp"}
DISCONNECT_POLL_S = 0.05
DEFAULT_PROACTIVE_SEED = "Say hi and check in briefly."
READY_PREFIX = "ORB_READY"
CORS_PATHS = ("/tts/", "/status")
ORB_THEMES = ("midnight", "mono", "amber")
SCREENSHOT_TIMEOUT_S = 10.0
WATCHDOG_POLL_S = 1.0
PLAYBACK_START_TIMEOUT_S = 2.0
ORB_STATES = ("listening", "hearing", "thinking", "speaking", "idle")
DISCORD_SOURCES = ("discord", "discord-reaction", "discord-voice")  # typed, an emoji, said in a call
BOT_SOURCES = (*DISCORD_SOURCES, "watch")  # what the bot may send; "watch" is its periodic capture of the owner's screen
INPUT_SOURCES = ("terminal", "voice", "screenshot", "proactive", *BOT_SOURCES)
DISPLAY = {
    "terminal": "terminal", "voice": "both", "screenshot": "all", "proactive": "all",
    **dict.fromkeys(BOT_SOURCES, "all"),
}
UNSPOKEN_SOURCES = ("discord-reaction",)  # answered in text only
CLIENT_KINDS = ("terminal", "orb", "discord", "other")
SELF_DECLARED_SOURCES = ("terminal", "voice", "screenshot", *BOT_SOURCES)
MAX_SPEAKER_NAME_CHARS = 64
ORB_GONE_GRACE_S = 3.0  # an orb that reconnects within this keeps the mic and playback state


def ready_line(port: int, token: str) -> str:
    """The exact stdout line the launcher waits for."""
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
    ) -> Any: ...
    async def proactive_turn(self, seed_text: str, chat_id: str | None = None, image: Any = None) -> Any: ...


class TTS(Protocol):
    async def synthesize(self, text: str) -> bytes: ...


class Quota(Protocol):
    def can_proactive(self, now: Any = None) -> bool: ...


class Stt(Protocol):
    """core.stt_sidecar.SttSidecar (or a test fake)."""

    paused: bool

    @property
    def running(self) -> bool: ...

    async def start(self, on_event: Callable[[dict[str, Any]], Any]) -> bool: ...
    async def pause(self) -> bool: ...
    async def resume(self) -> bool: ...
    async def stop(self) -> None: ...


def routing(input_source: str) -> dict[str, Any]:
    """Where a reply is shown (``DISPLAY``). Terminal-typed turns get no orb bubble, only speech."""
    source = input_source if input_source in INPUT_SOURCES else "terminal"
    return {"input_source": source, "display": DISPLAY[source], "speak": source not in UNSPOKEN_SOURCES}


def client_kind(tag: str | None) -> str:
    """``?client=`` -> a client kind. The orb renderer does not tag itself, so no tag means orb."""
    if not tag:
        return "orb"
    return tag if tag in CLIENT_KINDS else "other"


def _short_error(exc: BaseException) -> str:
    return type(exc).__name__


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
    return event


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


def _num(value: Any, default: float = 0.0) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return out if out == out and out not in (float("inf"), float("-inf")) else default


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
        config_path: Path | str | None = None,
        screenshot_timeout_s: float = SCREENSHOT_TIMEOUT_S,
        stt: Stt | None = None,
        playback_start_timeout_s: float = PLAYBACK_START_TIMEOUT_S,
        history: ChatHistory | None = None,
        shutdown_on_last_client: bool = False,
        stt_on_demand: bool = False,
        orb_gone_grace_s: float = ORB_GONE_GRACE_S,
    ) -> None:
        self.config = config
        self.brain = brain
        self.tts = tts
        self.token = token or secrets.token_urlsafe(32)
        self.seed_source = seed_source  # callable () -> str, e.g. idle seed picker
        self.status_source = status_source or self._default_status
        self.idle = idle  # core.idle.IdleController; None disables the proactive scheduler
        self.quota = quota  # core.quota.QuotaGuard
        self.clock = clock
        self.config_path = Path(config_path) if config_path is not None else None
        self.screenshot_timeout_s = screenshot_timeout_s
        self._busy = asyncio.Lock()
        self._replies: OrderedDict[str, str] = OrderedDict()
        self._tts_locks: dict[str, asyncio.Lock] = {}  # replies being synthesized
        self._audio: OrderedDict[str, bytes] = OrderedDict()
        self._sockets: set[web.WebSocketResponse] = set()
        self._kinds: dict[web.WebSocketResponse, str] = {}  # socket -> CLIENT_KINDS entry
        # Discord voice, as reported by the bot; belongs to the socket that reported it
        self.bot_in_voice = False
        self.bot_voice_muted = False
        self.bot_voice_channel_id: int | None = None
        self._voice_ws: web.WebSocketResponse | None = None
        # The call is the way to talk to Neuro while the bot is in one: the orb's mic stays paused throughout
        self.stt_paused_by_voice = False
        self.history = history if history is not None else ChatHistory()  # read-only here
        self._runner: web.AppRunner | None = None
        self._tasks: list[asyncio.Task[Any]] = []
        self.port: int | None = None
        # idle / activity feed
        self._last_interaction = clock()
        self._cursor_speed = 0.0
        self._hovered = False
        self._last_chat_at: float | None = None
        self._idle_state: str | None = None
        self._pending_shots: dict[str, asyncio.Future[dict[str, Any]]] = {}
        # last-client watchdog (F6-spawned servers only)
        self.shutdown_on_last_client = shutdown_on_last_client
        self.orphaned = asyncio.Event()
        self._ever_connected = False
        self._empty_since: float | None = None
        # voice (STT sidecar) + orb state + echo guard
        self.stt = stt
        self.stt_on_demand = stt_on_demand  # always-on mode: mic only while an orb is connected
        self.orb_gone_grace_s = orb_gone_grace_s
        self._orb_lock = asyncio.Lock()
        self._orb_tasks: set[asyncio.Task[None]] = set()
        self._stopping = False
        self.playback_start_timeout_s = playback_start_timeout_s
        self._stt_ready = False
        self.orb_state = "idle"
        self._active_chat_id: str | None = None
        self._speaking_id: str | None = None
        self._playback_started = False
        self._playback_timer: asyncio.Task[None] | None = None
        self._resume_task: asyncio.Task[None] | None = None
        self._voice_tasks: set[asyncio.Task[None]] = set()

    # ---------------------------------------------------------------- app

    def make_app(self) -> web.Application:
        app = web.Application()
        app.on_response_prepare.append(self._cors)
        app.router.add_get("/health", self.health)
        app.router.add_get("/status", self.status)
        app.router.add_get("/history/list", self.history_list)
        app.router.add_get("/history/{chat_id}/messages", self.history_messages)
        app.router.add_get("/ws", self.ws)
        app.router.add_get("/tts/{id}", self.tts_audio)
        app.router.add_post("/proactive/test", self.proactive_test)
        return app

    async def start(self, port: int | None = None, *, background: bool = True) -> int:
        """Bind to ``[service] host`` (port 0 = ephemeral) and return the bound port.

        ``background`` starts the proactive scheduler (when ``idle`` is set) and, with
        ``shutdown_on_last_client``, the last-client watchdog; tests drive ``scheduler_tick`` / ``watchdog_check`` directly instead.
        """
        host = self.config.service.host
        if host not in LOOPBACK_HOSTS:
            raise ValueError(f"[service] host must be one of {', '.join(LOOPBACK_HOSTS)}, not {host!r}")
        self._runner = web.AppRunner(self.make_app())
        await self._runner.setup()
        site = web.TCPSite(self._runner, host, self.config.service.port if port is None else port)
        await site.start()
        server = site._server  # noqa: SLF001
        self.port = server.sockets[0].getsockname()[1] if server and server.sockets else port
        if self.stt is not None and not self.stt_on_demand:
            await self.stt.start(self.on_stt_event)
        if background:
            if self.idle is not None and self.quota is not None:
                self._tasks.append(asyncio.create_task(self._scheduler_loop()))
            if self.shutdown_on_last_client and self.config.companion.orphan_timeout_s > 0:
                self._tasks.append(asyncio.create_task(self._watchdog_loop()))
        return int(self.port or 0)

    async def stop(self) -> None:
        self._stopping = True
        self._cancel_playback_timer()
        for task in [self._resume_task, *self._voice_tasks]:
            if task is not None:
                task.cancel()
        self._resume_task = None
        orb_tasks = list(self._orb_tasks)
        for task in orb_tasks:
            task.cancel()
        await asyncio.gather(*orb_tasks, return_exceptions=True)
        if self.stt is not None:
            try:
                await self.stt.stop()
            except Exception as exc:  # noqa: BLE001 - shutdown must finish
                print(f"companion service: STT stop failed ({_short_error(exc)})", file=sys.stderr)
        tasks, self._tasks = self._tasks, []
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for ws in list(self._sockets):
            await ws.close()
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None

    # ---------------------------------------------------------------- auth

    def _authorized(self, request: web.Request) -> bool:
        supplied = request.query.get("token", "")
        auth = request.headers.get("Authorization", "")
        if not supplied and auth.startswith("Bearer "):
            supplied = auth[len("Bearer ") :]
        return bool(supplied) and hmac.compare_digest(supplied.encode(), self.token.encode())

    # ------------------------------------------------------------- replies

    def _remember(self, text: str) -> str:
        reply_id = uuid.uuid4().hex
        self._replies[reply_id] = text
        while len(self._replies) > MAX_REPLIES:
            old, _ = self._replies.popitem(last=False)
            self._audio.pop(old, None)
            self._tts_locks.pop(old, None)
        return reply_id

    def _event(self, result: Any, event_type: str = "reply", input_source: str = "terminal") -> dict[str, Any]:
        reply_id = self._remember(result.reply)
        event = {
            "type": event_type,
            "id": reply_id,
            "reply": result.reply,
            "emotion": result.emotion,
            "sfx": result.sfx if self.config.sfx.enabled else "none",
            "mood": result.mood,
            "source": result.source,
        }
        event.update(routing(input_source))
        # An emoji-only reply has nothing to say aloud.
        speak = event["speak"] and bool(strip_emoji(result.reply))
        event["speak_to"] = self._speak_to(speak, event["display"])
        event["speak"] = bool(event["speak_to"])
        if result.react is not None:
            event["react"] = result.react
        return event

    def _speak_to(self, speak: bool, display: str) -> list[str]:
        """Who plays this reply's audio: the orb, the Discord bot in its voice call, both, or nobody."""
        if not speak:
            return []
        if display == "terminal" or not self.bot_in_voice or self.bot_voice_muted:
            return ["orb"]
        return ["discord"] if self.config.discord.voice_mute_orb else ["orb", "discord"]

    async def _set_voice_state(self, ws: web.WebSocketResponse | None, data: dict[str, Any]) -> None:
        self._voice_ws = ws
        self.bot_in_voice = data.get("in_voice") is True
        self.bot_voice_muted = data.get("muted") is True
        channel_id = data.get("channel_id")
        self.bot_voice_channel_id = channel_id if self.bot_in_voice and isinstance(channel_id, int) else None
        await self._pause_stt_for_voice(self.bot_in_voice)

    async def _pause_stt_for_voice(self, in_voice: bool) -> None:
        """Otherwise the call and the orb's mic both hear the owner, and one of the two gets ``busy``."""
        if in_voice == self.stt_paused_by_voice:
            return
        self.stt_paused_by_voice = in_voice
        if self.stt is None or not self.stt.running:
            return  # if it starts during the call, its "ready" event pauses it
        if in_voice:
            if not self.stt.paused:
                await self.stt.pause()
            if self.orb_state == "hearing":  # the pause drops what was being said
                await self.set_orb_state(self._rest_state())
        elif self.stt.paused and self._speaking_id is None:  # else the end of that reply resumes it
            await self.stt.resume()

    async def _broadcast(self, event: dict[str, Any], *, only: str | None = None) -> None:
        """Send to every client, or just to clients of kind ``only``."""
        for ws in list(self._sockets):
            if not ws.closed and (only is None or self._kinds.get(ws) == only):
                try:
                    await ws.send_json(event)
                except (ConnectionError, RuntimeError):
                    pass  # a socket closing mid-broadcast must not stop the others

    # ------------------------------------------------------------ handlers

    @staticmethod
    async def _cors(request: web.Request, response: web.StreamResponse) -> None:
        if request.path.startswith(CORS_PATHS):
            response.headers["Access-Control-Allow-Origin"] = "*"

    def _default_status(self) -> dict[str, Any]:
        from core.mood import MoodState
        from core.telemetry import today_ok_count

        ok_count = today_ok_count(self.config.paths.requests_log)
        limit = self.config.quota.daily_limit
        return {
            "ok_count": ok_count,
            "daily_limit": limit,
            "remaining": max(0, limit - ok_count),
            "mood": MoodState.load(Path(self.config.paths.memory_dir) / "mood.json").to_dict(),
            "model": self.config.model.default,
        }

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

    async def health(self, request: web.Request) -> web.Response:
        return web.json_response({"ok": True})

    async def ws(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        ws = web.WebSocketResponse(max_msg_size=MAX_IMAGE_BYTES * 2)
        await ws.prepare(request)
        self._sockets.add(ws)
        self._kinds[ws] = kind_tag = client_kind(request.query.get("client"))
        if kind_tag == "orb":
            self._orb_presence_changed()
        self._ever_connected = True
        self._empty_since = None
        tasks: set[asyncio.Task[None]] = set()
        if self.orb_state != "idle":
            await ws.send_json({"type": "orb_state", "state": self.orb_state})
        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                try:
                    data = json.loads(msg.data)
                except ValueError:
                    await ws.send_json({"type": "error", "error": "invalid_json"})
                    continue
                kind = data.get("type") if isinstance(data, dict) else None
                if kind == "activity":
                    await self._on_activity(data)
                    continue
                if kind == "screenshot":
                    self._on_screenshot(data)
                    continue
                if kind == "settings_get":
                    await ws.send_json(self._settings_event())
                    continue
                if kind == "settings_set":
                    await self._on_settings_set(ws, data)
                    continue
                if kind == "playback_started":
                    await self.on_playback_started(data.get("id"))
                    continue
                if kind == "playback_ended":
                    await self.on_playback_ended(data.get("id"))
                    continue
                if kind == "active_chat":
                    chat_id = data.get("chat_id")
                    self._active_chat_id = str(chat_id) if chat_id else None
                    continue
                if kind == "voice_state":
                    if kind_tag == "discord":
                        await self._set_voice_state(ws, data)
                    continue
                if kind != "chat":
                    await ws.send_json({"type": "error", "error": "unknown_type"})
                    continue
                if self._busy.locked():
                    await ws.send_json(_error_event("busy", data))
                    continue
                now = self.clock()
                self._last_chat_at = now
                if self._input_source(kind_tag, data) != "watch":  # a timer, not a sign that the user is there
                    self._last_interaction = max(self._last_interaction, now)
                task = asyncio.create_task(self._handle_chat(ws, data))
                tasks.add(task)
                task.add_done_callback(tasks.discard)
                await asyncio.sleep(0)  # let the task take the lock before the next message
        finally:
            self._sockets.discard(ws)
            self._kinds.pop(ws, None)
            if ws is self._voice_ws:
                await self._set_voice_state(None, {})
            if kind_tag == "orb":
                self._orb_presence_changed()
            if not self._sockets:
                self._empty_since = self.clock()
        return ws

    async def _handle_chat(self, ws: web.WebSocketResponse, data: dict[str, Any]) -> None:
        async with self._busy:
            try:
                image = self._decode_image(data)
            except ValueError as exc:
                await ws.send_json(_error_event(str(exc), data))
                return
            text = str(data.get("text") or "")
            kind = self._kinds.get(ws, "other")
            input_source = self._input_source(kind, data)
            chat_id = data.get("chat_id")
            if kind == "terminal" and chat_id:
                self._active_chat_id = str(chat_id)
            reply_to = _reply_to(data)
            speaker = self._speaker(input_source, data)
            await self._announce_user_message(
                input_source, text, data, has_image=image is not None, reply_to=reply_to, speaker=speaker
            )
            try:
                result = await self.brain.companion_turn(
                    text, chat_id=chat_id, image=image, input_source=input_source, reply_to=reply_to,
                    speaker=speaker,
                )
            except Exception as exc:  # noqa: BLE001
                if not ws.closed:
                    await ws.send_json(_error_event(_short_error(exc), data, exc))
                return
            finally:
                self._last_chat_at = self.clock()  # the quiet window starts when the reply lands
            event = self._event(result, input_source=input_source)
            request_id = data.get("request_id")
            event["request_id"] = str(request_id) if request_id else None
            event["chat_id"] = str(chat_id) if chat_id else None
            event["user_text"] = text
            event["has_image"] = image is not None
            # Every client gets every turn; ``display`` tells each one whether to show it.
            await self._broadcast(event)
        await self.after_reply(event)

    @staticmethod
    def _input_source(kind: str, data: dict[str, Any]) -> str:
        if kind == "orb":
            return "screenshot"  # the orb only sends screenshots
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
        text = self._replies.get(reply_id)
        if text is None:
            return web.json_response({"error": "not_found"}, status=404)
        audio = self._audio.get(reply_id)
        if audio is None and reply_id == self._speaking_id and not self._playback_started:
            # Synthesis can take longer than the playback-start timeout: hold the clock
            # while it runs and restart it once the audio is handed over (or fails).
            self._cancel_playback_timer()
            try:
                return await self._synthesize_response(request, reply_id, text)
            finally:
                if reply_id == self._speaking_id and not self._playback_started:
                    self._arm_playback_timer()
        return await self._synthesize_response(request, reply_id, text)

    async def _synthesize_response(self, request: web.Request, reply_id: str, text: str) -> web.StreamResponse:
        # The orb and the Discord bot may ask for the same reply at once: synthesize it only once.
        lock = self._tts_locks.setdefault(reply_id, asyncio.Lock())
        try:
            async with lock:
                return await self._synthesize_once(request, reply_id, text)
        finally:
            if reply_id in self._audio:
                self._tts_locks.pop(reply_id, None)

    async def _synthesize_once(self, request: web.Request, reply_id: str, text: str) -> web.StreamResponse:
        audio = self._audio.get(reply_id)
        if audio is None:
            task = asyncio.create_task(self.tts.synthesize(text))
            try:
                while not task.done():
                    await asyncio.wait({task}, timeout=DISCONNECT_POLL_S)
                    transport = request.transport
                    if not task.done() and (transport is None or transport.is_closing()):
                        task.cancel()  # client went away: stop the upstream request
                        break
                if task.cancelled():
                    raise asyncio.CancelledError
                audio = task.result()
            except asyncio.CancelledError:
                task.cancel()
                raise
            except Exception as exc:  # noqa: BLE001
                return web.json_response({"error": _short_error(exc)}, status=502)
            self._audio[reply_id] = audio
        return web.Response(body=audio, content_type="audio/mpeg")

    async def proactive_test(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        if self._busy.locked():
            return web.json_response({"type": "error", "error": "busy"}, status=409)
        seed = self.seed_source() if self.seed_source else DEFAULT_PROACTIVE_SEED
        async with self._busy:
            try:
                result = await self.brain.proactive_turn(seed)
            except Exception as exc:  # noqa: BLE001
                return web.json_response({"type": "error", "error": _short_error(exc)}, status=502)
        event = self._event(result, "proactive", input_source="proactive")
        await self._broadcast(event)
        await self.after_reply(event)
        return web.json_response(event)

    # ------------------------------------------------------ voice / orb state

    def _mic_live(self) -> bool:
        return self.stt is not None and self._stt_ready and self.stt.running

    def _rest_state(self) -> str:
        return "listening" if self._mic_live() else "idle"

    async def set_orb_state(self, state: str) -> None:
        if state not in ORB_STATES or state == self.orb_state:
            return
        self.orb_state = state
        await self._broadcast({"type": "orb_state", "state": state})

    def _orb_sockets(self) -> list[web.WebSocketResponse]:
        return [ws for ws in self._sockets if not ws.closed and self._kinds.get(ws) == "orb"]

    def _renderer_connected(self) -> bool:
        return bool(self._orb_sockets())

    def _orb_presence_changed(self) -> None:
        """Always-on mode: an orb connected or left; start or release what only it needs."""
        if not self.stt_on_demand or self._stopping:
            return
        delay = 0.0 if self._renderer_connected() else self.orb_gone_grace_s
        task = asyncio.create_task(self._sync_with_orb(delay))
        self._orb_tasks.add(task)
        task.add_done_callback(self._orb_tasks.discard)

    async def _sync_with_orb(self, delay: float) -> None:
        if delay:
            await asyncio.sleep(delay)
        async with self._orb_lock:
            if self._renderer_connected():
                if self.stt is not None and not self.stt.running:
                    self.stt.paused = False
                    await self.stt.start(self.on_stt_event)
                return
            # No orb left: nothing will report playback_ended or orb_hovered any more.
            self._hovered = False
            if self.stt is not None and self.stt.running:
                await self.stt.stop()
            self._stt_ready = False
            if self._resume_task is not None:
                self._resume_task.cancel()
                self._resume_task = None
            await self._end_speaking()

    async def on_stt_event(self, event: dict[str, Any]) -> None:
        """Called by the STT sidecar's reader for every stdout event (and ``exited``)."""
        kind = event.get("type")
        if kind == "ready":
            self._stt_ready = True
            speaking = self._speaking_id is not None
            if self.stt_paused_by_voice or (
                speaking and self.config.stt.pause_while_speaking and not self.config.orb.muted
            ):
                await self.stt.pause()  # type: ignore[union-attr]  # came up mid-reply, or during a call
            if not speaking and self.orb_state == "idle":
                await self.set_orb_state("listening")
        elif kind == "speech_start":
            if not self._busy.locked() and self.orb_state == "listening":
                await self.set_orb_state("hearing")
        elif kind == "transcript":
            text = str(event.get("text") or "").strip()
            if not text:
                if self.orb_state == "hearing":
                    await self.set_orb_state(self._rest_state())
                return
            task = asyncio.create_task(self.voice_turn(text))
            self._voice_tasks.add(task)
            task.add_done_callback(self._voice_tasks.discard)
            await asyncio.sleep(0)  # let it take the busy lock before the next event
        elif kind == "error":
            print(f"companion service: STT error ({event.get('error')})", file=sys.stderr)
        elif kind == "exited":
            self._stt_ready = False
            if self.orb_state in ("listening", "hearing"):
                await self.set_orb_state("idle")

    async def voice_turn(self, text: str) -> dict[str, Any] | None:
        """One spoken turn into the active chat. Returns the broadcast reply, or None."""
        if self._busy.locked():
            print("companion service: ignoring a voice transcript while a chat is in flight", file=sys.stderr)
            if self.orb_state == "hearing":
                await self.set_orb_state(self._rest_state())
            return None
        async with self._busy:
            now = self.clock()
            self._last_chat_at = now
            self._last_interaction = max(self._last_interaction, now)
            await self.set_orb_state("thinking")
            await self._broadcast({"type": "voice_transcript", "text": text, "input_source": "voice"})
            try:
                result = await self.brain.companion_turn(text, chat_id=self._active_chat_id, input_source="voice")
            except Exception as exc:  # noqa: BLE001
                # A spoken turn has no sender socket: everyone hears about the failure.
                error = _error_event(_short_error(exc), {}, exc)
                error["input_source"] = "voice"
                await self._broadcast(error)
                await self.set_orb_state(self._rest_state())
                return None
            finally:
                self._last_chat_at = self.clock()
            event = self._event(result, input_source="voice")
            event.update({"request_id": None, "user_text": text, "has_image": False})
            await self._broadcast(event)
        await self.after_reply(event)
        return event

    async def after_reply(self, event: dict[str, Any]) -> None:
        """A reply was broadcast: if the orb will speak it, go half-duplex (echo guard)."""
        speaks = "orb" in event["speak_to"] and not self.config.orb.muted and self._renderer_connected()
        if not speaks:
            if self.orb_state in ("hearing", "thinking"):
                await self.set_orb_state(self._rest_state())
            return
        if self._resume_task is not None:
            self._resume_task.cancel()
            self._resume_task = None
        self._speaking_id = str(event.get("id") or "") or None
        self._playback_started = False
        if self._mic_live() and self.config.stt.pause_while_speaking and not self.stt.paused:  # type: ignore[union-attr]
            await self.stt.pause()  # type: ignore[union-attr]
        await self.set_orb_state("speaking")
        self._arm_playback_timer()

    def _cancel_playback_timer(self) -> None:
        timer, self._playback_timer = self._playback_timer, None
        if timer is not None and timer is not asyncio.current_task():
            timer.cancel()

    def _arm_playback_timer(self) -> None:
        self._cancel_playback_timer()
        reply_id = self._speaking_id

        async def expire() -> None:
            await asyncio.sleep(self.playback_start_timeout_s)
            if self._speaking_id == reply_id and not self._playback_started:
                print("companion service: playback did not start, resuming the mic", file=sys.stderr)
                await self._end_speaking()

        self._playback_timer = asyncio.create_task(expire())

    def _stale_playback(self, reply_id: Any) -> bool:
        return bool(reply_id) and self._speaking_id is not None and str(reply_id) != self._speaking_id

    async def on_playback_started(self, reply_id: Any = None) -> None:
        if self._stale_playback(reply_id):
            return
        if self._speaking_id is None and reply_id:
            self._speaking_id = str(reply_id)  # audio we did not expect (e.g. a replay)
        self._playback_started = True
        self._cancel_playback_timer()
        if self._resume_task is not None:
            self._resume_task.cancel()
            self._resume_task = None
        if (
            self._mic_live()
            and self.config.stt.pause_while_speaking
            and not self.config.orb.muted
            and not self.stt.paused  # type: ignore[union-attr]
        ):
            await self.stt.pause()  # type: ignore[union-attr]
        await self.set_orb_state("speaking")

    async def on_playback_ended(self, reply_id: Any = None) -> None:
        if self._stale_playback(reply_id) or self._speaking_id is None:
            return
        self._cancel_playback_timer()
        if self._resume_task is not None:
            self._resume_task.cancel()
        delay = max(0.0, self.config.stt.resume_delay_ms / 1000.0)
        speaking_id = self._speaking_id

        async def resume_later() -> None:
            await asyncio.sleep(delay)
            if self._speaking_id == speaking_id:
                await self._end_speaking()

        self._resume_task = asyncio.create_task(resume_later())

    async def _end_speaking(self) -> None:
        self._speaking_id = None
        self._playback_started = False
        self._cancel_playback_timer()
        if self.stt is not None and self.stt.paused and self.stt.running and not self.stt_paused_by_voice:
            await self.stt.resume()
        await self.set_orb_state(self._rest_state())

    # ------------------------------------------------------- activity / idle

    async def _on_activity(self, data: dict[str, Any]) -> None:
        now = self.clock()
        ago_s = max(0.0, _num(data.get("last_interaction_ms"), 0.0) / 1000.0)
        self._last_interaction = now - ago_s
        self._cursor_speed = max(0.0, _num(data.get("cursor_speed"), 0.0))
        self._hovered = bool(data.get("orb_hovered"))
        await self._tick_idle(now)

    async def _tick_idle(self, now: float) -> None:
        if self.idle is None:
            return
        self.idle.tick(now, self._last_interaction, self._cursor_speed)
        state = self.idle.state.value
        if state != self._idle_state:
            self._idle_state = state
            await self._broadcast({"type": "idle", "state": state})

    def _proactive_blocked(self, now: float) -> bool:
        """The user is mid-conversation or about to interact: do not interrupt."""
        if self._busy.locked() or self._hovered or self.orb_state == "hearing":
            return True
        last_chat = self._last_chat_at
        return last_chat is not None and now - last_chat < self.config.idle.quiet_after_s

    async def scheduler_tick(self, now: float | None = None) -> dict[str, Any] | None:
        """One scheduler step. Returns the broadcast proactive event, or None."""
        if self.idle is None or self.quota is None or not self._sockets:
            return None
        now = self.clock() if now is None else now
        await self._tick_idle(now)
        if self._proactive_blocked(now):
            return None
        seed_text = self.idle.maybe_proactive(now, self.quota)  # not-asleep, cooldown, cap, quota
        if not seed_text:
            return None
        seed = self.idle.last_seed
        image = None
        if seed is not None and seed.kind == "screen_checkin" and self.config.idle.screen_checkin:
            image = await self.request_screenshot()
        if self._busy.locked():  # a chat started while we waited for the screenshot
            return None
        async with self._busy:
            try:
                result = await self.brain.proactive_turn(seed_text, image=image)
            except Exception as exc:  # noqa: BLE001
                print(f"companion service: proactive turn failed ({_short_error(exc)})", file=sys.stderr)
                return None
        event = self._event(result, "proactive", input_source="proactive")
        await self._broadcast(event)
        await self.after_reply(event)
        return event

    async def _scheduler_loop(self) -> None:
        interval = max(1.0, self.config.idle.scheduler_interval_s)
        while True:
            await asyncio.sleep(interval)
            try:
                await self.scheduler_tick()
            except Exception as exc:  # noqa: BLE001 - the loop must survive anything
                print(f"companion service: scheduler error ({_short_error(exc)})", file=sys.stderr)

    # ---------------------------------------------------------- screenshots

    async def request_screenshot(self) -> tuple[bytes, str] | None:
        """Ask a connected renderer for a screenshot (screen check-in opt-in only)."""
        if not self.config.idle.screen_checkin:
            return None
        sockets = self._orb_sockets()
        if not sockets:
            return None
        shot_id = uuid.uuid4().hex
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending_shots[shot_id] = future
        try:
            await sockets[0].send_json({"type": "request_screenshot", "id": shot_id})
            data = await asyncio.wait_for(future, self.screenshot_timeout_s)
            if not data.get("ok"):
                return None
            return self._decode_image(data)
        except (asyncio.TimeoutError, ValueError, ConnectionError, RuntimeError):
            return None
        finally:
            self._pending_shots.pop(shot_id, None)

    def _on_screenshot(self, data: dict[str, Any]) -> None:
        future = self._pending_shots.get(str(data.get("id") or ""))
        if future is not None and not future.done():
            future.set_result(data)

    # ------------------------------------------------------------- settings

    def _settings_event(self) -> dict[str, Any]:
        return {"type": "settings", "theme": self.config.orb.theme, "muted": self.config.orb.muted}

    async def _on_settings_set(self, ws: web.WebSocketResponse, data: dict[str, Any]) -> None:
        orb = self.config.orb
        if "theme" in data:
            theme = str(data.get("theme"))
            if theme not in ORB_THEMES:
                await ws.send_json({"type": "error", "error": "invalid_theme"})
                return
            orb.theme = theme
        if "muted" in data:
            orb.muted = bool(data.get("muted"))
        if self.config_path is not None:
            from core.config import save_section

            try:
                save_section("orb", {"theme": orb.theme, "muted": orb.muted}, self.config_path)
            except OSError:
                await ws.send_json({"type": "error", "error": "settings_save_failed"})
        await self._broadcast(self._settings_event())

    # ------------------------------------------------------------- watchdog

    def watchdog_check(self, now: float | None = None) -> bool:
        """Set ``orphaned`` once no client has been connected for ``orphan_timeout_s``.

        Only armed after the first client connected (Electron needs a moment to start).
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
    parser.add_argument("--shutdown-on-last-client", action="store_true",
                        help="exit once no client has been connected for a while (F6 without a running service)")
    parser.add_argument("--service-file", default=None,
                        help="where to publish port + token (default: <memory_dir>/service.json; none with --fake)")
    parser.add_argument("--config", default="config.toml", help="config.toml to read (and write [orb] to)")
    return parser.parse_args(argv)


async def _serve(args: argparse.Namespace) -> int:  # pragma: no cover - exercised via subprocess test
    from core.config import load_config
    from core.idle import IdleController
    from core.quota import QuotaGuard
    from core.service_link import remove_service_file, service_file, write_service_file

    config = load_config(args.config)
    memory_dir = Path(config.paths.memory_dir)
    closers: list[Callable[[], Any]] = []
    if args.fake:
        from core.orb_fakes import FakeBrain, FakeTTS

        brain: Any = FakeBrain(delay_s=0.4)
        tts: Any = FakeTTS()
        idle = IdleController(config, state_path=memory_dir / "idle_state.fake.json", start=time.time())
    else:
        from core.brain import CompanionBrain
        from core.history import ChatHistory
        from core.memory import MemoryStore
        from core.tts import FishTTS
        from providers.gemini import GeminiProvider

        memory = MemoryStore(config)
        brain = CompanionBrain(config, GeminiProvider(config), ChatHistory(), memory)
        tts = FishTTS(config)
        idle = IdleController(config, state_path=memory_dir / "idle_state.json", start=time.time())
        closers += [tts.close, memory.close]

    def seed() -> str:
        candidates = idle.available_seeds()
        return idle.rng.choice(candidates).text if candidates else DEFAULT_PROACTIVE_SEED

    stt = None
    if config.stt.enabled and not args.fake:
        from core.stt_sidecar import SttSidecar

        stt = SttSidecar(config)
    transient = (
        args.shutdown_on_last_client or config.service.shutdown_on_last_client or not config.service.persistent
    )
    server = CompanionService(
        config, brain, tts, seed_source=seed, idle=idle, quota=QuotaGuard(config), config_path=args.config, stt=stt,
        shutdown_on_last_client=transient, stt_on_demand=not transient,
    )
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


if __name__ == "__main__":  # pragma: no cover
    stop_on_ctrl_break()
    try:
        sys.exit(asyncio.run(_serve(_parse_args())))
    except KeyboardInterrupt:
        sys.exit(0)
