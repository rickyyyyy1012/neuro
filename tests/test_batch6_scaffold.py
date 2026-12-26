"""What the shared files offer to the features of batch 6: config, announcing, message listeners, audio from the service."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import aiohttp
from aiohttp import web
import pytest

from core.companion_service import CompanionService
from core.config import AppConfig, load_config
from core.fakes import FakeBrain, FakeTTS
from core.features.reminders import ReminderStore, pending_for
from core.history import ChatHistory

pytest.importorskip("discord")

from core.service_link import ServiceInfo  # noqa: E402
from discord_bot.client import NeuroBot  # noqa: E402
from discord_bot.config import DiscordConfig  # noqa: E402
from discord_bot.service_client import ServiceClient, ServiceUnavailable  # noqa: E402

CHANNEL_ID = 100


def test_the_new_sections_have_the_same_defaults_with_and_without_a_file(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text("[app]\nname = 'x'\n", encoding="utf-8")
    for config in (AppConfig(), load_config(path)):
        assert (config.voice_notes.max_mb, config.tts_say.max_chars, config.tools.max_rounds) == (10.0, 800, 3)
        assert (config.brief.time_local, config.reminders.dm_option) == ("09:00", True)
        assert config.brain_ui.actions_enabled
    assert not AppConfig().brief.enabled and not AppConfig().brain_ui.bloom_default


def test_find_chat_takes_an_id_or_a_title_but_no_roleplay_title(tmp_path: Path) -> None:
    history = ChatHistory(tmp_path)
    chat = history.create_chat("Friends")
    roleplay = history.create_roleplay_chat("Pirates", "At sea")
    assert history.find_chat(chat) == chat == history.find_chat("Friends")
    assert history.find_chat(roleplay) == roleplay and history.find_chat("Pirates") is None


async def test_announce_reaches_the_bot_and_the_history(tmp_path: Path) -> None:
    history = ChatHistory(tmp_path)
    chat = history.create_chat("Friends")
    service = CompanionService(AppConfig(), FakeBrain(), FakeTTS(), history=history)
    port = await service.start(0, background=False)
    try:
        assert not await service.announce("nobody there", "brief", "Friends")
        assert history.load_messages(chat) == []
        async with aiohttp.ClientSession() as http:
            url = f"http://127.0.0.1:{port}/ws"
            async with http.ws_connect(url, params={"token": service.token, "client": "discord"}) as ws:
                service._set_voice_state(None, {"in_voice": True})
                assert service.discord_connected() and await service.announce("Good morning.", "brief", "Friends")
                event = await ws.receive_json(timeout=5)
    finally:
        await service.stop()
    assert (event["type"], event["input_source"], event["display"]) == ("reply", "brief", "all")
    assert event["chat_id"] == "Friends" and event["speak"] is False and event["reply"] == "Good morning."
    assert history.load_messages(chat) == [{"role": "assistant", "content": "Good morning."}]


def _bot() -> NeuroBot:
    bot = NeuroBot(DiscordConfig(guild_id=1, chat_channel_id=CHANNEL_ID), SimpleNamespace())  # type: ignore[arg-type]
    bot.bridge.channel = object()
    return bot


async def test_a_listener_can_take_a_message_and_a_broken_one_does_not_cost_the_answer() -> None:
    bot, bridged = _bot(), []

    async def bridge(message: Any) -> None:
        bridged.append(message.text)

    async def listener(message: Any) -> bool:
        if message.text == "broken":
            raise RuntimeError
        return message.text == "mine"

    bot.bridge.on_message = bridge  # type: ignore[method-assign]
    bot.add_listener(listener, "on_message")
    for number, text in enumerate(("mine", "broken", "other")):
        await bot.on_message(SimpleNamespace(
            id=number, text=text, channel=SimpleNamespace(id=CHANNEL_ID), author=SimpleNamespace(id=5)))  # type: ignore[arg-type]
    assert bridged == ["broken", "other"]
    with pytest.raises(ValueError):
        bot.add_listener(listener, "on_ready")


async def test_the_bridge_takes_more_text_and_other_attachments_from_a_feature() -> None:
    bot, turns = _bot(), []

    async def send_turn(text: str, *_args: Any, **_kw: Any) -> bool:
        turns.append(text)
        return True

    bot.bridge._send_turn = send_turn  # type: ignore[method-assign]
    message = SimpleNamespace(
        id=1, created_at=datetime.now(timezone.utc), author=SimpleNamespace(id=5, bot=False, display_name="Alice"), webhook_id=None, reference=None,
        channel=SimpleNamespace(id=CHANNEL_ID), clean_content="listen", is_system=lambda: False,
        attachments=[SimpleNamespace(filename="a.ogg", content_type="audio/ogg", size=1)],
        stickers=[], poll=None, message_snapshots=[],
    )
    await bot.bridge.on_message(message, said="[voice note] hello", attachments=[])
    assert turns == ["listen\n[voice note] hello"] and bot.bridge.listens_to(message)
    message.channel = SimpleNamespace(id=999)
    assert not bot.bridge.listens_to(message)


async def test_post_for_audio() -> None:
    async def say(request: web.Request) -> web.Response:
        text = (await request.json())["text"]
        if text == "ok":
            return web.Response(body=b"ID3", content_type="audio/mpeg")
        if text == "limited":
            return web.json_response({"error": "rate_limited", "message": "Try later."}, status=503)
        return web.Response(text="oops", status=500)

    app = web.Application()
    app.router.add_post("/say", say)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    client = ServiceClient(AppConfig())
    client._http, client._info = aiohttp.ClientSession(), ServiceInfo(port=port, token="t")
    try:
        assert await client.post_for_audio("/say", {"text": "ok"}) == (b"ID3", "")
        assert await client.post_for_audio("/say", {"text": "limited"}) == (b"", "Try later.")
        with pytest.raises(ServiceUnavailable):
            await client.post_for_audio("/say", {"text": "broken"})
    finally:
        await client.close()
        await runner.cleanup()


def test_pending_for_changes_nothing(tmp_path: Path) -> None:
    path = tmp_path / "reminders.json"
    assert pending_for(tmp_path, 1) == []
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    store = ReminderStore(path, 5, clock=lambda: now)
    store.add(1, 2, timedelta(hours=2), "later")
    store.add(1, 2, timedelta(hours=1), "sooner")
    assert [r.text for r in pending_for(tmp_path, 1)] == ["sooner", "later"]
    path.write_text("{broken", encoding="utf-8")
    assert pending_for(tmp_path, 1) == [] and path.read_text(encoding="utf-8") == "{broken"
