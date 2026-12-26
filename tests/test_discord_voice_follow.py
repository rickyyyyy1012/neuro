"""Phase 16: the bot follows its owner in and out of voice. Offline: Discord, the clock and the service are fakes."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
import types
from typing import Any

import pytest

discord = pytest.importorskip("discord")

from core.config import load_config, save_config  # noqa: E402
from discord_bot.client import NeuroBot  # noqa: E402
from discord_bot.config import DiscordConfig, load_discord_config  # noqa: E402
from discord_bot.voice_follow import RECONCILE_S, RECONNECT_S, RETRY_S, VoiceFollow  # noqa: E402
from tests.test_discord_voice import FakeService, FakeVoiceClient  # noqa: E402

GUILD_ID, CHAT_ID, OWNER_ID, BOT_ID = 1, 42, 7, 999
OUT = {"in_voice": False, "muted": False, "channel_id": None}


def in_call(channel_id: int, muted: bool = False) -> dict[str, Any]:
    return {"in_voice": True, "muted": muted, "channel_id": channel_id}


class VoiceClient(FakeVoiceClient):
    async def disconnect(self, *, force: bool = False) -> None:
        await super().disconnect(force=force)
        self.channel.guild.voice_client = None


class Channel:
    def __init__(self, guild: Guild, channel_id: int, name: str, kind: Any = discord.ChannelType.voice) -> None:
        self.guild, self.id, self.name, self.type = guild, channel_id, name, kind
        self.allowed = types.SimpleNamespace(connect=True, speak=True)
        self.connects = 0
        self.gate: asyncio.Event | None = None  # connecting waits for it

    def permissions_for(self, _member: Any) -> Any:
        return self.allowed

    async def connect(self, **_options: Any) -> VoiceClient:
        self.connects += 1
        if self.guild.voice_client is not None:
            raise discord.ClientException("Already connected to a voice channel.")
        self.guild.voice_client = client = VoiceClient(self)
        if self.gate is not None:
            await self.gate.wait()
        return client


class Guild:
    def __init__(self, guild_id: int = GUILD_ID) -> None:
        self.id, self.me = guild_id, "me"
        self.voice_client: VoiceClient | None = None
        self.a, self.b = Channel(self, 77, "General"), Channel(self, 78, "Games")
        self.afk_channel = Channel(self, 79, "AFK")
        self.stage = Channel(self, 80, "Stage", discord.ChannelType.stage_voice)
        self.members: dict[int, Any] = {}

    def get_member(self, user_id: int) -> Any | None:
        return self.members.get(user_id)


class World:
    """A bot in a server. ``place`` changes where someone is, ``move`` also sends the event."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, **config: Any) -> None:
        self.guild, self.service, self.now = Guild(), FakeService(), 1000.0
        self.guilds = [self.guild]
        monkeypatch.setattr(NeuroBot, "guilds", property(lambda _bot: self.guilds))
        settings = {"guild_id": GUILD_ID, "chat_channel_id": CHAT_ID, "owner_user_id": OWNER_ID, **config}
        self.bot = NeuroBot(DiscordConfig(**settings), self.service)  # type: ignore[arg-type]
        self.bridge, self.follow = self.bot.bridge, self.bot.bridge.follow
        self.bridge.channel, self.bridge.bot_user_id = types.SimpleNamespace(send=self._no_posts), BOT_ID
        self.follow._clock = lambda: self.now

    @staticmethod
    async def _no_posts(text: str) -> None:
        raise AssertionError(f"posted {text!r}")

    def place(self, channel: Channel | None, user_id: int = OWNER_ID, guild: Guild | None = None) -> tuple[Any, Any, Any]:
        guild = guild or self.guild
        old = guild.members.pop(user_id, None)
        member = types.SimpleNamespace(id=user_id, voice=types.SimpleNamespace(channel=channel))
        if channel is not None:
            guild.members[user_id] = member
        return member, types.SimpleNamespace(channel=old.voice.channel if old else None), member.voice

    async def move(self, channel: Channel | None, user_id: int = OWNER_ID, guild: Guild | None = None) -> None:
        await self.bot.on_voice_state_update(*self.place(channel, user_id, guild))

    @property
    def bot_in(self) -> str | None:
        channel = self.bridge.voice.channel
        return channel.name if channel is not None else None

    async def answers(self, user_id: int, on: bool) -> list[str]:
        said: list[str] = []

        async def respond(text: str) -> None:
            said.append(text)

        await self.bridge.set_auto_voice(types.SimpleNamespace(id=user_id), on, respond)
        return said


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    return World(monkeypatch)


