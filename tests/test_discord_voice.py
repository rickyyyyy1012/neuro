"""Phase 7b: the bot speaks in a voice channel. Offline: no Discord, no ffmpeg, no network."""

from __future__ import annotations

import asyncio
import types
from typing import Any

import pytest

discord = pytest.importorskip("discord")

from core.config import AppConfig  # noqa: E402
from core.companion_service import CompanionService  # noqa: E402
from core.orb_fakes import FakeBrain, FakeTTS  # noqa: E402
from core.service_link import ServiceInfo  # noqa: E402
from discord_bot import bot as bot_module, voice as voice_module  # noqa: E402
from discord_bot.bot import Bridge, NeuroBot  # noqa: E402
from discord_bot.config import DiscordConfig  # noqa: E402
from discord_bot.service_client import ServiceClient, ServiceUnavailable  # noqa: E402
from discord_bot.voice import VoiceController  # noqa: E402

CHAT_ID, BOT_ID = 42, 999
IN_CALL = {"in_voice": True, "muted": False, "channel_id": 77}
NOT_IN_CALL = {"in_voice": False, "muted": False, "channel_id": None}


class FakeVoiceClient:
    def __init__(self, channel: Any) -> None:
        self.channel, self.connected, self.playing = channel, True, False
        self.log: list[Any] = []

    def is_connected(self) -> bool:
        return self.connected

    def is_playing(self) -> bool:
        return self.playing

    def play(self, source: Any) -> None:
        assert not self.playing  # the real client refuses this
        self.playing = True
        self.log.append(source.audio)

    def stop(self) -> None:
        self.playing = False
        self.log.append("stop")

    async def disconnect(self, *, force: bool = False) -> None:
        self.connected = False
        self.log.append("disconnect")


class FakeVoiceChannel:
    def __init__(self, *, connect: bool = True, speak: bool = True, error: Exception | None = None) -> None:
        self.id, self.name, self.guild = 77, "General", types.SimpleNamespace(me="me")
        self.allowed = types.SimpleNamespace(connect=connect, speak=speak)
        self.error = error
        self.connects: list[dict[str, Any]] = []

    def permissions_for(self, _member: Any) -> Any:
        return self.allowed

    async def connect(self, *, self_deaf: bool = False) -> FakeVoiceClient:  # no other keyword exists in use here
        self.connects.append({"self_deaf": self_deaf})
        if self.error is not None:
            raise self.error
        return FakeVoiceClient(self)


class FakeService:
    def __init__(self) -> None:
        self.states: list[dict[str, Any]] = []
        self.fetched: list[str] = []
        self.gates: dict[str, asyncio.Event] = {}
        self.up = True

    async def send_voice_state(self, in_voice: bool, muted: bool, channel_id: int | None) -> bool:
        if self.up:
            self.states.append({"in_voice": in_voice, "muted": muted, "channel_id": channel_id})
        return self.up

    async def get_audio(self, reply_id: str) -> bytes:
        self.fetched.append(reply_id)
        if reply_id in self.gates:
            await self.gates[reply_id].wait()
        if reply_id == "broken":
            raise ServiceUnavailable("HTTP 502")
        return reply_id.encode()

    async def close(self) -> None:
        self.states.append({"closed": True})


class FakeFFmpeg:
    def __init__(self, stream: Any, *, pipe: bool = False) -> None:
        assert pipe
        self.audio = stream.read()

    def cleanup(self) -> None:
        pass


