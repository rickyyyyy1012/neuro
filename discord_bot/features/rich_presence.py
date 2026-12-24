"""Neuro on the profile of whoever is logged in to the Discord app on this PC: "Training Neuro", with a few live numbers.

It talks to the Discord app through its local pipe, not to Discord's servers, and not as the bot. The bot only lends its application
id and its picture, so there is nothing to set up. Discord takes the status away by itself when the pipe closes, also after a crash.
Everybody who can see the profile sees it, so it has numbers only: never a text, a name or a topic from the memory.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import json
import logging
import os
import struct
import time
from typing import Any
import uuid

from core.config import AppConfig
from discord_bot.service_client import ServiceUnavailable

log = logging.getLogger("discord_bot.rich_presence")

PIPES = tuple(rf"\\.\pipe\discord-ipc-{number}" for number in range(10))  # Discord takes the first free one
UPDATE_S = 60.0  # Discord allows five updates in 20 s
TIMEOUT_S = 10.0
PICTURE_SIZE = 512
MAX_FRAME_BYTES = 1024 * 1024
HANDSHAKE, FRAME, CLOSE, PING, PONG = range(5)
PLAYING = 0
SHOW_DETAILS = 2  # the member list shows ``details`` instead of the application's name
TITLE = "Training Neuro"

Connect = Callable[[], Awaitable[tuple[Any, Any]]]


class PresenceError(ConnectionError):
    """The Discord app is not running, or does not want this."""


async def open_pipe() -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """The pipe of the Discord app. Only Windows' own event loop has pipes."""
    loop = asyncio.get_running_loop()
    connect = getattr(loop, "create_pipe_connection", None)
    if connect is None:
        raise PresenceError("no pipes here")
    for path in PIPES:
        reader = asyncio.StreamReader()
        protocol = asyncio.StreamReaderProtocol(reader)
        try:
            transport, _ = await connect(lambda protocol=protocol: protocol, path)
        except OSError:
            continue
        return reader, asyncio.StreamWriter(transport, protocol, reader, loop)
    raise PresenceError("Discord is not running")


class DiscordApp:
    """The connection to the Discord app. Every message is ``<opcode><length><JSON>``, both numbers little-endian."""

    def __init__(self, connect: Connect = open_pipe) -> None:
        self._connect = connect
        self._reader: Any = None
        self._writer: Any = None

    async def show(self, application_id: int, activity: dict[str, Any]) -> None:
        """Set the status, connecting first if needed. ``PresenceError`` if that fails; the next call then starts afresh."""
        try:
            async with asyncio.timeout(TIMEOUT_S):
                if self._writer is None:
                    self._reader, self._writer = await self._connect()
                    await self._send(HANDSHAKE, {"v": 1, "client_id": str(application_id)})
                    await self._receive()  # READY
                nonce = uuid.uuid4().hex
                await self._send(FRAME, {
                    "cmd": "SET_ACTIVITY", "args": {"pid": os.getpid(), "activity": activity}, "nonce": nonce,
                })
                while (answer := await self._receive()).get("nonce") != nonce:
                    pass
            if answer.get("evt") == "ERROR":
                raise PresenceError(f"refused, code {(answer.get('data') or {}).get('code')}")
        except (OSError, EOFError, ValueError) as exc:  # TimeoutError and PresenceError are OSErrors
            self.close()
            raise exc if isinstance(exc, PresenceError) else PresenceError(type(exc).__name__) from None
        except BaseException:  # cancelled halfway: the next answer would be the wrong one
            self.close()
            raise

    async def _send(self, opcode: int, body: dict[str, Any]) -> None:
        raw = json.dumps(body).encode()
        self._writer.write(struct.pack("<II", opcode, len(raw)) + raw)
        await self._writer.drain()

    async def _receive(self) -> dict[str, Any]:
        while True:
            opcode, length = struct.unpack("<II", await self._reader.readexactly(8))
            if length > MAX_FRAME_BYTES:
                raise PresenceError("a message that is too long")
            body = json.loads(await self._reader.readexactly(length) or b"{}")
            if not isinstance(body, dict):
                raise PresenceError("a message that is no object")
            if opcode == PING:
                await self._send(PONG, body)
            elif opcode == CLOSE:
                raise PresenceError(f"closed, code {body.get('code')}")
            else:
                return body

    def close(self) -> None:
        if self._writer is not None:
            self._writer.close()
        self._reader = self._writer = None


