"""The bot's connection to the companion service: ``/ws?client=discord`` plus a few GETs.

Mirrors ``core.orb_launcher.OrbLink``, with image attachments and automatic reconnect. The
service file is read again on every attempt because a restarted service has a new token.
Only exception type names are logged: aiohttp's messages can contain request URLs.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Awaitable, Callable
import logging
from typing import Any
import uuid

import aiohttp

from core.config import AppConfig
from core.service_link import ServiceInfo, find_service

log = logging.getLogger("discord_bot.service")

BACKOFF_BASE_S = 1.0
BACKOFF_MAX_S = 10.0
REQUEST_TIMEOUT_S = 10.0
MAX_MSG_BYTES = 16 * 1024 * 1024

OnEvent = Callable[[dict[str, Any]], Awaitable[None]]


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
                f"{info.base_url}/ws", params={"client": "discord"}, headers=info.auth, max_msg_size=MAX_MSG_BYTES
            )
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
            raise ServiceUnavailable(type(exc).__name__) from None
        self._info = info

    async def run(self, on_event: OnEvent) -> None:
        """Deliver events in order, reconnecting forever. Call ``connect()`` first."""
        attempt = 0
        while True:
            if self.connected:
                attempt = 0
                await self._read(on_event)
                log.warning("lost the companion service, reconnecting")
            delay = backoff_delay(attempt)
            attempt += 1
            await self._sleep(delay)
            try:
                await self.connect()
            except ServiceUnavailable as exc:
                log.info("companion service not reachable (%s), retrying", exc)
            else:
                log.info("reconnected to the companion service")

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
        source: str = "discord",
    ) -> str | None:
        """Send one chat turn; returns its request id, or None if the service is not connected."""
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
        if not self.connected:
            return None
        try:
            await self._ws.send_json(payload)  # type: ignore[union-attr]
        except (ConnectionError, RuntimeError):
            return None
        return request_id

    async def get_json(self, path: str) -> Any:
        """GET a service endpoint; None on 404. Raises ``ServiceUnavailable`` on any other failure."""
        if self._http is None or self._info is None:
            raise ServiceUnavailable("not connected")
        timeout = aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_S)
        try:
            async with self._http.get(self._info.base_url + path, headers=self._info.auth, timeout=timeout) as r:
                if r.status == 404:
                    return None
                if r.status != 200:
                    raise ServiceUnavailable(f"HTTP {r.status}")
                return await r.json()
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
