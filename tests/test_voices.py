"""Which voice says a reply. Offline."""

from __future__ import annotations

from typing import Any

import aiohttp
import pytest

from core.brain import TONES, BrainResult, parse_and_validate
from core.companion_service import CompanionService
from core.config import AppConfig, TTSSection
from core.fakes import FakeBrain, FakeTTS
from core.tts import FishTTS


@pytest.mark.parametrize("raw, tone", [
    *((name, name) for name in TONES), (" Angry ", "angry"), ("furious", None), ("", None), (None, None), (3, None),
])
def test_tone_is_one_of_the_list_or_nothing(raw: Any, tone: str | None) -> None:
    assert parse_and_validate({"reply": "hi", "tone": raw}).tone == tone


def test_a_reply_without_a_tone_is_fine() -> None:
    assert parse_and_validate({"reply": "hi"}).tone is None


class Brain(FakeBrain):
    def __init__(self, **result: Any) -> None:
        super().__init__()
        self.extra = result

    def _result(self, reply: str, source: str) -> BrainResult:
        result = super()._result(reply, source)
        for name, value in self.extra.items():
            setattr(result, name, value)
        return result


async def voice_used(config: AppConfig, **result: Any) -> str | None:
    tts = FakeTTS()
    server = CompanionService(config, Brain(**result), tts)
    base = f"http://127.0.0.1:{await server.start(port=0, background=False)}"
    try:
        async with aiohttp.ClientSession(headers={"Authorization": f"Bearer {server.token}"}) as s:
            async with s.post(f"{base}/proactive/test") as r:
                reply_id = (await r.json())["id"]
            async with s.get(f"{base}/tts/{reply_id}") as r:
                assert r.status == 200
    finally:
        await server.stop()
    return tts.voices[0]


async def test_the_tone_picks_the_voice_and_everything_else_falls_back() -> None:
    config = AppConfig(tts=TTSSection(voice_id="usual", voices={"angry": "v-angry", "sleepy": ""}))
    assert await voice_used(config, tone="angry") == "v-angry"
    assert await voice_used(config, tone="cheerful") is None  # not in the map
    assert await voice_used(config, tone="sleepy") is None  # empty
    assert await voice_used(config) is None  # no tone
    assert await voice_used(AppConfig(), tone="angry") is None  # no map


def test_the_voice_in_the_request() -> None:
    tts = FishTTS(AppConfig(tts=TTSSection(voice_id="usual")))
    assert tts._body("x", "other")["reference_id"] == "other"  # noqa: SLF001
    assert tts._body("x")["reference_id"] == "usual"  # noqa: SLF001
    assert "reference_id" not in FishTTS(AppConfig())._body("x")  # noqa: SLF001


async def test_a_character_voice_wins_over_the_tone() -> None:
    config = AppConfig(tts=TTSSection(voices={"angry": "v-angry"}))
    assert await voice_used(config, tone="angry", voice_id="v-ana") == "v-ana"
