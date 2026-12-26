"""Two edges of a call: she starts to speak while someone ends a sentence, and Discord ends the call by itself. Offline."""

from __future__ import annotations

import types
from typing import Any

import pytest

pytest.importorskip("discord")
pytest.importorskip("audioop")

import discord_bot.client as client_module  # noqa: E402
from tests.test_discord_voice_follow import BOT_ID, OUT, World, world  # noqa: E402, F401
from tests.test_discord_voice_receive import libraries, rig  # noqa: E402, F401


@pytest.mark.parametrize(("loud_after", "interrupts"), [(0.0, False), (0.2, False), (0.38, False), (0.5, True)])
async def test_a_sentence_from_before_she_spoke_is_always_heard(rig: Any, loud_after: float, interrupts: bool) -> None:  # noqa: F811
    r = rig(barge_in=True)
    r.hear(5)
    r.client.playing = True  # the answer to an earlier sentence starts
    r.hear(loud_after)
    r.hear(0.1, pcm=bytes(640))
    await r.pause()
    assert len(r.transcribed) == 1 and r.client.playing is not interrupts


async def test_a_short_sound_while_she_speaks_is_still_dropped(rig: Any) -> None:  # noqa: F811
    r = rig(barge_in=True)
    r.hear(1)
    r.client.playing = True
    await r.pause()
    r.hear(0.3)  # begins over her
    await r.pause()
    assert len(r.transcribed) == 1 and r.client.playing


def _thrown_out(world: World) -> None:  # noqa: F811
    """What discord.py does when it is done with a call that Discord ended."""
    world.guild.voice_client.connected = False  # type: ignore[union-attr]
    world.guild.voice_client = None


@pytest.mark.parametrize("event", [True, False])
async def test_whisper_is_freed_when_discord_ends_the_call(
    world: World, monkeypatch: pytest.MonkeyPatch, event: bool  # noqa: F811
) -> None:
    monkeypatch.setattr(client_module, "VOICE_SETTLE_S", 0)
    voice: Any = world.bridge.voice
    await world.move(world.guild.a)
    voice.receiver.whisper._model, voice.muted = object(), True  # noqa: SLF001
    _thrown_out(world)
    world.place(None)
    if event:
        await world.bot.on_voice_state_update(
            types.SimpleNamespace(id=BOT_ID), types.SimpleNamespace(channel=world.guild.a), types.SimpleNamespace(channel=None))
    else:
        await world.follow.reconcile()
    assert world.service.states[-1]["in_voice"] is OUT["in_voice"]
    assert voice.receiver.whisper.loaded is None and voice.voice_client is None and not voice.muted


async def test_a_reconnecting_call_is_left_alone_and_a_mute_survives_the_rejoin(world: World) -> None:  # noqa: F811
    voice: Any = world.bridge.voice
    await world.move(world.guild.a)
    voice.muted = True
    client: Any = world.guild.voice_client
    client.connected = False
    await world.follow.forget_ended_call()
    assert voice.voice_client is client  # discord.py still has it
    _thrown_out(world)
    await world.follow.reconcile()
    assert world.bot_in == "General" and voice.voice_client is not client and voice.muted
