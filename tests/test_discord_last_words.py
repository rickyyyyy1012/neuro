"""What was said just before the end of a call is still heard and answered. Offline: the call and Whisper are fakes."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
import threading
from typing import Any

import pytest

pytest.importorskip("discord")
pytest.importorskip("audioop")

from discord_bot import bridge as bridge_module, voice_receive as receive_module  # noqa: E402
from discord_bot.client import NeuroBot  # noqa: E402
from discord_bot.voice_receive import VoiceReceiver, Whisper  # noqa: E402
from tests.test_discord_outages import _until  # noqa: E402
from tests.test_discord_voice_receive import (  # noqa: E402, F401
    CHAT_ID, LOUD, OWNER_ID, FakeChannel, FakeClient, FakeService, FakeVoiceChannel, Rig, libraries,
)


class SlowWhisper(Whisper):
    """Understands ``says``, one after the other, but only once ``gate`` is open."""

    def __init__(self, *says: str) -> None:
        super().__init__("fake")
        self.says, self.gate, self.started = list(says), threading.Event(), 0

    def load(self) -> Any:
        self._model = self._model or object()
        return self._model

    def __call__(self, _pcm: bytes) -> str:
        self.started += 1
        self.gate.wait(5)
        said = self.says.pop(0)
        if said == "crash":
            raise RuntimeError("model")
        return said


class Call(Rig):
    """A ``Rig`` whose receiver has a ``SlowWhisper``."""

    def __init__(self, *says: str) -> None:
        super().__init__()
        self.whisper = SlowWhisper(*says)
        self.receiver.whisper = self.receiver.transcribe = self.whisper  # type: ignore[assignment]
        self.receiver.start(self.client)

    async def say(self, times: int = 1) -> None:
        for _ in range(times):
            self.hear(1)
            await self.pause()

    def rejoin(self) -> None:
        self.client = FakeClient()
        self.receiver.start(self.client)

    @property
    def heard(self) -> list[str]:
        return [text for _, _, text in self.speech]


@pytest.fixture
def call(monkeypatch: pytest.MonkeyPatch, libraries: None) -> Iterator[Any]:  # noqa: F811
    monkeypatch.setattr(receive_module, "TICK_S", 3600)
    calls: list[Call] = []

    def make(*says: str) -> Call:
        calls.append(Call(*says))
        return calls[-1]

    yield make
    for each in calls:
        each.whisper.gate.set()


async def test_the_last_sentences_are_still_heard_and_then_whisper_is_freed(call: Any) -> None:
    c = call("remind me at nine", "crash", "bye")
    await c.say(3)
    assert c.whisper.started == 1  # the others wait
    c.hear(1)  # still talking: that is lost
    c.receiver.stop()
    assert not c.client.listening
    c.hear(1)
    await c.pause()
    assert c.heard == [] and c.whisper.loaded is not None
    c.whisper.gate.set()
    await _until(lambda: c.whisper.loaded is None)
    assert c.heard == ["remind me at nine", "bye"] and c.whisper.started == 3


async def test_whisper_is_freed_at_once_if_nothing_waits(call: Any) -> None:
    c = call("hello")
    c.whisper.gate.set()
    await c.say()
    c.receiver.stop()
    assert c.heard == ["hello"] and c.whisper.loaded is None


async def test_a_quick_rejoin_keeps_whisper_and_the_order(call: Any) -> None:
    c = call("one", "two", "three")
    await c.say(2)
    c.receiver.stop()
    c.rejoin()
    await c.say()
    assert c.client.listening and c.heard == []
    c.whisper.gate.set()
    await _until(lambda: len(c.heard) == 3)
    await c.settle()
    assert c.heard == ["one", "two", "three"] and c.whisper.loaded is not None
    c.receiver.stop()
    await _until(lambda: c.whisper.loaded is None)


async def test_a_whisper_that_never_ends_is_given_up(
    call: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(receive_module, "FINISH_S", 0.05, raising=False)
    c = call("too late", "fine")
    await c.say()
    c.receiver.stop()
    await _until(lambda: c.whisper.loaded is None)
    assert "took too long" in caplog.text and "too late" not in caplog.text
    c.whisper.gate.set()
    await c.settle()
    c.rejoin()
    await c.say()
    assert c.heard == ["fine"]


async def _bot_in_a_call(monkeypatch: pytest.MonkeyPatch, *says: str) -> tuple[Any, FakeChannel, Any, SlowWhisper]:
    monkeypatch.setattr(receive_module, "TICK_S", 3600)
    service: Any = FakeService()

    async def close() -> None:
        service.up = False

    service.close = close
    bot: Any = NeuroBot(bridge_module.DiscordConfig(guild_id=1, chat_channel_id=CHAT_ID, owner_user_id=OWNER_ID), service)
    bot.bridge.channel = channel = FakeChannel()
    receiver: VoiceReceiver = bot.bridge.voice.receiver
    receiver.whisper = receiver.transcribe = whisper = SlowWhisper(*says)  # type: ignore[assignment]
    await bot.bridge.join_voice(FakeVoiceChannel())
    for _ in range(50):
        receiver.hear(OWNER_ID, "ricky", LOUD)
    receiver._last_frame[OWNER_ID] -= 5  # noqa: SLF001
    receiver.tick()
    await _until(lambda: whisper.started)
    return bot, channel, service, whisper


@pytest.mark.usefixtures("libraries")
async def test_the_answer_to_the_last_sentence_is_only_posted(monkeypatch: pytest.MonkeyPatch) -> None:
    bot, channel, service, whisper = await _bot_in_a_call(monkeypatch, "goodnight")
    assert await bot.bridge.leave_voice() == "left voice"
    whisper.gate.set()
    await _until(lambda: service.sent and channel.sent)
    sent, = service.sent
    assert (sent["text"], sent["source"]) == ("goodnight", "discord-voice")
    await bot.bridge.on_event({"type": "reply", "id": "1", "reply": "Sleep well.", "display": "all", "speak": True,
                               "input_source": "discord-voice", "request_id": sent["request_id"]})
    assert channel.sent == ["**ricky (voice):** goodnight", "Sleep well."] and not bot.bridge._speech_tasks  # noqa: SLF001


@pytest.mark.usefixtures("libraries")
async def test_closing_takes_in_the_last_sentence(monkeypatch: pytest.MonkeyPatch) -> None:
    bot, channel, service, whisper = await _bot_in_a_call(monkeypatch, "goodnight")
    asyncio.get_running_loop().call_later(0.02, whisper.gate.set)
    await bot.close()
    assert [sent["text"] for sent in service.sent] == ["goodnight"] and channel.sent == ["**ricky (voice):** goodnight"]
    assert whisper.loaded is None


@pytest.mark.usefixtures("libraries")
async def test_closing_does_not_wait_for_ever(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bridge_module, "LAST_WORDS_S", 0.05, raising=False)
    bot, channel, service, whisper = await _bot_in_a_call(monkeypatch, "too late")
    try:
        async with asyncio.timeout(2):
            await bot.close()
        assert whisper.loaded is None
    finally:
        whisper.gate.set()
    await asyncio.sleep(0.05)
    assert service.sent == [] and channel.sent == []