# ------------------------------------------------------------------- what it says


def _count(number: Any, one: str, many: str) -> str | None:
    if isinstance(number, bool) or not isinstance(number, int):
        return None
    return f"{number:,} {one if number == 1 else many}"


def _load(stats: dict[str, Any]) -> str | None:
    """How much of today's Gemini requests is used up."""
    used, limit = stats.get("requests_today"), stats.get("requests_limit")
    if not isinstance(used, int) or not isinstance(limit, int) or limit <= 0:
        return None
    return f"{min(100, round(100 * used / limit))}% load"


def _line(*parts: str | None) -> str:
    return " · ".join(part for part in parts if part)


def build_activity(stats: dict[str, Any], picture: str | None, started_at: int) -> dict[str, Any]:
    """``stats``: those of ``GET /brain/data``. What is missing is left out."""
    activity: dict[str, Any] = {
        "type": PLAYING, "status_display_type": SHOW_DETAILS, "details": TITLE, "timestamps": {"start": started_at},
    }
    state = _line(_count(stats.get("facts_total"), "memory", "memories"), _count(stats.get("relations"), "link", "links"), _load(stats))
    if state:
        activity["state"] = state
    if picture:
        hover = _line(_count(stats.get("turns_today"), "message today", "messages today"), _count(stats.get("topics"), "topic", "topics"))
        activity["assets"] = {"large_image": picture, "large_text": hover or "Neuro"}
    return activity


async def read_stats(service: Any) -> dict[str, Any]:
    """The numbers of the brain page; without that page those of the status, which has no links. Empty if the service is down."""
    try:
        data = await service.get_json("/brain/data")
        if isinstance(data, dict) and isinstance(data.get("stats"), dict):
            return data["stats"]
        status = await service.get_json("/status")
    except ServiceUnavailable:
        return {}
    if not isinstance(status, dict):
        return {}
    return {**(status.get("memory") or {}), **{key: status.get(key) for key in ("requests_today", "requests_limit")}}


def picture_of(user: Any) -> str | None:
    """The address of the bot's picture. Discord's own servers have it, and a new picture is used by itself."""
    if user is None:
        return None
    return str(user.display_avatar.with_static_format("png").with_size(PICTURE_SIZE).url)


class RichPresence:
    def __init__(self, bot: Any, app: DiscordApp | None = None, sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep) -> None:
        self.bot = bot
        self.app = app or DiscordApp()
        self._sleep = sleep
        self._started_at = int(time.time())
        self._last: str | None = None  # what the log says last, so that it is not said every minute

    async def run(self) -> None:
        try:
            while True:
                await self.update()
                await self._sleep(UPDATE_S)
        finally:
            self.app.close()

    async def update(self) -> None:
        application_id = self.bot.application_id
        if application_id is None:
            return
        activity = build_activity(await read_stats(self.bot.service), picture_of(self.bot.user), self._started_at)
        try:
            await self.app.show(application_id, activity)
        except PresenceError as exc:
            self._say(f"not shown ({exc})")
        else:
            self._say("shown")

    def _say(self, what: str) -> None:
        if what != self._last:
            log.info("rich presence: %s", what)
        self._last = what


def setup(bot: Any, get_config: Callable[[], AppConfig]) -> None:
    if get_config().rich_presence.enabled:
        bot.add_loop(RichPresence(bot).run)
