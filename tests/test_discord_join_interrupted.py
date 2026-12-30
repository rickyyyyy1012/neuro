"""A join that does not end as it should leaves nothing behind that keeps the bot out of voice. Offline: Discord is a fake."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import pytest

discord = pytest.importorskip("discord")

from discord_bot import voice as voice_module, voice_follow as follow_module  # noqa: E402
from discord_bot.voice_follow import RETRY_S  # noqa: E402
from tests.test_discord_outages import _until  # noqa: E402
from tests.test_discord_voice_follow import Channel, VoiceClient, World, world  # noqa: E402, F401


def _moved_while_joining(world: World, into: Channel, *, works: bool | None = True) -> None:  # noqa: F811
    """What discord.py 2.7.1 does when the bot is dragged to ``into`` while it joins the first channel: it cancels the attempt that
    ``connect`` waits for, and goes on with another one by itself. That one ``works``, fails, or (None) never ends."""
    channel, real = world.guild.a, world.guild.a.connect

    async def connect(**options: Any) -> Any:
        client = await real(**options)
        client.connected, client.channel = False, into
        channel.connect = real  # type: ignore[method-assign]

        def settled() -> None:
            if works:
                client.connected = True
            elif works is False:
                world.guild.voice_client = None

        asyncio.get_running_loop().call_later(0.01, settled)
        raise asyncio.CancelledError

    channel.connect = connect  # type: ignore[method-assign]


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(voice_module, "MOVED_CHECK_S", 0.001, raising=False)


async def test_a_bot_that_is_moved_while_it_joins_is_in_the_other_call_and_comes_back(
    world: World, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    monkeypatch.setattr(follow_module, "RECONCILE_S", 0.01)
    guild = world.guild
    _moved_while_joining(world, guild.b)
    world.place(guild.a)
    world.follow.start()
    await _until(lambda: guild.voice_client is not None)
    first = guild.voice_client
    await _until(lambda: world.bot_in == "General")  # the owner is there
    assert first.log == ["disconnect"] and not world.follow._task.done()  # type: ignore[union-attr]  # noqa: SLF001
    assert await world.bridge.leave_voice() == "left voice" and guild.voice_client is None
    assert await world.bridge.join_voice(guild.b) == "joined Games"
    await world.follow.stop()


@pytest.mark.parametrize("works", [False, None])
async def test_a_move_that_goes_wrong_is_a_failed_join(
    world: World, monkeypatch: pytest.MonkeyPatch, works: bool | None  # noqa: F811
) -> None:
    monkeypatch.setattr(voice_module, "MOVED_S", 0.05, raising=False)
    guild = world.guild
    _moved_while_joining(world, guild.b, works=works)
    await world.move(guild.a)
    assert guild.voice_client is None and world.bot_in is None
    world.now += RETRY_S
    await world.follow.reconcile()
    assert world.bot_in == "General"


async def test_a_join_by_hand_says_what_went_wrong(world: World) -> None:  # noqa: F811
    _moved_while_joining(world, world.guild.b, works=False)
    said = await world.bridge.join_voice(world.guild.a)
    assert said.startswith("I couldn't join General") and "moved" in said
    assert await world.bridge.join_voice(world.guild.a) == "joined General"
    await world.bridge.leave_voice()
    _moved_while_joining(world, world.guild.b)
    assert await world.bridge.join_voice(world.guild.a) == "joined Games"


@pytest.mark.parametrize("error", [asyncio.TimeoutError(), OSError(), discord.ClientException("4014"), ValueError()])
async def test_no_failure_leaves_a_client_behind(world: World, error: Exception) -> None:  # noqa: F811
    channel, real = world.guild.a, world.guild.a.connect

    async def connect(**options: Any) -> Any:
        (await real(**options)).connected = False
        raise error

    channel.connect = connect  # type: ignore[method-assign]
    if isinstance(error, ValueError):
        with pytest.raises(ValueError):
            await world.move(channel)
    else:
        await world.move(channel)
    assert world.guild.voice_client is None
    await world.move(world.guild.b)
    assert world.bot_in == "Games"


async def test_a_connection_that_discord_py_repairs_is_left_alone(world: World) -> None:  # noqa: F811
    await world.move(world.guild.a)
    client = world.guild.voice_client
    client.connected = False  # type: ignore[union-attr]
    assert "Already connected" in await world.bridge.join_voice(world.guild.a)
    assert client.log == [] and world.guild.voice_client is client  # type: ignore[union-attr]


async def test_closing_while_the_bot_joins_stays_a_cancellation(world: World) -> None:  # noqa: F811
    world.guild.a.gate = asyncio.Event()
    world.place(world.guild.a)
    world.follow.start()
    task: Any = world.follow._task  # noqa: SLF001
    await _until(lambda: world.guild.voice_client)
    async with asyncio.timeout(1):
        await world.follow.stop()
    assert task.cancelled() and world.guild.voice_client is None


async def test_a_client_that_does_not_let_go_holds_up_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture  # noqa: F811
) -> None:
    caplog.set_level(logging.WARNING)
    monkeypatch.setattr(voice_module, "CLEAN_UP_S", 0.01, raising=False)

    async def hangs(_client: Any, *, force: bool) -> None:
        world.guild.voice_client = None  # discord.py takes it out, however its goodbye ends
        await asyncio.Event().wait()

    monkeypatch.setattr(VoiceClient, "disconnect", hangs)
    channel, real = world.guild.a, world.guild.a.connect

    async def connect(**options: Any) -> Any:
        await real(**options)
        raise OSError("secret")

    channel.connect = connect  # type: ignore[method-assign]
    async with asyncio.timeout(1):
        await world.move(channel)
    assert "TimeoutError" in caplog.text
