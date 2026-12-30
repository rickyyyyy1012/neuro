"""/say: the service's route with a fake TTS, and the bot's command. Offline."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
import types
from typing import Any

import aiohttp
import pytest

discord = pytest.importorskip("discord")

from core.companion_service import CompanionService  # noqa: E402
from core.config import AppConfig, TTSSaySection  # noqa: E402
from core.fakes import FakeBrain, FakeTTS  # noqa: E402
from core.features import tts_say as service_side  # noqa: E402
from core.features._registry import FeatureContext  # noqa: E402
from core.history import ChatHistory  # noqa: E402
from core.service_link import ServiceInfo  # noqa: E402
from core.tts import MissingTTSKeyError, TTSError, TTSRateLimited  # noqa: E402
from discord_bot.client import NeuroBot  # noqa: E402
from discord_bot.messages import SERVICE_DOWN  # noqa: E402
from discord_bot.command_log import REPLY_KEY  # noqa: E402
from discord_bot.config import DiscordConfig  # noqa: E402
from discord_bot.features import tts_attach as bot_side  # noqa: E402
from discord_bot.service_client import ServiceClient, ServiceUnavailable  # noqa: E402

CHANNEL_ID, OWNER_ID, GUEST_ID = 42, 7, 8
SECRET = "secret-from-an-exception"


# -------------------------------------------------- service


class BrokenTTS:
    def __init__(self, result: Any) -> None:
        self.result = result

    async def synthesize(self, _text: str, _voice_id: str | None = None) -> bytes:
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


@asynccontextmanager
async def _service(tmp_path: Path, tts: Any, max_chars: int = 20) -> AsyncIterator[tuple[ServiceInfo, Any]]:
    """A real service with the feature; yields its address and ``await post(**kw)`` -> (status, type, body)."""
    config = AppConfig(tts_say=TTSSaySection(max_chars=max_chars))
    history = ChatHistory(tmp_path / "history")
    feature = service_side.setup(FeatureContext(config, None, history, memory_dir=tmp_path, logs_dir=tmp_path, tts=tts))
    service = CompanionService(config, FakeBrain(), FakeTTS(), history=history, features=[feature])
    info = ServiceInfo(port=await service.start(0, background=False), token=service.token)
    try:
        async with aiohttp.ClientSession() as http:
            async def post(token: bool = True, **kw: Any) -> tuple[int, str, Any]:
                headers = info.auth if token else {}
                async with http.post(f"{info.base_url}/tts/say", headers=headers, **kw) as r:
                    is_json = r.content_type == "application/json"
                    return r.status, r.content_type, await r.json() if is_json else await r.read()

            yield info, post
    finally:
        await service.stop()


async def test_the_audio_of_a_text(tmp_path: Path) -> None:
    tts = FakeTTS()
    async with _service(tmp_path, tts) as (_info, post):
        assert await post(json={"text": "  Hello there 🎉 \n"}) == (200, "audio/mpeg", FakeTTS.AUDIO)
        assert (await post(json={"text": " " + "x" * 20 + " "}))[0] == 200  # exactly the limit
    assert tts.texts == ["Hello there 🎉", "x" * 20] and tts.voices == [None, None]


async def test_bad_texts_are_never_synthesized(tmp_path: Path) -> None:
    tts = FakeTTS()
    async with _service(tmp_path, tts) as (_info, post):
        for kw, code in (
            ({"json": {}}, "empty_text"), ({"json": {"text": " \n"}}, "empty_text"), ({"json": {"text": 5}}, "empty_text"),
            ({"json": ["hi"]}, "empty_text"), ({"data": b"not json"}, "empty_text"), ({"data": b"\xff"}, "empty_text"),
            ({"json": {"text": "🎉 👍🏽"}}, "nothing_to_say"), ({"json": {"text": "x" * 21}}, "text_too_long"),
        ):
            status, _type, body = await post(**kw)
            assert (status, body["error"]) == (400, code) and body["message"]
        assert "21" in body["message"] and "20" in body["message"]
    assert tts.texts == []


async def test_the_token_is_needed(tmp_path: Path) -> None:
    tts = FakeTTS()
    async with _service(tmp_path, tts) as (_info, post):
        assert (await post(token=False, json={"text": "hi"}))[0] == 401
    assert tts.texts == []


async def test_the_audio_of_replies_keeps_its_own_route(tmp_path: Path) -> None:
    async with _service(tmp_path, FakeTTS()) as (info, _post), aiohttp.ClientSession() as http:
        async with http.get(f"{info.base_url}/tts/say", headers=info.auth) as r:
            assert (r.status, await r.json()) == (404, {"error": "not_found"})  # GET /tts/{id}: no such reply


@pytest.mark.parametrize(("tts", "status", "code", "message"), [
    (BrokenTTS(TTSRateLimited(SECRET, status=429)), 503, "tts_rate_limited", service_side.RATE_LIMITED),
    (BrokenTTS(MissingTTSKeyError(SECRET)), 500, "tts_key_missing", service_side.NO_KEY),
    (BrokenTTS(TTSError(SECRET, status=500)), 502, "tts_failed", service_side.FAILED),
    (BrokenTTS(RuntimeError(SECRET)), 502, "tts_failed", service_side.FAILED),
    (BrokenTTS(b""), 502, "tts_failed", service_side.FAILED),
    (None, 503, "tts_unavailable", service_side.NO_TTS),
])
async def test_errors(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], tts: Any, status: int, code: str, message: str
) -> None:
    async with _service(tmp_path, tts) as (_info, post):
        assert await post(json={"text": "hi"}) == (status, "application/json", {"error": code, "message": message})
    assert SECRET not in "".join(capfd.readouterr())


async def test_the_bots_client_understands_the_route(tmp_path: Path) -> None:
    async with _service(tmp_path, FakeTTS()) as (info, _post):
        client = ServiceClient(AppConfig())
        client._http, client._info = aiohttp.ClientSession(), info
        try:
            assert await client.post_for_audio("/tts/say", {"text": "hi"}) == (FakeTTS.AUDIO, "")
            assert await client.post_for_audio("/tts/say", {"text": "🎉"}) == (b"", service_side.EMOJI_ONLY)
        finally:
            await client.close()


# -------------------------------------------------- command


class FakeService:
    def __init__(self, result: Any) -> None:
        self.result = result
        self.posts: list[tuple[str, Any]] = []

    async def post_for_audio(self, path: str, body: Any) -> tuple[bytes, str]:
        self.posts.append((path, body))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class FakeInteraction:
    def __init__(self, user_id: int, channel_id: int, upload_error: Exception | None) -> None:
        self.channel_id = channel_id
        self.user = types.SimpleNamespace(id=user_id)
        self.upload_error = upload_error
        self.sent: list[tuple[str, tuple[str, bytes] | None]] = []  # text, (file name, content)
        self.response = types.SimpleNamespace(send_message=self._send, defer=self._defer)
        self.followup = types.SimpleNamespace(send=self._send)
        self.extras: dict[str, Any] = {}

    async def _send(self, text: str, *, ephemeral: bool = False, file: Any = None, suppress_embeds: bool = False) -> None:
        if file is not None and self.upload_error is not None:
            raise self.upload_error
        self.sent.append((text, None if file is None else (file.filename, file.fp.read())))

    async def _defer(self, *, thinking: bool = False) -> None:
        pass


async def _say(
    text: str = "hi", result: Any = (b"ID3", ""), *, user_id: int = OWNER_ID, owner_id: int = OWNER_ID,
    channel_id: int = CHANNEL_ID, upload_error: Exception | None = None,
) -> tuple[Any, FakeService, FakeInteraction]:
    """Run ``/say``; returns the one answer, the service and the interaction."""
    service = FakeService(result)
    config = DiscordConfig(guild_id=1, chat_channel_id=CHANNEL_ID, owner_user_id=owner_id)
    bot = NeuroBot(config, service)  # type: ignore[arg-type]
    bot_side.setup(bot, AppConfig)
    interaction = FakeInteraction(user_id, channel_id, upload_error)
    await bot.tree.get_command("say").callback(interaction, text)  # type: ignore[union-attr, call-arg, arg-type]
    [answer] = interaction.sent
    return answer, service, interaction


async def test_the_owner_gets_a_file() -> None:
    text = "Hello\n  there " + "x" * 100
    answer, service, interaction = await _say(text)
    assert answer == ("🔊 Hello there " + "x" * 68, ("say.mp3", b"ID3"))
    assert service.posts == [("/tts/say", {"text": text})]
    assert interaction.extras[REPLY_KEY] == answer[0]  # for the command log


async def test_owner_only() -> None:
    for kw, text in (
        ({"user_id": GUEST_ID}, bot_side.OWNER_ONLY), ({"owner_id": 0}, bot_side.NO_OWNER),
        ({"owner_id": 0, "user_id": 0}, bot_side.NO_OWNER),
    ):
        answer, service, _interaction = await _say(**kw)
        assert answer == (text, None) and service.posts == []


async def test_mapped_channels_only() -> None:
    answer, service, _interaction = await _say(channel_id=43)
    assert answer == ("Use this in the companion channel.", None) and service.posts == []


async def test_a_refusal_is_text() -> None:
    answer, _service, _interaction = await _say(result=(b"", "That's too long."))
    assert answer == ("That's too long.", None)


async def test_the_service_is_down() -> None:
    answer, _service, _interaction = await _say(result=ServiceUnavailable("HTTP 500"))
    assert answer == (SERVICE_DOWN, None)


async def test_discord_refuses_the_file() -> None:
    error = discord.HTTPException(types.SimpleNamespace(status=413, reason="Too Large"), "too large")
    answer, _service, interaction = await _say(upload_error=error)
    assert answer == (bot_side.UPLOAD_FAILED, None) and interaction.extras[REPLY_KEY] == bot_side.UPLOAD_FAILED