@pytest.fixture(autouse=True)
def no_ffmpeg(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(voice_module.discord, "FFmpegPCMAudio", FakeFFmpeg)


def _bridge(**config: Any) -> tuple[Bridge, FakeService]:
    service = FakeService()
    bridge = Bridge(DiscordConfig(guild_id=1, chat_channel_id=CHAT_ID, **config), service)
    bridge.channel = types.SimpleNamespace(send=_send)
    bridge.bot_user_id = BOT_ID
    return bridge, service


async def _send(_text: str) -> None:
    return None


async def _joined(**config: Any) -> tuple[Bridge, FakeService, FakeVoiceClient]:
    bridge, service = _bridge(**config)
    assert await bridge.join_voice(FakeVoiceChannel()) == "joined General"
    return bridge, service, bridge.voice.voice_client


async def _reply(bridge: Bridge, reply_id: str, speak_to: Any, **extra: Any) -> None:
    event = {"type": "reply", "id": reply_id, "reply": "hi", "display": "all", "input_source": "discord",
             "speak_to": speak_to, **extra}
    await bridge.on_event(event)
    await asyncio.sleep(0.01)


# ------------------------------------------------------------ joining


async def test_join_is_deafened_and_reported() -> None:
    bridge, service = _bridge()
    channel = FakeVoiceChannel()
    assert await bridge.voice_status_text() == "not in a call"
    assert await bridge.join_voice(channel) == "joined General"
    assert channel.connects == [{"self_deaf": True}] and service.states == [IN_CALL]
    assert await bridge.voice_status_text() == "in General"
    assert "already in General" in await bridge.join_voice(channel) and len(channel.connects) == 1


async def test_join_can_be_disabled() -> None:
    bridge, service = _bridge(voice_enabled=False)
    channel = FakeVoiceChannel()
    assert await bridge.join_voice(channel) == "voice disabled"
    assert channel.connects == [] and service.states == []


@pytest.mark.parametrize(("channel", "message"), [
    (FakeVoiceChannel(connect=False, speak=False), "Connect and Speak permission"),
    (FakeVoiceChannel(speak=False), "the Speak permission"),
    (FakeVoiceChannel(error=discord.ClientException("Already connected to a voice channel.")), "Already connected"),
    (FakeVoiceChannel(error=discord.Forbidden(types.SimpleNamespace(status=403, reason="no"), "no")), "won't let me"),
    (FakeVoiceChannel(error=asyncio.TimeoutError()), "timed out"),
    (FakeVoiceChannel(error=RuntimeError("PyNaCl library needed in order to use voice")), "PyNaCl"),
])
async def test_join_errors_are_answered_and_not_reported(channel: FakeVoiceChannel, message: str) -> None:
    bridge, service = _bridge()
    assert message in await bridge.join_voice(channel)
    assert service.states == [] and not bridge.voice.is_connected()
    assert channel.allowed.connect or channel.connects == []  # no 30 s attempt that cannot succeed


async def test_leave() -> None:
    bridge, service, client = await _joined()
    assert await bridge.leave_voice() == "left voice"
    assert client.log == ["disconnect"] and service.states[-1] == NOT_IN_CALL
    assert await bridge.voice_status_text() == "not in a call"


async def test_vmute_toggles_and_silences() -> None:
    bridge, service, client = await _joined()
    await _reply(bridge, "r1", ["discord"])
    assert await bridge.toggle_voice_mute() == "voice muted"
    assert client.log == [b"r1", "stop"]
    assert service.states[-1] == {**IN_CALL, "muted": True} and await bridge.voice_status_text() == "in General (muted)"
    assert await bridge.toggle_voice_mute() == "voice unmuted"
    assert service.states[-1] == IN_CALL


# ----------------------------------------------------------- speaking


async def test_replies_for_discord_are_spoken() -> None:
    bridge, service, client = await _joined()
    await _reply(bridge, "r1", ["discord"])
    await _reply(bridge, "r2", ["orb", "discord"], type="proactive")
    assert service.fetched == ["r1", "r2"]
    assert client.log == [b"r1", "stop", b"r2"]  # the second one interrupts the first
    # spoken by the user into the orb's mic: not posted as text, but still answered aloud in the call
    client.playing = False
    await _reply(bridge, "r3", ["discord"], display="both", input_source="voice")
    assert client.log[-1] == b"r3"


@pytest.mark.parametrize("speak_to", [["orb"], [], None])
async def test_replies_for_others_are_not_fetched(speak_to: Any) -> None:
    bridge, service, client = await _joined()
    await _reply(bridge, "r1", speak_to)
    assert service.fetched == [] and client.log == []


async def test_nothing_is_fetched_while_muted_or_outside_a_call() -> None:
    bridge, service = _bridge()
    await _reply(bridge, "r1", ["discord"])
    await bridge.join_voice(FakeVoiceChannel())
    await bridge.toggle_voice_mute()
    await _reply(bridge, "r2", ["discord"])
    assert service.fetched == [] and bridge.voice.voice_client.log == ["stop"]  # from muting


async def test_a_slow_older_reply_does_not_cut_off_a_newer_one(caplog: pytest.LogCaptureFixture) -> None:
    bridge, service, client = await _joined()
    service.gates["old"] = asyncio.Event()
    await _reply(bridge, "old", ["discord"])
    await _reply(bridge, "new", ["discord"])
    service.gates["old"].set()
    await asyncio.sleep(0.01)
    assert service.fetched == ["old", "new"] and client.log == [b"new"]
    await _reply(bridge, "broken", ["discord"])  # a failed fetch is only logged
    assert "no audio for a reply (HTTP 502)" in caplog.text and client.log == [b"new"]


@pytest.mark.parametrize("error", [FileNotFoundError("ffmpeg"), discord.ClientException("ffmpeg was not found.")])
async def test_missing_ffmpeg_is_logged(error: Exception, monkeypatch: pytest.MonkeyPatch,
                                        caplog: pytest.LogCaptureFixture) -> None:
    def missing(*_a: Any, **_k: Any) -> None:
        raise error

    monkeypatch.setattr(voice_module.discord, "FFmpegPCMAudio", missing)
    controller = VoiceController()
    await controller.play_bytes(b"mp3")  # not in a call: nothing happens
    assert caplog.text == ""
    await controller.join(FakeVoiceChannel())
    await controller.play_bytes(b"mp3")
    assert "ffmpeg not found" in caplog.text and controller.voice_client.log == []


# ---------------------------------------------------- keeping the service informed


async def test_being_thrown_out_of_the_call_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bot_module, "VOICE_SETTLE_S", 0)
    bot = NeuroBot(DiscordConfig(guild_id=1, chat_channel_id=CHAT_ID), service := FakeService())  # type: ignore[arg-type]
    bot.bridge.bot_user_id = BOT_ID
    await bot.bridge.join_voice(FakeVoiceChannel())
    here, gone = types.SimpleNamespace(channel="General"), types.SimpleNamespace(channel=None)
    await bot.on_voice_state_update(types.SimpleNamespace(id=BOT_ID), here, here)  # e.g. server-muted
    await bot.on_voice_state_update(types.SimpleNamespace(id=7), here, gone)  # somebody else left
    assert service.states == [IN_CALL]
    bot.bridge.voice.voice_client.connected = False
    await bot.on_voice_state_update(types.SimpleNamespace(id=BOT_ID), here, gone)
    assert service.states == [IN_CALL, NOT_IN_CALL]