# ------------------------------------------------------------- the owner's events


async def test_the_bot_joins_moves_and_leaves_with_the_owner(world: World) -> None:
    guild = world.guild
    await world.move(guild.a)
    assert world.bot_in == "General" and world.service.states == [in_call(77)]
    first = guild.voice_client
    await world.move(guild.b)
    assert first.log == ["disconnect"] and world.bot_in == "Games"
    assert world.service.states[1:] == [OUT, in_call(78)]
    world.place(guild.b, user_id=8)  # a friend stays behind
    await world.move(None)
    assert world.bot_in is None and guild.voice_client is None and world.service.states[-1] == OUT


async def test_events_that_change_nothing(world: World) -> None:
    await world.move(world.guild.a, user_id=8)  # somebody else
    assert world.bot_in is None
    await world.move(world.guild.a)
    await world.move(world.guild.a)  # the owner mutes themselves: before and after are the same channel
    await world.follow.owner_moved(None, world.guild.a)  # a second event for the same join
    await world.move(world.guild.b, user_id=8)
    await world.move(None, user_id=8)
    assert world.guild.a.connects == 1 and world.service.states == [in_call(77)]


@pytest.mark.parametrize("config", [{"auto_voice": False}, {"voice_enabled": False}, {"owner_user_id": 0}])
async def test_switched_off(monkeypatch: pytest.MonkeyPatch, config: dict[str, Any]) -> None:
    world = World(monkeypatch, **config)
    await world.move(world.guild.a)
    await world.follow.reconcile()
    assert world.bot_in is None and world.service.states == []
    await world.bridge.join_voice(world.guild.a)
    await world.move(None)
    assert world.bot_in == ("General" if world.bot.config.voice_enabled else None)  # /join is not undone


async def test_afk_and_stage_channels_are_not_joined(world: World) -> None:
    for channel in (world.guild.afk_channel, world.guild.stage):
        await world.move(channel)
        await world.follow.reconcile()
        assert channel.connects == 0 and world.bot_in is None
    await world.move(world.guild.a)
    await world.move(world.guild.afk_channel)
    assert world.bot_in == "General"  # waits there
    await world.move(None)
    assert world.bot_in is None


async def test_other_servers_are_ignored(world: World) -> None:
    other = Guild(2)
    world.guilds.append(other)
    await world.move(other.a, guild=other)
    await world.follow.reconcile()
    assert other.a.connects == 0
    await world.bridge.join_voice(world.guild.a)
    await world.move(None, guild=other)
    assert world.bot_in == "General"


async def test_the_owner_leaves_or_moves_on_while_the_bot_is_still_connecting(world: World) -> None:
    guild = world.guild
    for goes_to, ends_in in ((guild.b, "Games"), (None, None)):
        guild.a.gate = asyncio.Event()
        joining = asyncio.create_task(world.move(guild.a))
        await asyncio.sleep(0)
        moving = asyncio.create_task(world.move(goes_to))
        await asyncio.sleep(0)
        guild.a.gate.set()
        await asyncio.gather(joining, moving)
        assert world.bot_in == ends_in
        await world.move(None)


async def test_a_move_keeps_vmute(world: World) -> None:
    await world.move(world.guild.a)
    await world.bridge.toggle_voice_mute()
    await world.move(world.guild.b)
    assert world.service.states[-1] == in_call(78, muted=True)
    await world.move(None)
    await world.move(world.guild.a)
    assert world.service.states[-1] == in_call(77)  # leaving clears it, like /leave


