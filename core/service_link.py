"""Find and join the running companion service (used by the terminal and the Discord bot).

The service picks a new random token at every start and publishes ``{"port", "token", "pid"}``
in ``<memory_dir>/service.json`` (gitignored, this user's files only). Clients read the file
again on every connect, so a restarted service is found without configuration. A file left
behind by a killed service is harmless: ``GET /health`` or the WebSocket handshake fails.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
import os
from pathlib import Path
from typing import Any

from core.config import AppConfig

SERVICE_FILE_NAME = "service.json"
HEALTH_TIMEOUT_S = 1.0


@dataclass(frozen=True, slots=True)
class ServiceInfo:
    port: int
    token: str
    host: str = "127.0.0.1"

    def __repr__(self) -> str:  # never let the token reach a log or a traceback
        return f"ServiceInfo(host={self.host!r}, port={self.port}, token=***)"

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    @property
    def auth(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}


def service_file(config: AppConfig) -> Path:
    return Path(config.paths.memory_dir) / SERVICE_FILE_NAME


def write_service_file(path: Path, port: int, token: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps({"port": port, "token": token, "pid": os.getpid()}), encoding="utf-8")
    os.replace(tmp, path)


def read_service_file(path: Path, host: str = "127.0.0.1") -> ServiceInfo | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        port, token = int(data["port"]), data["token"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return ServiceInfo(port=port, token=token, host=host) if isinstance(token, str) and token else None


def remove_service_file(path: Path, token: str) -> None:
    """Delete the file only if it still describes the service that owns ``token``."""
    info = read_service_file(path)
    if info is not None and info.token == token:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


async def find_service(config: AppConfig, *, timeout_s: float = HEALTH_TIMEOUT_S) -> ServiceInfo | None:
    """The running service, if its file exists and ``GET /health`` answers within ``timeout_s``."""
    import aiohttp

    info = read_service_file(service_file(config), config.service.host)
    if info is None:
        return None
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout_s)) as http:
            async with http.get(f"{info.base_url}/health") as response:
                data = await response.json()
                healthy = response.status == 200 and isinstance(data, dict) and data.get("ok") is True
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError):
        return None
    return info if healthy else None


@dataclass(slots=True)
class AttachedService:
    """A terminal attached to a running service: where it is, plus the open ``OrbLink``."""

    info: ServiceInfo
    link: Any


async def attach_terminal(config: AppConfig) -> AttachedService | None:
    """Join the running service as ``?client=terminal``; None if there is none to join."""
    from core.orb_launcher import open_orb_link

    info = await find_service(config)
    if info is None:
        return None
    try:
        link = await open_orb_link(info.port, info.token)
    except Exception:  # noqa: BLE001 - e.g. 401 from a stale file: stay in local mode
        return None
    return AttachedService(info=info, link=link)