async def test_a_state_the_service_missed_is_sent_with_the_next_reply() -> None:
    bridge, service = _bridge()
    service.up = False
    await bridge.join_voice(FakeVoiceChannel())
    service.up = True
    await _reply(bridge, "r1", ["orb"])
    await _reply(bridge, "r2", ["discord"])
    assert service.states == [IN_CALL]


async def test_closing_the_bot_leaves_the_call_before_the_socket_closes() -> None:
    bot = NeuroBot(DiscordConfig(guild_id=1, chat_channel_id=CHAT_ID), service := FakeService())  # type: ignore[arg-type]
    await bot.bridge.join_voice(FakeVoiceChannel())
    client = bot.bridge.voice.voice_client
    await bot.close()
    assert client.log == ["disconnect"] and service.states == [IN_CALL, NOT_IN_CALL, {"closed": True}]


async def test_voice_commands_are_registered() -> None:
    bot = NeuroBot(DiscordConfig(guild_id=1, chat_channel_id=CHAT_ID), FakeService())  # type: ignore[arg-type]
    commands = {c.name: c for c in bot.tree.get_commands()}
    option, = commands["join"].parameters
    assert option.name == "channel" and option.type is discord.AppCommandOptionType.channel
    assert option.channel_types == [discord.ChannelType.voice]
    log: list[str] = []

    async def record(text: str = "", **_kw: Any) -> None:
        log.append(text)

    def interaction(channel_id: int) -> Any:
        return types.SimpleNamespace(
            channel_id=channel_id, response=types.SimpleNamespace(send_message=record, defer=record),
            followup=types.SimpleNamespace(send=record),
        )

    voice_channel = FakeVoiceChannel()
    await commands["join"].callback(interaction(43), voice_channel)
    assert log == ["Use this in the companion channel."] and voice_channel.connects == []
    log.clear()
    await commands["join"].callback(interaction(CHAT_ID), voice_channel)
    for name in ("vcstatus", "vmute", "leave"):
        await commands[name].callback(interaction(CHAT_ID))
    assert [text for text in log if text] == ["joined General", "in General", "voice muted", "left voice"]


async def test_real_service_round_trip_and_reconnect() -> None:
    """voice_state and /tts over a real local socket, and the state is sent again after a reconnect."""
    tts = FakeTTS()
    servers = [CompanionService(AppConfig(), FakeBrain(), tts), CompanionService(AppConfig(), FakeBrain(), tts)]
    current: list[ServiceInfo | None] = [None]

    async def find(_config: AppConfig) -> ServiceInfo | None:
        return current[0]

    async def until(predicate: Any) -> None:
        async def loop() -> None:
            while not predicate():
                await asyncio.sleep(0.01)

        await asyncio.wait_for(loop(), 5)

    client = ServiceClient(AppConfig(), find=find, sleep=lambda _s: asyncio.sleep(0.01))
    bridge, _ = _bridge()
    bridge.service = client
    task = None
    try:
        port = await servers[0].start(port=0, background=False)
        current[0] = ServiceInfo(port=port, token=servers[0].token)
        await client.connect()
        task = asyncio.create_task(client.run(bridge.on_event, bridge.report_voice))
        await bridge.join_voice(FakeVoiceChannel())
        await until(lambda: servers[0].bot_in_voice)
        await client.send_chat("yo", chat_id="Companion")
        await until(lambda: bridge.voice.voice_client.log)
        assert bridge.voice.voice_client.log == [FakeTTS.AUDIO] and tts.texts == ["you said: yo"]
        assert await client.get_audio("unknown") is None

        port = await servers[1].start(port=0, background=False)
        current[0] = ServiceInfo(port=port, token=servers[1].token)
        await servers[0].stop()
        await until(lambda: servers[1].bot_in_voice)
        assert servers[1].bot_voice_channel_id == 77
    finally:
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await client.close()
        for server in servers:
            await server.stop()