async def test_a_lost_connection_is_left_to_discord_py(world: World) -> None:
    await world.move(world.guild.a)
    client = world.guild.voice_client
    client.connected = False  # discord.py keeps guild.voice_client while it reconnects
    await world.follow.reconcile()
    world.now += RECONCILE_S
    await world.follow.reconcile()
    assert client.log == [] and world.guild.a.connects == 1
    client.connected = True
    states = len(world.service.states)
    await world.follow.reconcile()
    await world.follow.reconcile()
    assert world.bot_in == "General" and world.service.states[states:] == [in_call(77)]  # said once


async def test_a_connection_that_stays_lost_is_replaced(world: World) -> None:
    await world.move(world.guild.a)
    client = world.guild.voice_client
    client.connected = False
    await world.follow.reconcile()
    world.now += RECONNECT_S
    await world.follow.reconcile()
    assert client.log == ["disconnect"] and world.bot_in == "General" and world.guild.a.connects == 2


async def test_the_owner_moves_on_while_the_connection_is_lost(world: World) -> None:
    await world.move(world.guild.a)
    world.guild.voice_client.connected = False
    await world.move(world.guild.b)
    assert world.bot_in == "Games"


# ------------------------------------------------------------- /join and /leave


async def test_leave_keeps_the_bot_out_until_the_owner_moves(world: World) -> None:
    guild = world.guild
    await world.move(guild.a)
    assert await world.bridge.leave_voice() == "left voice"
    assert world.follow.suppressed_owner_channel_id == 77
    await world.follow.reconcile()
    assert world.bot_in is None and "paused" in await world.bridge.voice_status_text()
    await world.move(None)
    await world.move(guild.a)  # left and came back
    assert world.bot_in == "General"
    await world.bridge.leave_voice()
    await world.move(guild.b)  # changed channel
    assert world.bot_in == "Games"


async def test_leave_while_the_bot_is_still_connecting(world: World) -> None:
    gate = world.guild.a.gate = asyncio.Event()
    joining = asyncio.create_task(world.move(world.guild.a))
    await asyncio.sleep(0)
    leaving = asyncio.create_task(world.bridge.leave_voice())
    await asyncio.sleep(0)
    gate.set()
    await asyncio.gather(joining, leaving)
    await world.follow.reconcile()
    assert world.bot_in is None and world.service.states[-1] == OUT


async def test_join_ends_the_suppression(world: World) -> None:
    await world.move(world.guild.a)
    await world.bridge.leave_voice()
    await world.bridge.join_voice(world.guild.a)
    assert world.follow.suppressed_owner_channel_id is None
    world.guild.voice_client.connected, world.guild.voice_client = False, None  # kicked: it comes back again
    await world.follow.reconcile()
    assert world.bot_in == "General"


async def test_join_to_another_channel_is_not_undone(world: World) -> None:
    guild = world.guild
    await world.move(guild.a)
    await world.bridge.leave_voice()
    await world.bridge.join_voice(guild.b)
    await world.follow.reconcile()
    assert world.bot_in == "Games"
    await world.move(guild.afk_channel)
    await world.move(guild.a)
    assert world.bot_in == "General"


async def test_a_bot_that_was_sent_to_friends_stays(world: World) -> None:
    await world.bridge.join_voice(world.guild.b)
    await world.follow.reconcile()  # the owner is not in voice
    assert world.bot_in == "Games"


# ------------------------------------------------------------- the timer


async def test_the_owner_is_already_in_voice_when_the_bot_starts(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    async def fetch_channel(_bot: Any, _channel_id: int) -> Any:
        return world.bridge.channel

    async def nothing(*_args: Any) -> None:
        return None

    async def for_ever(*_args: Any) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(NeuroBot, "fetch_channel", fetch_channel)
    monkeypatch.setattr(world.service, "connect", nothing, raising=False)
    monkeypatch.setattr(world.service, "run", for_ever, raising=False)
    world.place(world.guild.a)
    await world.bot.on_ready()
    await asyncio.sleep(0.01)
    assert world.bot_in == "General"
    await world.bot.close()
    assert world.bot_in is None and world.guild.voice_client is None
    await world.move(world.guild.b)  # an event that comes in while closing
    assert world.bot_in is None


async def test_the_timer_notices_what_no_event_told(world: World) -> None:
    ticks: asyncio.Queue[None] = asyncio.Queue()
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)
        await ticks.get()

    async def tick() -> None:
        ticks.put_nowait(None)
        await asyncio.sleep(0.01)

    world.follow._sleep = sleep
    world.follow.start()
    await tick()
    assert world.bot_in is None
    world.place(world.guild.a)
    await tick()
    assert world.bot_in == "General"
    world.guild.voice_client.connected, world.guild.voice_client = False, None  # kicked
    await tick()
    assert world.bot_in == "General" and world.guild.a.connects == 2
    broken, world.follow.find_owner = world.follow.find_owner, lambda: 1 / 0
    await tick()
    world.follow.find_owner = broken
    world.place(world.guild.b)
    await tick()  # one bad check did not end it
    assert world.bot_in == "Games" and set(slept) == {RECONCILE_S}
    await world.follow.stop()


