"""Offline stand-ins for the companion service: a canned brain and a fake TTS (no network)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

from core.brain import BrainResult


class FakeBrain:
    """Echoes the user's text back as a BrainResult; never calls a model."""

    def __init__(self, delay_s: float = 0.0) -> None:
        self.delay_s = delay_s
        self.calls: list[tuple[str, str, Any]] = []
        self.chat_kwargs: list[dict[str, Any]] = []  # chat_id / input_source per companion_turn
        self.reply_tos: list[dict[str, Any] | None] = []  # reply_to per companion_turn
        self.speakers: list[dict[str, Any] | None] = []  # speaker per companion_turn
        self.channel_ids: list[int | None] = []  # channel_id per companion_turn
        self.typed: list[str | None] = []  # typed per companion_turn
        self.reactions: list[tuple[str, str | None, dict[str, Any] | None]] = []  # per note_reaction

    def _result(self, reply: str, source: str) -> BrainResult:
        return BrainResult(
            reply=reply,
            mood_delta={"energy": 0.0, "mischief": 0.0},
            new_memory=None,
            source=source,
            mood={"energy": 0.5, "mischief": 0.5},
        )

    async def note_reaction(self, text: str, chat_id: str | None = None, speaker: dict[str, Any] | None = None) -> None:
        self.reactions.append((text, chat_id, speaker))

    async def companion_turn(
        self,
        user_text: str,
        chat_id: str | None = None,
        image: Any = None,
        input_source: str = "terminal",
        reply_to: dict[str, Any] | None = None,
        speaker: dict[str, Any] | None = None,
        channel_id: int | None = None,
        typed: str | None = None,
    ) -> BrainResult:
        self.typed.append(typed)
        self.channel_ids.append(channel_id)
        self.calls.append(("chat", user_text, image))
        self.chat_kwargs.append({"chat_id": chat_id, "input_source": input_source})
        self.reply_tos.append(reply_to)
        self.speakers.append(speaker)
        if self.delay_s:
            await asyncio.sleep(self.delay_s)
        return self._result(f"you said: {user_text}", "chat")

    async def record_turns(self, chat: str, turns: Any, speaker: dict[str, Any]) -> int | None:
        self.calls.append(("record", chat, turns))
        self.speakers.append(speaker)
        return len(turns)

    def forget_chat(self, chat_id: str) -> None:
        self.calls.append(("forget", chat_id, None))

    async def roleplay_title(self, scenario: str) -> str:
        self.calls.append(("title", scenario, None))
        return "A Fake Title"

    async def proactive_turn(self, seed_text: str, chat_id: str | None = None, image: Any = None) -> BrainResult:
        self.calls.append(("proactive", seed_text, image))
        return self._result("psst, still there?", "proactive")


class FakeTTS:
    """Returns fixed fake MP3 bytes, optionally after waiting on ``gate``; records cancellation.

    ``stream`` yields the first ``BEFORE_GATE`` bytes before it waits if ``early`` is set. ``error`` is raised after the gate.
    """

    AUDIO = b"ID3fake-mp3-bytes"
    BEFORE_GATE = 3

    def __init__(
        self, gate: asyncio.Event | None = None, *, early: bool = False, error: Exception | None = None
    ) -> None:
        self.gate = gate
        self.early = early
        self.error = error
        self.started = asyncio.Event()
        self.cancelled = False
        self.texts: list[str] = []
        self.voices: list[str | None] = []  # voice_id per text

    async def synthesize(self, text: str, voice_id: str | None = None) -> bytes:
        return b"".join([chunk async for chunk in self.stream(text, voice_id)])

    async def stream(self, text: str, voice_id: str | None = None) -> AsyncIterator[bytes]:
        self.texts.append(text)
        self.voices.append(voice_id)
        self.started.set()
        rest = self.AUDIO
        if self.early:
            yield rest[:self.BEFORE_GATE]
            rest = rest[self.BEFORE_GATE:]
        try:
            if self.gate is not None:
                await self.gate.wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        if self.error is not None:
            raise self.error
        yield rest
