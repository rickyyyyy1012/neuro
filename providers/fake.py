"""Offline fake provider for development, UI work, and tests."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence

from providers.base import LLMProvider, Message

DEFAULT_CHUNKS: tuple[str, ...] = (
    "Hello! ",
    "I am ",
    "running in ",
    "offline FakeProvider mode. ",
    "Streaming works, ",
    "no network calls were made, ",
    "and your UI is ready for Milestone 2.",
)


class FakeProvider(LLMProvider):
    """Deterministic streaming provider with zero network access."""

    name: str = "fake"

    def __init__(
        self,
        chunks: Sequence[str] | None = None,
        chunk_delay_seconds: float = 0.08,
    ) -> None:
        self._chunks: tuple[str, ...] = tuple(chunks) if chunks is not None else DEFAULT_CHUNKS
        self._chunk_delay_seconds = max(0.0, chunk_delay_seconds)

    async def stream_chat(
        self,
        messages: Sequence[Message],
        system: str,
    ) -> AsyncIterator[str]:
        del messages, system
        for chunk in self._chunks:
            if self._chunk_delay_seconds > 0:
                await asyncio.sleep(self._chunk_delay_seconds)
            yield chunk
