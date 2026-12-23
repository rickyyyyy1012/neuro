"""The "typing…" indicator while a turn waits for its answer. Offline: Discord and the service are fakes."""

from __future__ import annotations

import asyncio
import types
from typing import Any

import pytest

discord = pytest.importorskip("discord")

from core.companion_service import CompanionService  # noqa: E402
from core.config import AppConfig  # noqa: E402
from core.fakes import FakeBrain, FakeTTS  # noqa: E402
from core.service_link import ServiceInfo  # noqa: E402
from discord_bot import bridge as bridge_module, bridge_screen as screen_part  # noqa: E402
from discord_bot.bridge import Bridge  # noqa: E402
from discord_bot.client import NeuroBot  # noqa: E402
from discord_bot.config import DiscordConfig  # noqa: E402
from discord_bot.service_client import ServiceClient  # noqa: E402
from tests.test_discord_bot import (  # noqa: E402
    CHANNEL_ID, OWNER_ID, FakeChannel, FakeService, _bridge, _http_error, _message, _reaction, _referenced, _reply,
    _two_channels,
)

OWNER = types.SimpleNamespace(id=OWNER_ID, display_name="Ric")


async def _until(predicate: Any) -> None:
    async with asyncio.timeout(5):
        while not predicate():
            await asyncio.sleep(0.001)


async def _idle(bridge: Bridge, channel: FakeChannel) -> None:
    """Typing has ended: out of the context, and nothing is remembered."""
    await _until(lambda: channel.typing_now == 0)
    assert bridge._typing_tasks == {} and bridge._done_events == {}  # noqa: SLF001


