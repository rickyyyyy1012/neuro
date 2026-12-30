"""What the bot does when the network, Discord or the service is away for a while. Offline: all of them are fakes."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging
from typing import Any

import pytest

discord = pytest.importorskip("discord")
import aiohttp  # noqa: E402

from core.companion_service import CompanionService  # noqa: E402
from core.config import AppConfig  # noqa: E402
from core.fakes import FakeBrain, FakeTTS  # noqa: E402
from core.service_link import ServiceInfo  # noqa: E402
from discord_bot import bridge as bridge_module, client as client_module, messages as messages_module  # noqa: E402
from discord_bot.bot import ShortReconnects  # noqa: E402
from discord_bot.bridge import KEPT  # noqa: E402
from discord_bot.client import NeuroBot  # noqa: E402
from discord_bot.config import DiscordConfig  # noqa: E402
from discord_bot.messages import SERVICE_DOWN, send  # noqa: E402
from discord_bot.service_client import ServiceClient  # noqa: E402
from tests.test_discord_bot import (  # noqa: E402
    BOT_ID, CHANNEL_ID, OWNER_ID, FakeAttachment, FakeChannel, FakeService, _bridge, _http_error, _message, _reply,
)

NOW = datetime.now(timezone.utc)


async def _until(predicate: Any) -> None:
    async with asyncio.timeout(5):
        while not predicate():
            await asyncio.sleep(0.001)


# ----------------------------------------------------------------- posting


@pytest.mark.parametrize("error", [
    aiohttp.ServerDisconnectedError(), ConnectionResetError(), asyncio.TimeoutError(), _http_error(503, discord.DiscordServerError),
])
async def test_an_answer_survives_an_outage(monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    monkeypatch.setattr(messages_module, "SEND_RETRIES_S", (0, 0, 0))
    channel = FakeChannel()
    channel.fail_after, channel.error = 0, error

    async def outage(_pause: float) -> None:
        if len(channel.nonces) == 3:
            channel.fail_after = None

    monkeypatch.setattr(messages_module.asyncio, "sleep", outage)
    assert await send(channel, "hello")
    assert channel.sent == ["hello"] and len(channel.nonces) == 4
    nonce, = set(channel.nonces)  # the same for every attempt: Discord then drops one that is there already
    assert nonce and len(nonce) <= 25


async def test_what_discord_refuses_is_not_tried_again(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(messages_module, "SEND_RETRIES_S", (0, 0, 0))
    channel = FakeChannel()
    channel.fail_after, channel.error = 0, _http_error(403, discord.Forbidden)
    assert not await send(channel, "hello")
    assert len(channel.nonces) == 1


# ------------------------------------------------------------- the service


async def test_a_message_without_an_answer_goes_along_with_the_next_one() -> None:
    bridge, channel, service = _bridge(owner_user_id=OWNER_ID)
    picture = FakeAttachment("a.png", "image/png", b"png")
    await bridge.on_message(_message("look at this", channel=channel, attachments=(picture,)))
    await bridge.on_event({"type": "error", "error": "timeout", "request_id": service.sent[0]["request_id"]})
    assert len(channel.sent) == 1 and channel.sent[0].endswith(KEPT)
    service.up = False
    await bridge.on_message(_message("well", channel=channel))
    assert channel.sent[1:] == [SERVICE_DOWN + KEPT]
    service.up = True
    await bridge.on_message(_message("?", channel=channel))
    assert (service.sent[1]["text"], service.sent[1]["image"]) == ("look at this\nwell\n?", (b"png", "image/png"))
    await bridge.on_message(_message("next", channel=channel))
    assert service.sent[2]["text"] == "next"


async def test_the_same_message_again_is_not_there_twice(monkeypatch: pytest.MonkeyPatch) -> None:
    bridge, channel, service = _bridge()

    async def fails(text: str, author_id: int = OWNER_ID) -> None:
        await bridge.on_message(_message(text, channel=channel, author_id=author_id))
        await bridge.on_event({"type": "error", "error": "busy", "request_id": service.sent[-1]["request_id"]})

    await fails("hi")
    await fails("hi")
    await fails("mine", author_id=8)
    assert [sent["text"] for sent in service.sent] == ["hi", "hi", "mine"]
    monkeypatch.setattr(bridge_module, "UNREAD_S", -1.0)
    await bridge.on_message(_message("much later", channel=channel))
    assert service.sent[-1]["text"] == "much later"


async def test_what_the_brain_could_not_answer_is_kept_there_and_not_here() -> None:
    bridge, channel, service = _bridge()
    await bridge.on_message(_message("one", channel=channel))
    await bridge.on_event({"type": "error", "error": "GeminiError", "request_id": service.sent[0]["request_id"]})
    await bridge.on_message(_message("two", channel=channel))
    assert channel.sent[0].endswith(KEPT) and service.sent[1]["text"] == "two"


async def test_a_restarted_service_is_asked_again() -> None:
    """Through the real client: the first service is stopped while it thinks, another one takes its place."""
    first, second = (CompanionService(AppConfig(), FakeBrain(delay_s=delay), FakeTTS()) for delay in (30, 0))
    running = first
    await first.start(port=0, background=False)

    async def find(_config: AppConfig) -> ServiceInfo:
        return ServiceInfo(port=running.port, token=running.token)

    async def no_pause(_delay: float) -> None:
        await asyncio.sleep(0)

    client = ServiceClient(AppConfig(), find=find, sleep=no_pause)
    bridge, channel, _ = _bridge(client)
    await client.connect()
    run = asyncio.create_task(client.run(bridge.on_event, bridge.service_back, bridge.service_lost))
    try:
        await bridge.on_message(_message("hi", channel=channel))
        await _until(lambda: first.brain.calls)
        await second.start(port=0, background=False)
        running = second
        await first.stop()
        await _until(lambda: channel.sent)
        assert channel.sent == ["you said: hi"] and not bridge._turns and not bridge._pending  # noqa: SLF001
        await _until(lambda: channel.typing_now == 0)
    finally:
        run.cancel()
        await asyncio.gather(run, return_exceptions=True)
        await client.close()
        await second.stop()


async def test_a_question_is_not_asked_a_third_time() -> None:
    bridge, channel, service = _bridge(owner_user_id=OWNER_ID)
    service.send_voice_state = _nothing  # type: ignore[attr-defined]
    await bridge.on_message(_message("boom", channel=channel))
    for _ in range(2):
        bridge.service_lost()
        await bridge.service_back()
    assert [sent["text"] for sent in service.sent] == ["boom", "boom"]
    assert service.sent[0]["request_id"] == service.sent[1]["request_id"] and channel.sent == [SERVICE_DOWN + KEPT]


async def test_a_service_that_goes_again_at_once_is_mentioned_too(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bridge_module, "SERVICE_LOST_S", 0.01)
    bridge, channel, service = _bridge(owner_user_id=OWNER_ID)
    service.send_voice_state = _nothing  # type: ignore[attr-defined]
    await bridge.on_message(_message("hi", channel=channel))
    bridge.service_lost()
    service.up = False
    await bridge.service_back()
    bridge.service_lost()
    await _until(lambda: channel.sent)
    assert channel.sent == [SERVICE_DOWN + KEPT]


async def test_a_service_that_stays_away_is_mentioned_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bridge_module, "SERVICE_LOST_S", 0.01)
    bridge, channel, _ = _bridge(owner_user_id=OWNER_ID)
    bridge.service_lost()  # nothing was asked
    await asyncio.sleep(0.03)
    assert channel.sent == []
    for text in ("one", "two"):
        await bridge.on_message(_message(text, channel=channel))
    bridge.service_lost()
    bridge.service_lost()
    await _until(lambda: channel.sent)
    await asyncio.sleep(0.03)
    assert channel.sent == [SERVICE_DOWN + KEPT] and not bridge._pending  # noqa: SLF001


async def _nothing(*_args: Any, **_kw: Any) -> None: ...


# --------------------------------------------------- messages while away


class Service(FakeService):
    connect = close = send_voice_state = _nothing

    async def run(self, *_handlers: Any) -> None:
        await asyncio.Event().wait()


def _at(minutes: float) -> datetime:
    return NOW - timedelta(minutes=minutes)


def _own(channel: FakeChannel, minutes: float, text: str = "hey") -> Any:
    message = _message(text, channel=channel, author_id=BOT_ID, bot=True, at=_at(minutes))
    message.content = text
    return message


async def _started(channel: FakeChannel, responses: dict[str, Any] | None = None) -> NeuroBot:
    bot = NeuroBot(DiscordConfig(guild_id=1, chat_channel_id=CHANNEL_ID, owner_user_id=OWNER_ID), Service(responses))  # type: ignore[arg-type]

    async def fetch_channel(_channel_id: int) -> FakeChannel:
        return channel

    bot.fetch_channel = fetch_channel  # type: ignore[method-assign, assignment]
    bot.bridge.follow.start = lambda: None  # type: ignore[method-assign]
    bot._connection.user = discord.Object(BOT_ID)  # type: ignore[assignment]  # noqa: SLF001
    await bot.on_ready()
    return bot


async def test_that_the_service_was_away_is_no_answer_to_what_was_missed() -> None:
    channel = FakeChannel()
    channel.past = [
        _message("answered", channel=channel, at=_at(300)), _own(channel, 299),
        _message("you there?", channel=channel, at=_at(5)), _own(channel, 4, SERVICE_DOWN + " Try later."),
    ]
    bot = await _started(channel)
    try:
        assert [sent["text"] for sent in bot.service.sent] == ["you there?"]  # type: ignore[attr-defined]
    finally:
        await bot.close()


async def test_what_was_written_while_the_bot_was_away_gets_one_answer() -> None:
    channel = FakeChannel()
    picture = FakeAttachment("a.png", "image/png", b"png")
    channel.past = [
        _message("answered", channel=channel, at=_at(300)), _own(channel, 299),
        _message("you there?", channel=channel, at=_at(180), attachments=(picture,)),
        _message("someone else", channel=channel, at=_at(170), author_id=8),
        _message("ok good night", channel=channel, at=_at(150)),
    ]
    bot = await _started(channel)
    try:
        sent, = bot.service.sent  # type: ignore[attr-defined]
        assert sent["text"] == "[written 3 hours ago, while you were offline]\nyou there?\nok good night"
        assert sent["image"] == (b"png", "image/png") and sent["speaker"]["is_owner"]
        await bot.on_ready()  # a new session
        await bot.on_message(channel.past[-1])  # and the same one from the gateway
        assert len(bot.service.sent) == 1  # type: ignore[attr-defined]
    finally:
        await bot.close()


async def test_a_message_from_just_now_has_no_remark() -> None:
    channel = FakeChannel()
    channel.past = [_message("hi", channel=channel, at=_at(1))]
    bot = await _started(channel)
    await bot.close()
    assert [sent["text"] for sent in bot.service.sent] == ["hi"]  # type: ignore[attr-defined]


@pytest.mark.parametrize("why", ["answered", "too old", "the answer was deleted"])
async def test_what_needs_no_answer_gets_none(why: str) -> None:
    channel, responses = FakeChannel(), {}
    channel.past = [_message("hi", channel=channel, at=_at(60 * 25 if why == "too old" else 60))]
    if why == "answered":
        channel.past.append(_own(channel, 59))
    if why == "the answer was deleted":
        responses = {"/history/list": [{"chat_id": "c1", "title": "Companion"}],
                     "/history/c1/messages": [{"ts": _at(59).isoformat(), "role": "user", "content": "yo\nhi"}]}
    bot = await _started(channel, responses)
    await bot.close()
    assert bot.service.sent == [] and channel.sent == []  # type: ignore[attr-defined]


async def test_a_channel_that_cannot_be_read_does_not_stop_the_start(caplog: pytest.LogCaptureFixture) -> None:
    class Closed(FakeChannel):
        async def history(self, *, limit: int) -> Any:
            raise _http_error(403, discord.Forbidden)
            yield

    bot = await _started(Closed())
    await bot.close()
    assert "could not look for messages" in caplog.text and bot.exit_code == 0


# ------------------------------------------------------------ the network


def _bot() -> NeuroBot:
    return NeuroBot(DiscordConfig(guild_id=1, chat_channel_id=CHANNEL_ID), Service())  # type: ignore[arg-type]


async def test_login_waits_for_the_network(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    network, logins = iter([False, True, True]), []

    async def network_up() -> bool:
        return next(network)

    async def login(_self: Any, token: str) -> None:
        logins.append(token)
        if len(logins) == 1:
            raise aiohttp.ClientConnectionError

    monkeypatch.setattr(client_module, "network_up", network_up)
    monkeypatch.setattr(client_module, "backoff_delay", lambda _attempt: 0)
    monkeypatch.setattr(discord.Client, "login", login)
    await _bot().login("t")
    assert logins == ["t", "t"] and caplog.text.count("cannot log in") == 1


async def test_after_a_long_outage_it_connects_as_soon_as_the_network_is_back(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    async def connect(self: Any, *, reconnect: bool = True) -> None:
        calls.append("connect")
        if len(calls) == 1:
            raise AttributeError("sequence")  # what discord.py does if its first attempt fails
        if len(calls) == 2:
            await self.on_connect()
            await self.on_disconnect()
            await asyncio.sleep(1000)  # its pause

    async def network_up() -> bool:
        return True

    monkeypatch.setattr(discord.Client, "connect", connect)
    monkeypatch.setattr(client_module, "network_up", network_up)
    monkeypatch.setattr(client_module, "NETWORK_CHECK_S", 0.001)
    monkeypatch.setattr(client_module, "OFFLINE_S", 0.01)
    await asyncio.wait_for(_bot().connect(), 5)
    assert len(calls) == 3


async def test_a_working_connection_is_left_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    bot, calls = _bot(), []

    async def connect(_self: Any, *, reconnect: bool = True) -> None:
        calls.append(reconnect)
        await bot.on_connect()
        await asyncio.sleep(0.05)
        raise discord.PrivilegedIntentsRequired(None)

    monkeypatch.setattr(discord.Client, "connect", connect)
    monkeypatch.setattr(client_module, "NETWORK_CHECK_S", 0.001)
    monkeypatch.setattr(client_module, "OFFLINE_S", 0.0)
    with pytest.raises(discord.PrivilegedIntentsRequired):
        await bot.connect()
    assert calls == [True]


def test_a_failed_reconnect_is_one_line_in_the_log() -> None:
    try:
        raise ConnectionResetError("a page of text")
    except ConnectionResetError as exc:
        info = (type(exc), exc, exc.__traceback__)
    record = logging.LogRecord("discord.client", logging.ERROR, "", 0, "Attempting a reconnect in %.2fs", (1.5,), info)
    assert ShortReconnects().filter(record)
    assert logging.Formatter("%(levelname)s %(message)s").format(record) == (
        "WARNING Attempting a reconnect in 1.50s (ConnectionResetError)")
    other = logging.LogRecord("discord.client", logging.ERROR, "", 0, "Ignoring exception in %s", ("on_ready",), info)
    assert ShortReconnects().filter(other) and other.exc_info
