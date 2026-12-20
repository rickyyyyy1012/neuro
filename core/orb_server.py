"""Local companion service (aiohttp), bound to 127.0.0.1 only.

Endpoints (``token`` = random per-start secret, passed as ``?token=`` or
``Authorization: Bearer <token>``):

- ``GET  /health``                    -> ``{"ok": true}`` (no token)
- ``GET  /ws?token=...``              -> WebSocket. In: ``{"type": "chat", "text", "image_b64"?, "image_mime"?}``.
                                         Out: ``{"type": "reply", "id", "reply", "emotion", "sfx", "mood", "source"}``
                                         or ``{"type": "error", "error"}``. Bad token -> 401 before upgrade.
- ``GET  /tts/{id}?token=...``        -> ``audio/mpeg`` for a reply id; 404 if unknown.
- ``POST /proactive/test?token=...``  -> runs one proactive turn, broadcasts it, returns it.

Run for real with ``python -m core.orb_server``: prints one JSON line
``{"event": "ready", "host", "port", "token"}`` to stdout for the Phase 2 shell.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
from collections import OrderedDict
import hmac
import json
import secrets
import sys
from typing import Any, Protocol
import uuid

from aiohttp import WSMsgType, web

from core.config import AppConfig

HOST = "127.0.0.1"
MAX_REPLIES = 64
MAX_IMAGE_BYTES = 6 * 1024 * 1024
ALLOWED_IMAGE_MIME = {"image/png", "image/jpeg", "image/webp"}
DISCONNECT_POLL_S = 0.05
DEFAULT_PROACTIVE_SEED = "Say hi and check in briefly."


class Brain(Protocol):
    async def companion_turn(self, user_text: str, chat_id: str | None = None, image: Any = None) -> Any: ...
    async def proactive_turn(self, seed_text: str, chat_id: str | None = None) -> Any: ...


class TTS(Protocol):
    async def synthesize(self, text: str) -> bytes: ...


def _short_error(exc: BaseException) -> str:
    return type(exc).__name__


class OrbServer:
    def __init__(
        self,
        config: AppConfig,
        brain: Brain,
        tts: TTS,
        *,
        token: str | None = None,
        seed_source: Any | None = None,
    ) -> None:
        self.config = config
        self.brain = brain
        self.tts = tts
        self.token = token or secrets.token_urlsafe(32)
        self.seed_source = seed_source  # callable () -> str, e.g. idle seed picker
        self._busy = asyncio.Lock()
        self._replies: OrderedDict[str, str] = OrderedDict()
        self._audio: OrderedDict[str, bytes] = OrderedDict()
        self._sockets: set[web.WebSocketResponse] = set()
        self._runner: web.AppRunner | None = None
        self.port: int | None = None

    # ---------------------------------------------------------------- app

    def make_app(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/health", self.health)
        app.router.add_get("/ws", self.ws)
        app.router.add_get("/tts/{id}", self.tts_audio)
        app.router.add_post("/proactive/test", self.proactive_test)
        return app

    async def start(self, port: int | None = None) -> int:
        """Bind to 127.0.0.1 (port 0 = ephemeral) and return the bound port."""
        self._runner = web.AppRunner(self.make_app())
        await self._runner.setup()
        site = web.TCPSite(self._runner, HOST, self.config.companion.port if port is None else port)
        await site.start()
        server = site._server  # noqa: SLF001
        self.port = server.sockets[0].getsockname()[1] if server and server.sockets else port
        return int(self.port or 0)

    async def stop(self) -> None:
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

    def _event(self, result: Any) -> dict[str, Any]:
        reply_id = self._remember(result.reply)
        return {
            "type": "reply",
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
                await ws.send_json(event)

    # ------------------------------------------------------------ handlers

    async def health(self, request: web.Request) -> web.Response:
        return web.json_response({"ok": True})

    async def ws(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        ws = web.WebSocketResponse(max_msg_size=MAX_IMAGE_BYTES * 2)
        await ws.prepare(request)
        self._sockets.add(ws)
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
                if not isinstance(data, dict) or data.get("type") != "chat":
                    await ws.send_json({"type": "error", "error": "unknown_type"})
                    continue
                if self._busy.locked():
                    await ws.send_json({"type": "error", "error": "busy"})
                    continue
                task = asyncio.create_task(self._handle_chat(ws, data))
                tasks.add(task)
                task.add_done_callback(tasks.discard)
                await asyncio.sleep(0)  # let the task take the lock before the next message
        finally:
            self._sockets.discard(ws)
        return ws

    async def _handle_chat(self, ws: web.WebSocketResponse, data: dict[str, Any]) -> None:
        async with self._busy:
            try:
                image = self._decode_image(data)
            except ValueError as exc:
                await ws.send_json({"type": "error", "error": str(exc)})
                return
            try:
                result = await self.brain.companion_turn(
                    str(data.get("text") or ""), chat_id=data.get("chat_id"), image=image
                )
            except Exception as exc:  # noqa: BLE001
                if not ws.closed:
                    await ws.send_json({"type": "error", "error": _short_error(exc)})
                return
            if not ws.closed:
                await ws.send_json(self._event(result))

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
        event = self._event(result)
        await self._broadcast(event)
        return web.json_response(event)


# ------------------------------------------------------------------- main


async def _serve() -> None:  # pragma: no cover - real wiring, not exercised by tests
    from core.brain import CompanionBrain
    from core.config import load_config
    from core.history import ChatHistory
    from core.idle import IdleController
    from core.memory import MemoryStore
    from core.tts import FishTTS
    from providers.gemini import GeminiProvider

    config = load_config()
    memory = MemoryStore(config)
    brain = CompanionBrain(config, GeminiProvider(config), ChatHistory(), memory)
    tts = FishTTS(config)
    idle = IdleController(config)

    def seed() -> str:
        candidates = idle.available_seeds()
        return idle.rng.choice(candidates).text if candidates else DEFAULT_PROACTIVE_SEED

    server = OrbServer(config, brain, tts, seed_source=seed)
    port = await server.start()
    print(json.dumps({"event": "ready", "host": HOST, "port": port, "token": server.token}), flush=True)
    try:
        await asyncio.Event().wait()
    finally:
        await server.stop()
        await tts.close()
        memory.close()


if __name__ == "__main__":  # pragma: no cover
    try:
        asyncio.run(_serve())
    except KeyboardInterrupt:
        sys.exit(0)