@pytest.fixture(autouse=True)
def _screen(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(screen_part, "capture_primary_png", lambda: b"\x89PNG")


async def test_typing_from_the_message_to_its_reply() -> None:
    bridge, main, friends, service = _two_channels()
    await bridge.on_message(_message("hi", channel=friends))
    await _until(lambda: friends.typing_now == 1)
    assert main.typing_started == 0 and friends.sent == []
    await bridge.on_event({"type": "user_message", "source": "discord", "text": "hi",
                           "request_id": service.sent[0]["request_id"]})
    await bridge.on_event(_reply("someone else's"))
    await asyncio.sleep(0.01)
    assert friends.typing_now == 1  # neither of those is the answer
    await bridge.on_event(_reply(service.sent[0]["request_id"], react=None))
    await _idle(bridge, friends)
    assert friends.sent == ["ok"] and friends.typing_started == 1


async def test_turns_have_their_own_typing() -> None:
    bridge, channel, service = _bridge()
    await bridge.on_message(_message("one", channel=channel))
    await bridge.on_message(_message("two", channel=channel))
    await _until(lambda: channel.typing_now == 2)
    await bridge.on_event(_reply(service.sent[0]["request_id"], react=None))
    await _until(lambda: channel.typing_now == 1)
    await bridge.on_event(_reply(service.sent[1]["request_id"], react=None))
    await _idle(bridge, channel)


async def test_one_answer_to_several_messages_ends_the_typing_of_all() -> None:
    bridge, channel, service = _bridge()
    for text in ("one", "two"):
        await bridge.on_message(_message(text, channel=channel))
    await _until(lambda: channel.typing_now == 2)
    first, second = (turn["request_id"] for turn in service.sent)
    await bridge.on_event({**_reply(second, react=None), "merged": [first]})
    await _idle(bridge, channel)
    assert not bridge._pending and len(channel.sent) == 1  # noqa: SLF001


async def test_an_error_ends_it() -> None:
    bridge, channel, service = _bridge()
    await bridge.on_message(_message("hi", channel=channel))
    await _until(lambda: channel.typing_now == 1)
    await bridge.on_event({"type": "error", "error": "busy", "request_id": service.sent[0]["request_id"]})
    await _idle(bridge, channel)
    assert len(channel.sent) == 1 and channel.sent[0].startswith("Still answering")


async def test_a_message_that_could_not_be_sent_ends_it() -> None:
    bridge, channel, service = _bridge()
    service.up = False
    await bridge.on_message(_message("hi", channel=channel))
    await _idle(bridge, channel)
    assert len(channel.sent) == 1


async def test_losing_the_service_ends_all_of_it() -> None:
    """Through the real client and service: the connection drops while the brain is still thinking."""
    server = CompanionService(AppConfig(), FakeBrain(delay_s=30), FakeTTS())
    port = await server.start(port=0, background=False)

    async def find(_config: AppConfig) -> ServiceInfo:
        return ServiceInfo(port=port, token=server.token)

    client = ServiceClient(AppConfig(), find=find)
    bridge, main, friends, _ = _two_channels(client)
    await client.connect()
    run = asyncio.create_task(client.run(bridge.on_event, None, bridge.stop_all_typing))
    try:
        # Not through on_message twice: the service would answer the second one with "busy".
        await bridge.on_message(_message("hi", channel=main))
        bridge._start_typing("another", friends)  # noqa: SLF001
        await _until(lambda: main.typing_now == friends.typing_now == 1)
        for ws in list(server._sockets):  # noqa: SLF001
            await ws.close()
        await _idle(bridge, main)
        await _idle(bridge, friends)
        assert main.sent == friends.sent == []
    finally:
        run.cancel()
        await asyncio.gather(run, return_exceptions=True)
        await client.close()
        await server.stop()


async def test_the_bot_hands_the_disconnect_to_the_bridge_and_closing_ends_typing() -> None:
    handlers: list[Any] = []

    class Service(FakeService):
        async def connect(self) -> None: ...
        async def close(self) -> None: ...
        async def run(self, *given: Any) -> None:
            handlers.extend(given)

    bot = NeuroBot(DiscordConfig(guild_id=1, chat_channel_id=CHANNEL_ID), Service())  # type: ignore[arg-type]
    channel = FakeChannel()

    async def fetch_channel(_channel_id: int) -> Any:
        return channel

    bot.fetch_channel = fetch_channel  # type: ignore[method-assign, assignment]
    await bot.on_ready()
    await _until(lambda: handlers)
    assert handlers[2] == bot.bridge.stop_all_typing
    await bot.bridge.on_message(_message("hi", channel=channel))
    await _until(lambda: channel.typing_now == 1)
    await bot.close()
    await _idle(bot.bridge, channel)


async def test_it_times_out_without_a_word_in_the_channel(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(bridge_module, "TYPING_TIMEOUT_S", 0.02)
    bridge, channel, service = _bridge()
    await bridge.on_message(_message("hi", channel=channel))
    request_id = service.sent[0]["request_id"]
    await _until(lambda: f"typing timed out for request_id={request_id}" in caplog.text)
    await _idle(bridge, channel)
    assert channel.typing_started == 1 and channel.sent == []
    await bridge.on_event(_reply(request_id, react=None))  # late, but still posted
    assert channel.sent == ["ok"]


@pytest.mark.parametrize("error", [_http_error(403, discord.Forbidden), _http_error(503, discord.DiscordServerError),
                                   ConnectionResetError(), asyncio.TimeoutError()])
async def test_a_channel_that_refuses_it_still_gets_its_reply(error: Exception, caplog: pytest.LogCaptureFixture) -> None:
    bridge, channel, service = _bridge()
    channel.typing_error = error
    await bridge.on_message(_message("hi", channel=channel))
    task, = bridge._typing_tasks.values()  # noqa: SLF001
    await task  # does not raise
    await _idle(bridge, channel)
    await bridge.on_event(_reply(service.sent[0]["request_id"], react=None))
    assert channel.sent == ["ok"] and channel.typing_started == 0 and caplog.text == ""


async def _screenshot(bridge: Bridge, channel: FakeChannel) -> None:
    async def respond(_text: str) -> None: ...

    await bridge.screenshot(OWNER, channel, None, respond)


async def _watch(bridge: Bridge, channel: FakeChannel) -> None:
    await bridge._watch_tick(channel, bridge._speaker(OWNER))  # noqa: SLF001


async def _speech(bridge: Bridge, _channel: FakeChannel) -> None:
    await bridge.on_speech(OWNER_ID, "Ric", "hello")


async def _react(bridge: Bridge, channel: FakeChannel) -> None:
    channel.messages[555] = _referenced("hm")
    await bridge.on_reaction(_reaction())


@pytest.mark.parametrize("ask", [_screenshot, _watch, _speech, _react])
async def test_every_kind_of_turn_shows_it(ask: Any) -> None:
    bridge, channel, service = _bridge(owner_user_id=OWNER_ID)
    await ask(bridge, channel)
    await _until(lambda: channel.typing_now == 1)
    await bridge.on_event(_reply(service.sent[0]["request_id"], react=None))
    await _idle(bridge, channel)
    assert channel.sent[-1] == "ok"


async def test_what_nobody_asked_on_discord_shows_none() -> None:
    bridge, channel, _ = _bridge()
    await bridge.on_event({"type": "proactive", "reply": "psst", "input_source": "proactive", "display": "all"})
    await bridge.on_event({"type": "user_message", "text": "yo", "source": "terminal", "request_id": "t1"})
    await bridge.on_event(_reply("t1", react=None, source="terminal"))
    await asyncio.sleep(0.01)
    assert len(channel.sent) == 3 and channel.typing_started == 0
