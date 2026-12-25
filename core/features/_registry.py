"""Plug-in features of the companion service.

A feature is a module in ``core/features/`` whose name is in ``FEATURES``. It has one entry point::

    def setup(ctx: FeatureContext) -> Any      # the feature: an object with any of the hooks below

    async def tick(self, now: datetime) -> None    # optional: called on every scheduler step
    def routes(self) -> list[Route]                # optional: HTTP endpoints of the service
    def close(self) -> None                        # optional: called when the service stops

``tick`` gets the local time (timezone-aware), about every ``[idle] scheduler_interval_s`` seconds. It decides by
itself whether anything is due, and must not block the event loop. What it raises is logged, nothing more. The next steps and the
backups wait for it, so it is cancelled after ``TICK_TIMEOUT_S``.

A route is ``Route(method, path, handler)``, a plain tuple with an optional fourth field. The service checks the
token before the handler runs, as for its own endpoints; ``public=True`` is for static files without any data
in them. The clients read a status other than 200 as "service unavailable" (404 as None), so an error that the
user should hear about is ``200 {"error": "<code>"}``.

Everything a feature needs comes from the context. It never reads the working directory's ``memory/`` or
``config.toml`` by itself, so tests can run it in a temporary folder.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from importlib import import_module
from pathlib import Path
import sys
from typing import Any, NamedTuple

from aiohttp import web

from core.config import AppConfig

FEATURES: list[str] = ["diary", "web_search", "doc_rag", "brain_ui", "reflection", "consolidation", "guest_summary", "episodes", "tts_say", "daily_brief", "settings_api", "memory_list", "backups_view"]

# In this order: what the reflection adds to the facts is tidied by the consolidation of the same night.

TICK_TIMEOUT_S = 900.0  # the nightly passes make several model calls, but one that never answers must not stop all the rest

Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


class Route(NamedTuple):
    method: str  # "GET" | "POST"
    path: str  # aiohttp syntax, e.g. "/diary/{day}"
    handler: Handler
    public: bool = False  # True: no token needed


def _local_now() -> datetime:
    return datetime.now().astimezone()


def _no_embedder(_text: str) -> Sequence[float]:
    raise RuntimeError("no embedding model")


@dataclass(slots=True)
class FeatureContext:
    config: AppConfig
    model: Any  # GeminiProvider: generate_json(...), generate_text(...)
    history: Any  # core.history.ChatHistory
    memory: Any = None  # core.memory.MemoryStore, or None. Its database belongs to the event loop's thread.
    embed: Callable[[str], Sequence[float]] = _no_embedder  # text -> vector. Slow: call it in asyncio.to_thread
    memory_dir: Path = field(default_factory=lambda: Path("memory"))
    logs_dir: Path = field(default_factory=lambda: Path("logs"))
    config_path: Path | None = None  # the config.toml that ``config`` came from; None = settings cannot be saved
    quota: Any = None  # core.quota.QuotaGuard: can_proactive() before a model call that nobody asked for
    clock: Callable[[], datetime] = _local_now  # timezone-aware local time
    tts: Any = None  # core.tts.FishTTS: await synthesize(text) -> MP3 bytes; raises TTSError and its subclasses
    # Both are set once the service exists, after ``setup``: read them when they are needed, not before.
    # ``listening()``: is the Discord bot connected? ``await announce(text, input_source, chat_id)`` posts a message that no
    # turn made, and adds it to the history of that chat (id or title); False if nobody was there to get it.
    listening: Callable[[], bool] = lambda: False
    announce: Callable[[str, str, str], Awaitable[bool]] | None = None


def load_features(ctx: FeatureContext, names: Sequence[str] | None = None) -> list[Any]:
    """Set up every feature. One that fails is logged and left out: the service must start without it."""
    loaded: list[Any] = []
    for name in FEATURES if names is None else names:
        try:
            loaded.append(import_module(f"core.features.{name}").setup(ctx))
        except Exception as exc:  # noqa: BLE001
            print(f"companion service: feature {name} not loaded ({type(exc).__name__}: {exc})", file=sys.stderr)
    return loaded


async def tick_features(features: Sequence[Any], now: datetime) -> None:
    for feature in features:
        tick = getattr(feature, "tick", None)
        if tick is None:
            continue
        try:
            async with asyncio.timeout(TICK_TIMEOUT_S):
                await tick(now)
        except Exception as exc:  # noqa: BLE001 - one feature must not stop the others, or the scheduler
            print(f"companion service: {type(feature).__name__} tick failed ({type(exc).__name__})", file=sys.stderr)


def close_features(features: Sequence[Any]) -> None:
    for feature in features:
        close = getattr(feature, "close", None)
        if close is None:
            continue
        try:
            close()
        except Exception as exc:  # noqa: BLE001 - the service is stopping, and the others must close too
            print(f"companion service: {type(feature).__name__} close failed ({type(exc).__name__})", file=sys.stderr)


def feature_routes(features: Sequence[Any]) -> list[Route]:
    return [Route(*route) for feature in features if hasattr(feature, "routes") for route in feature.routes()]
