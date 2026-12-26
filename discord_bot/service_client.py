"""The bot's connection to the companion service: ``/ws?client=discord`` plus a few HTTP requests.

Mirrors ``core.service_link.TerminalLink``, with image attachments and automatic reconnect. The
service file is read again on every attempt because a restarted service has a new token.
Only exception type names are logged: aiohttp's messages can contain request URLs.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import AsyncIterator, Awaitable, Callable
import logging
from typing import Any
import uuid

import aiohttp

from core.config import AppConfig
from core.service_link import ServiceInfo, find_service

log = logging.getLogger("discord_bot.service")

BOT_PROCESS = uuid.uuid4().hex  # tells the service whether a bot that comes back is the same one, or was started anew
BACKOFF_BASE_S = 1.0
BACKOFF_MAX_S = 10.0
REQUEST_TIMEOUT_S = 10.0
POST_TIMEOUT_S = 30.0  # /rp/start may wait for a title from the model (at most 20 s)
AUDIO_TIMEOUT_S = 45.0  # the service synthesizes on demand, with one retry
MAX_MSG_BYTES = 16 * 1024 * 1024

OnEvent = Callable[[dict[str, Any]], Awaitable[None]]
OnConnect = Callable[[], Awaitable[None]]


class ServiceUnavailable(ConnectionError):
    """No companion service is reachable."""


def backoff_delay(attempt: int) -> float:
    """1, 2, 4, 8, then 10 seconds (``attempt`` counts from 0)."""
    return min(BACKOFF_MAX_S, BACKOFF_BASE_S * 2 ** min(attempt, 10))


class ServiceClient:
    def __init__(
        self,
        config: AppConfig,
        *,
        find: Callable[[AppConfig], Awaitable[ServiceInfo | None]] = find_service,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    ) -> None:
        self.config = config
        self._find = find
        self._sleep = sleep
        self._http: aiohttp.ClientSession | None = None
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._info: ServiceInfo | None = None

    @property
    def connected(self) -> bool:
        return self._ws is not None and not self._ws.closed

    async def connect(self) -> None:
        """Open the WebSocket once. Raises ``ServiceUnavailable`` if that is not possible."""
        info = await self._find(self.config)
        if info is None:
            raise ServiceUnavailable("companion service is not running")
        if self._http is None:
            self._http = aiohttp.ClientSession()
        try:
            self._ws = await self._http.ws_connect(
                f"{info.base_url}/ws", params={"client": "discord", "bot": BOT_PROCESS}, headers=info.auth, max_msg_size=MAX_MSG_BYTES
            )
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
            raise ServiceUnavailable(type(exc).__name__) from None
        self._info = info

    async def run(
        self,
        on_event: OnEvent,
        on_reconnect: OnConnect | None = None,
        on_disconnect: Callable[[], None] | None = None,
    ) -> None:
        """Deliver events in order, and connect as often as needed, forever."""
        attempt = 0
        while True:
            if self.connected:
                attempt = 0
                await self._read(on_event)
                log.warning("lost the companion service, reconnecting")
                if on_disconnect is not None:
                    on_disconnect()
            delay = backoff_delay(attempt)
            attempt += 1
            await self._sleep(delay)
            try:
                await self.connect()
            except ServiceUnavailable as exc:
                if attempt == 1:  # said once: it can take hours
                    log.info("companion service not reachable (%s), trying until it is", exc)
            else:
                log.info("connected to the companion service")
                if on_reconnect is not None:
                    await on_reconnect()

    async def _read(self, on_event: OnEvent) -> None:
        assert self._ws is not None
        async for msg in self._ws:
            if msg.type != aiohttp.WSMsgType.TEXT:
                continue
            try:
                event = msg.json()
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            try:
                await on_event(event)
            except Exception as exc:  # noqa: BLE001 - one bad event must not end the bridge
                log.error("could not handle a %s event (%s)", event.get("type"), type(exc).__name__)

    async def send_chat(
        self,
        text: str,
        *,
        chat_id: str,
        image: tuple[bytes, str] | None = None,
        request_id: str | None = None,
        reply_to: dict[str, Any] | None = None,
        speaker: dict[str, Any] | None = None,
        source: str = "discord",
        channel_id: int | None = None,
        typed: str | None = None,
    ) -> str | None:
        """Send one chat turn; returns its request id, or None if the service is not connected.

        ``typed`` is the part of ``text`` in the user's own words, without files and forwarded messages; None: all of it.
        """
        request_id = request_id or uuid.uuid4().hex
        payload: dict[str, Any] = {
            "type": "chat",
            "text": text,
            "chat_id": chat_id,
            "source": source,
            "request_id": request_id,
        }
        if image is not None:
            payload["image_b64"] = base64.b64encode(image[0]).decode("ascii")
            payload["image_mime"] = image[1]
        if reply_to is not None:
            payload["reply_to"] = reply_to
        if speaker is not None:
            payload["speaker"] = speaker
        if channel_id is not None:
            payload["channel_id"] = channel_id
        if typed is not None:
            payload["typed"] = typed
        return request_id if await self._send(payload) else None

    async def send_voice_state(self, in_voice: bool, muted: bool, channel_id: int | None) -> bool:
        """Tell the service whether the bot is in a call; False if it could not be told."""
        return await self._send(
            {"type": "voice_state", "in_voice": in_voice, "muted": muted, "channel_id": channel_id}
        )

    async def _send(self, payload: dict[str, Any]) -> bool:
        if not self.connected:
            return False
        try:
            await self._ws.send_json(payload)  # type: ignore[union-attr]
        except (ConnectionError, RuntimeError):
            return False
        return True

    async def get_json(self, path: str) -> Any:
        """GET a service endpoint; None on 404. Raises ``ServiceUnavailable`` on any other failure."""
        return await self._request("GET", path, REQUEST_TIMEOUT_S, lambda response: response.json())

    async def post_json(self, path: str, body: dict[str, Any], timeout_s: float | None = None) -> Any:
        """POST to a service endpoint; the results are as for ``get_json``."""
        return await self._request("POST", path, timeout_s or POST_TIMEOUT_S, lambda response: response.json(), body)

    async def stream_audio(self, reply_id: str) -> AsyncIterator[bytes]:
        """A reply's TTS audio (MP3) while it is being made. Nothing if the service no longer knows the reply.

        Raises ``ServiceUnavailable``, also in the middle. Close it (``aclose``) to give up: the service then stops too.
        """
        if self._http is None or self._info is None:
            raise ServiceUnavailable("not connected")
        timeout = aiohttp.ClientTimeout(total=AUDIO_TIMEOUT_S)  # the service makes it faster than it is played
        try:
            async with self._http.get(
                f"{self._info.base_url}/tts/{reply_id}", headers=self._info.auth, timeout=timeout
            ) as r:
                if r.status == 404:
                    return
                if r.status != 200:
                    raise ServiceUnavailable(f"HTTP {r.status}")
                async for chunk in r.content.iter_any():
                    yield chunk
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
            if isinstance(exc, ServiceUnavailable):
                raise
            raise ServiceUnavailable(type(exc).__name__) from None

    async def post_for_audio(self, path: str, body: dict[str, Any]) -> tuple[bytes, str]:
        """POST to an endpoint that answers with audio: ``(audio, "")``, or ``(b"", message)`` if it was refused.

        The message is the ``message`` of the service's JSON error, meant for the user. Raises ``ServiceUnavailable`` if
        there is no such answer.
        """

        async def read(response: Any) -> tuple[bytes, str]:
            if response.status == 200:
                return await response.read(), ""
            data = await response.json()  # ValueError or ClientError if it is something else
            message = data.get("message") if isinstance(data, dict) else None
            if not message:
                raise ServiceUnavailable(f"HTTP {response.status}")
            return b"", str(message)

        return await self._request("POST", path, AUDIO_TIMEOUT_S, read, body, any_status=True)

    async def _request(
        self, method: str, path: str, timeout_s: float, read: Callable[[Any], Awaitable[Any]],
        body: dict[str, Any] | None = None, *, any_status: bool = False,
    ) -> Any:
        if self._http is None or self._info is None:
            raise ServiceUnavailable("not connected")
        timeout = aiohttp.ClientTimeout(total=timeout_s)
        try:
            async with self._http.request(
                method, self._info.base_url + path, headers=self._info.auth, timeout=timeout, json=body
            ) as r:
                if r.status == 404 and not any_status:
                    return None
                if r.status != 200 and not any_status:
                    raise ServiceUnavailable(f"HTTP {r.status}")
                return await read(r)
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError) as exc:
            if isinstance(exc, ServiceUnavailable):
                raise
            raise ServiceUnavailable(type(exc).__name__) from None

    async def close(self) -> None:
        if self._ws is not None:
            await self._ws.close()
        if self._http is not None:
            await self._http.close()
        self._ws = self._http = None
