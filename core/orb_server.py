"""Local companion service (aiohttp), bound to 127.0.0.1 only.

Endpoints (``token`` = random per-start secret, passed as ``?token=`` or
``Authorization: Bearer <token>``):

- ``GET  /health``                    -> ``{"ok": true}`` (no token)
- ``GET  /ws?token=...``              -> WebSocket (see "WS messages"). Bad token -> 401 before upgrade.
                                         ``&client=terminal`` marks the terminal's link (Phase 5):
                                         it chats like the renderer but is never asked for screenshots.
- ``GET  /tts/{id}?token=...``        -> ``audio/mpeg`` for a reply id; 404 if unknown.
- ``POST /proactive/test?token=...``  -> runs one proactive turn, broadcasts it, returns it.
- ``GET  /status?token=...``          -> ``{"ok_count", "daily_limit", "remaining", "mood"}``.

WS messages, renderer -> server:

- ``{"type": "chat", "text", "image_b64"?, "image_mime"?, "chat_id"?, "request_id"?}``
- ``{"type": "activity", "last_interaction_ms", "cursor_speed", "orb_hovered"}`` every few seconds;
  ``last_interaction_ms`` is how long ago (ms) the user last moved the cursor or used the orb.
- ``{"type": "screenshot", "id", "ok", "image_b64"?, "image_mime"?}`` answering ``request_screenshot``.
- ``{"type": "settings_get"}`` / ``{"type": "settings_set", "theme"?, "muted"?}``.

WS messages, server -> renderer:

- ``{"type": "reply", "id", "reply", "emotion", "sfx", "mood", "source": "chat",
  "request_id", "user_text", "has_image"}`` (broadcast to every client, so the terminal and
  the orb both show every turn; ``request_id`` echoes the sender's, else null)
- ``{"type": "proactive", "id", "reply", "emotion", "sfx", "mood", "source": "proactive"}`` (broadcast)
- ``{"type": "idle", "state": "awake" | "sleepy" | "asleep"}`` (broadcast on change)
- ``{"type": "request_screenshot", "id"}`` (only when ``[idle] screen_checkin = true``)
- ``{"type": "settings", "theme", "muted"}``
- ``{"type": "error", "error", "request_id"?}`` (to the sender only)

Proactive scheduler: every ``[idle] scheduler_interval_s`` the server ticks the IdleController
and, unless a chat is in flight, the orb is hovered/in use, or the last orb chat was less than
``[idle] quiet_after_s`` ago, asks ``IdleController.maybe_proactive(now, QuotaGuard)`` for a seed
(that call enforces not-asleep, cooldown, the per-hour cap and the daily-quota reserve).

Orphan watchdog: once a client has connected, the server sets ``orphaned`` when no client has
been connected for ``[companion] orphan_timeout_s``. With ``--parent-pipe`` it also sets it when
its stdin hits EOF (the terminal that launched it died). ``python -m core.orb_server`` exits then.

``/tts`` and ``/status`` send ``Access-Control-Allow-Origin: *`` so the Electron page
(a ``file://`` origin) can ``fetch`` them; the token still gates every response.

Run with ``python -m core.orb_server [--port N] [--fake] [--parent-pipe] [--config PATH]``.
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
import os
import secrets
import sys
import threading
import time
from typing import Any, Protocol
import uuid

from pathlib import Path

from aiohttp import WSMsgType, web

from core.config import AppConfig

HOST = "127.0.0.1"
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


def ready_line(port: int, token: str) -> str:
    """The exact stdout line the launcher waits for."""
    return f"{READY_PREFIX} port={port} token={token}"


class Brain(Protocol):
    async def companion_turn(self, user_text: str, chat_id: str | None = None, image: Any = None) -> Any: ...
    async def proactive_turn(self, seed_text: str, chat_id: str | None = None, image: Any = None) -> Any: ...


class TTS(Protocol):
    async def synthesize(self, text: str) -> bytes: ...


class Quota(Protocol):
    def can_proactive(self, now: Any = None) -> bool: ...


def _short_error(exc: BaseException) -> str:
    return type(exc).__name__


def _error_event(code: str, data: dict[str, Any]) -> dict[str, Any]:
    event: dict[str, Any] = {"type": "error", "error": code}
    request_id = data.get("request_id")
    if request_id:
        event["request_id"] = str(request_id)
    return event


def _num(value: Any, default: float = 0.0) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return out if out == out and out not in (float("inf"), float("-inf")) else default


class OrbServer:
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
        self._audio: OrderedDict[str, bytes] = OrderedDict()
        self._sockets: set[web.WebSocketResponse] = set()
        self._terminal_sockets: set[web.WebSocketResponse] = set()  # Phase 5 terminal links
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
        # orphan watchdog
        self.orphaned = asyncio.Event()
        self._ever_connected = False
        self._empty_since: float | None = None

    # ---------------------------------------------------------------- app

    def make_app(self) -> web.Application:
        app = web.Application()
        app.on_response_prepare.append(self._cors)
        app.router.add_get("/health", self.health)
        app.router.add_get("/status", self.status)
        app.router.add_get("/ws", self.ws)
        app.router.add_get("/tts/{id}", self.tts_audio)
        app.router.add_post("/proactive/test", self.proactive_test)
        return app

    async def start(self, port: int | None = None, *, background: bool = True) -> int:
        """Bind to 127.0.0.1 (port 0 = ephemeral) and return the bound port.

        ``background`` starts the proactive scheduler (when ``idle`` is set) and the orphan
        watchdog loops; tests drive ``scheduler_tick`` / ``watchdog_check`` directly instead.
        """
        self._runner = web.AppRunner(self.make_app())
        await self._runner.setup()
        site = web.TCPSite(self._runner, HOST, self.config.companion.port if port is None else port)
        await site.start()
        server = site._server  # noqa: SLF001
        self.port = server.sockets[0].getsockname()[1] if server and server.sockets else port
        if background:
            if self.idle is not None and self.quota is not None:
                self._tasks.append(asyncio.create_task(self._scheduler_loop()))
            if self.config.companion.orphan_timeout_s > 0:
                self._tasks.append(asyncio.create_task(self._watchdog_loop()))
        return int(self.port or 0)

    async def stop(self) -> None:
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
        return reply_id

    def _event(self, result: Any, event_type: str = "reply") -> dict[str, Any]:
        reply_id = self._remember(result.reply)
        return {
            "type": event_type,
            "id": reply_id,
            "reply": result.reply,
            "emotion": result.emotion,
            "sfx": result.sfx if self.config.sfx.enabled else "none",
            "mood": result.mood,
            "source": result.source,
        }

    async def _broadcast(self, event: dict[str, Any]) -> None:
        for ws in list(self._sockets):
            if not ws.closed:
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
        }

    async def status(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        try:
            return web.json_response(self.status_source())
        except Exception as exc:  # noqa: BLE001
            return web.json_response({"error": _short_error(exc)}, status=500)

    async def health(self, request: web.Request) -> web.Response:
        return web.json_response({"ok": True})

    async def ws(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        ws = web.WebSocketResponse(max_msg_size=MAX_IMAGE_BYTES * 2)
        await ws.prepare(request)
        self._sockets.add(ws)
        if request.query.get("client") == "terminal":
            self._terminal_sockets.add(ws)
        self._ever_connected = True
        self._empty_since = None
        tasks: set[asyncio.Task[None]] = set()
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
                if kind != "chat":
                    await ws.send_json({"type": "error", "error": "unknown_type"})
                    continue
                if self._busy.locked():
                    await ws.send_json(_error_event("busy", data))
                    continue
                now = self.clock()
                self._last_chat_at = now
                self._last_interaction = max(self._last_interaction, now)
                task = asyncio.create_task(self._handle_chat(ws, data))
                tasks.add(task)
                task.add_done_callback(tasks.discard)
                await asyncio.sleep(0)  # let the task take the lock before the next message
        finally:
            self._sockets.discard(ws)
            self._terminal_sockets.discard(ws)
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
            try:
                result = await self.brain.companion_turn(text, chat_id=data.get("chat_id"), image=image)
            except Exception as exc:  # noqa: BLE001
                if not ws.closed:
                    await ws.send_json(_error_event(_short_error(exc), data))
                return
            finally:
                self._last_chat_at = self.clock()  # the quiet window starts when the reply lands
            event = self._event(result)
            request_id = data.get("request_id")
            event["request_id"] = str(request_id) if request_id else None
            event["user_text"] = text
            event["has_image"] = image is not None
            # Unified chat: every client sees every turn (the orb speaks a reply to a
            # terminal message; the terminal shows a reply to an orb screenshot).
            await self._broadcast(event)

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
        event = self._event(result, "proactive")
        await self._broadcast(event)
        return web.json_response(event)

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
        if self._busy.locked() or self._hovered:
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
                print(f"orb server: proactive turn failed ({_short_error(exc)})", file=sys.stderr)
                return None
        event = self._event(result, "proactive")
        await self._broadcast(event)
        return event

    async def _scheduler_loop(self) -> None:
        interval = max(1.0, self.config.idle.scheduler_interval_s)
        while True:
            await asyncio.sleep(interval)
            try:
                await self.scheduler_tick()
            except Exception as exc:  # noqa: BLE001 - the loop must survive anything
                print(f"orb server: scheduler error ({_short_error(exc)})", file=sys.stderr)

    # ---------------------------------------------------------- screenshots

    async def request_screenshot(self) -> tuple[bytes, str] | None:
        """Ask a connected renderer for a screenshot (screen check-in opt-in only)."""
        if not self.config.idle.screen_checkin:
            return None
        sockets = [ws for ws in self._sockets if not ws.closed and ws not in self._terminal_sockets]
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


PARENT_PIPE_POLL_S = 1.0


def parent_pipe_closed(stream: Any) -> bool:
    """True once the write end of ``stream`` (a pipe) is gone. Never blocks.

    It must not leave a read pending: on Windows a thread blocked in a synchronous
    ``ReadFile`` on stdin also blocks every ``CreateProcess`` that inherits the std
    handles, so any ``subprocess`` call in the server (the embedding model's import
    starts one) hung forever and orb chats never reached the model.
    """
    fd = stream.fileno()
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        import msvcrt

        handle = msvcrt.get_osfhandle(fd)
        available = wintypes.DWORD(0)
        ok = ctypes.windll.kernel32.PeekNamedPipe(  # type: ignore[attr-defined]
            wintypes.HANDLE(handle), None, 0, None, ctypes.byref(available), None
        )
        if not ok:
            return True  # ERROR_BROKEN_PIPE: the launcher (terminal) is gone
        if available.value:
            os.read(fd, available.value)  # data is already there, so this does not block
        return False
    import select

    readable, _w, _x = select.select([fd], [], [], 0)
    return bool(readable) and os.read(fd, 4096) == b""


def watch_parent_pipe(
    stream: Any,
    on_eof: Callable[[], None],
    *,
    closed: Callable[[Any], bool] = parent_pipe_closed,
    poll_s: float = PARENT_PIPE_POLL_S,
) -> threading.Thread:
    """Call ``on_eof`` (from a daemon thread) once ``stream`` is closed by the other side.

    The launcher gives the server a stdin pipe it never writes to. If the terminal dies,
    the OS closes the write end and the server shuts down. The thread polls with
    ``closed`` instead of blocking in ``read`` (see ``parent_pipe_closed``).
    """

    def run() -> None:
        while True:
            try:
                if closed(stream):
                    break
            except (OSError, ValueError):
                break
            time.sleep(poll_s)
        on_eof()

    thread = threading.Thread(target=run, name="orb-parent-pipe", daemon=True)
    thread.start()
    return thread


# ------------------------------------------------------------------- main


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m core.orb_server")
    parser.add_argument("--port", type=int, default=None, help="default: [companion] port; 0 = ephemeral")
    parser.add_argument("--fake", action="store_true", help="FakeBrain + FakeTTS, no model/TTS calls")
    parser.add_argument("--parent-pipe", action="store_true", help="exit when stdin closes (launcher's pipe)")
    parser.add_argument("--config", default="config.toml", help="config.toml to read (and write [orb] to)")
    return parser.parse_args(argv)


async def _serve(args: argparse.Namespace) -> None:  # pragma: no cover - exercised via subprocess test
    from core.config import load_config
    from core.idle import IdleController
    from core.quota import QuotaGuard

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

    server = OrbServer(
        config, brain, tts, seed_source=seed, idle=idle, quota=QuotaGuard(config), config_path=args.config
    )
    port = await server.start(args.port)
    if args.parent_pipe:
        loop = asyncio.get_running_loop()
        watch_parent_pipe(sys.stdin.buffer, lambda: loop.call_soon_threadsafe(server.orphaned.set))
    print(f"orb server listening on http://{HOST}:{port} ({'fake' if args.fake else 'live'})", file=sys.stderr)
    print(ready_line(port, server.token), flush=True)
    try:
        await server.orphaned.wait()
        print("orb server: no client / parent gone, shutting down", file=sys.stderr)
    finally:
        await server.stop()
        for close in closers:
            result = close()
            if asyncio.iscoroutine(result):
                await result


if __name__ == "__main__":  # pragma: no cover
    try:
        asyncio.run(_serve(_parse_args()))
    except KeyboardInterrupt:
        sys.exit(0)
