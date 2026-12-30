"""What is said in a call goes to the service before Discord has its transcript, and that still stands before the answer. Offline."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

pytest.importorskip("discord")
pytest.importorskip("audioop")

from discord_bot import bridge_screen as screen_part, messages as messages_module  # noqa: E402
from tests.test_discord_bot import FakePosted  # noqa: E402
from tests.test_discord_outages import _until  # noqa: E402
from tests.test_discord_voice_receive import OWNER_ID, FakeChannel, FakeVoiceChannel, _bridge  # noqa: E402

SAID = "**ricky (voice):** "


class SlowChannel(FakeChannel):
    """Takes a transcript only once ``gate`` is open, or refuses it for good."""

    def __init__(self, error: Exception | None = None) -> None:
        super().__init__()
        self.gate, self.error, self.posted = asyncio.Event(), error, []

    async def send(self, text: str, **_kw: Any) -> Any:
        if text.startswith(SAID):
            await self.gate.wait()
            if self.error is not None:
                raise self.error
        self.sent.append(text)
        self.posted.append(FakePosted())
        return self.posted[-1]


def _slow(error: Exception | None = None, **config: Any) -> tuple[Any, SlowChannel, Any]:
    bridge, _, service = _bridge(**config)
    bridge.channel = channel = SlowChannel(error)
    return bridge, channel, service


async def _say(bridge: Any, *texts: str) -> None:
    for text in texts:
        async with asyncio.timeout(1):
            await bridge.on_speech(OWNER_ID, "ricky", text)


def _event(service: Any, number: int, kind: str = "reply", **extra: Any) -> dict[str, Any]:
    answer = {"reply": "fine"} if kind == "reply" else {"error": "GeminiError"}
    return {"type": kind, "id": "1", "display": "all", "input_source": "discord-voice",
            "request_id": service.sent[number]["request_id"], **answer, **extra}


async def test_a_slow_post_holds_up_no_turn_and_stands_before_the_answer() -> None:
    bridge, channel, service = _slow()
    await _say(bridge, "how are you?", "and the weather?")
    assert [sent["text"] for sent in service.sent] == ["how are you?", "and the weather?"] and channel.sent == []
    spoken: list[str] = []

    async def speak(reply_id: str, *_args: Any, **_kw: Any) -> None:
        spoken.append(reply_id)

    bridge._speak_reply, bridge.voice.voice_client = speak, FakeVoiceChannel().client  # noqa: SLF001
    bridge.voice.voice_client.channel = FakeVoiceChannel()
    answer = asyncio.create_task(bridge.on_event(_event(service, 1, merged=[service.sent[0]["request_id"]], react="👍", speak=True)))
    await _until(lambda: spoken)  # her voice waits for nothing
    await asyncio.sleep(0.01)
    assert channel.sent == [] and not answer.done()
    channel.gate.set()
    await answer
    assert channel.sent == [SAID + "how are you?", SAID + "and the weather?", "fine"]
    assert [posted.reactions for posted in channel.posted] == [[], ["👍"], []]  # on what was said, as with a typed message
    bridge.stop_all_typing()


@pytest.mark.parametrize("kind", ["reply", "error"])
@pytest.mark.parametrize("error", [ConnectionResetError(), RuntimeError("closed")])
async def test_a_failed_post_costs_neither_the_turn_nor_the_answer(
    monkeypatch: pytest.MonkeyPatch, kind: str, error: Exception
) -> None:
    monkeypatch.setattr(messages_module, "SEND_RETRIES_S", (0,))
    bridge, channel, service = _slow(error)
    await _say(bridge, "hello?")
    channel.gate.set()
    await bridge.on_event(_event(service, 0, kind))
    assert len(service.sent) == len(channel.sent) == 1 and not bridge._transcripts  # noqa: SLF001
    bridge.stop_all_typing()


async def test_without_a_service_the_transcript_still_comes_first() -> None:
    bridge, channel, service = _slow()
    service.up = False
    said = asyncio.create_task(bridge.on_speech(OWNER_ID, "ricky", "hello?"))
    await asyncio.sleep(0.01)
    channel.gate.set()
    await said
    assert channel.sent[0] == SAID + "hello?" and "isn't reachable" in channel.sent[1] and len(channel.sent) == 2


async def test_a_turn_with_the_screen_waits_for_the_picture_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(screen_part, "capture_primary_png", lambda: b"\x89PNG")
    bridge, channel, service = _slow()
    await _say(bridge, "look at my screen")
    assert service.sent[0]["image"] == (b"\x89PNG", "image/png") and channel.sent == []
    channel.gate.set()
    await _until(lambda: channel.sent)
    bridge.stop_all_typing()


async def test_closing_waits_a_moment_for_the_transcript() -> None:
    bridge, channel, _ = _slow()
    await _say(bridge, "goodnight")
    asyncio.get_running_loop().call_later(0.02, channel.gate.set)
    await bridge.finish_speech()
    assert channel.sent == [SAID + "goodnight"]
    bridge.stop_all_typing()