async def test_a_refused_channel_is_retried_slowly_and_logged_once(world: World, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING, "discord_bot")
    tried: list[float] = []
    channel = world.guild.b
    channel.allowed.connect = False
    channel.permissions_for = lambda _me: (tried.append(world.now), channel.allowed)[1]
    await world.move(world.guild.a)
    await world.move(channel)
    assert world.bot_in is None and world.service.states[-1] == OUT  # the owner is not in the old channel either
    for _ in range(6):
        world.now += RETRY_S / 3
        await world.follow.reconcile()
    assert tried == [1000.0, 1000.0 + RETRY_S, 1000.0 + 2 * RETRY_S]
    logged = [record.getMessage() for record in caplog.records if record.name == "discord_bot.voice_follow"]
    assert len(logged) == 1 and "I need the Connect permission in Games" in logged[0]
    await world.move(world.guild.a)  # only that channel is left alone
    assert world.bot_in == "General"
    channel.allowed.connect = True
    world.now += RETRY_S
    await world.move(channel)
    assert world.bot_in == "Games"


# ------------------------------------------------------------- /autovoice, /vcstatus, settings


async def test_autovoice_command(world: World) -> None:
    await world.move(world.guild.a)
    assert await world.answers(8, False) == ["Only my owner can change auto voice."] and world.follow.enabled
    assert await world.answers(OWNER_ID, False) == ["auto voice off"]
    assert await world.bridge.voice_status_text() == "in General; auto voice off"
    await world.move(world.guild.b)
    await world.follow.reconcile()
    assert world.bot_in == "General"
    assert await world.answers(OWNER_ID, True) == ["auto voice on"]
    assert world.bot_in == "Games"  # at once, not at the next event


async def test_autovoice_cannot_be_turned_on_without_voice(monkeypatch: pytest.MonkeyPatch) -> None:
    world = World(monkeypatch, voice_enabled=False, auto_voice=False)
    assert await world.answers(OWNER_ID, True) == ["voice disabled"] and not world.follow.enabled


async def test_autovoice_is_registered(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    assert world.bot.intents.voice_states
    calls: list[tuple[int, bool]] = []

    async def record(user: Any, on: bool, _respond: Any) -> None:
        calls.append((user.id, on))

    async def nothing(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(world.bridge, "set_auto_voice", record)
    group = world.bot.tree.get_command("autovoice")
    interaction = types.SimpleNamespace(
        channel_id=CHAT_ID, user=types.SimpleNamespace(id=OWNER_ID), followup=types.SimpleNamespace(send=nothing), extras={},
        response=types.SimpleNamespace(defer=nothing, send_message=nothing),
    )
    for name in ("on", "off"):
        await group.get_command(name).callback(interaction)
    assert calls == [(OWNER_ID, True), (OWNER_ID, False)]


def test_the_config_key(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text("[discord]\nguild_id = 1\n", encoding="utf-8")
    assert load_discord_config(path).auto_voice is True
    running = load_config(path)
    path.write_text("[discord]\nguild_id = 1\nauto_voice = false\n", encoding="utf-8")
    save_config(running, path)  # a terminal that started before the edit
    assert load_discord_config(path).auto_voice is False
    assert VoiceFollow(load_discord_config(path), None, None).enabled is False  # type: ignore[arg-type]
