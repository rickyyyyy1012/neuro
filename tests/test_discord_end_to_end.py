"""The real service, brain, client and bot together; only Discord and the model are fakes.

Whatever happens in between, every message gets one answer, and "typing…" ends.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
import types
from typing import Any

import pytest

discord = pytest.importorskip("discord")

from core.brain import CompanionBrain  # noqa: E402
from core.companion_service import CompanionService  # noqa: E402
from core.config import AppConfig  # noqa: E402
from core.fakes import FakeTTS  # noqa: E402
from core.history import ChatHistory  # noqa: E402
from core.service_link import ServiceInfo  # noqa: E402
from discord_bot import bridge as bridge_module  # noqa: E402
from discord_bot.bridge import ERROR_TEXT, KEPT  # noqa: E402
from discord_bot.client import NeuroBot  # noqa: E402
from discord_bot.config import DiscordConfig  # noqa: E402
from discord_bot.service_client import ServiceClient, ServiceUnavailable  # noqa: E402
from providers.gemini import GeminiBlockedError, PromptBudgetExceeded  # noqa: E402
from tests.test_discord_bot import BOT_ID, CHANNEL_ID, OWNER_ID, FakeChannel, _message  # noqa: E402


class Model:
    """Says "answer 1", "answer 2", ... while ``gate`` is open. The next answers can be errors instead."""

    def __init__(self) -> None:
        self.asked: list[str] = []  # the last message of every prompt
        self.prompts: list[str] = []
        self.answers = 0
        self.gate = asyncio.Event()
        self.gate.set()
        self.errors: list[Exception | None] = []
        self.life = 0  # counts the services that were killed: what they asked is never answered

    async def generate_json(self, _system: Any, contents: Any, _schema: Any, image: Any = None, *, source: str = "chat") -> Any:
        texts = [part.get("text", "") for content in contents for part in content["parts"]]
        self.asked.append(texts[-1])
        self.prompts.append("\n".join(texts))
        life = self.life
        await self.gate.wait()
        if life != self.life:
            await asyncio.Event().wait()
        await asyncio.sleep(0.03)  # no model is so fast that quick messages come after its answer
        if self.errors and (error := self.errors.pop(0)) is not None:
            raise error
        self.answers += 1
        return {"reply": f"answer {self.answers}", "mood_delta": {"energy": 0, "mischief": 0}, "new_memory": None, "react": None}


class Room(FakeChannel):
    """A channel that remembers what was said in it, in order."""

    async def send(self, text: str, *, nonce: str | None = None, **options: Any) -> Any:
        posted = await super().send(text, nonce=nonce, **options)
        self.past.append(_message(text, channel=self, author_id=BOT_ID, bot=True, content=text))
        return posted


class World:
    def __init__(self, root: Path) -> None:
        self.root, self.room, self.model = root, Room(), Model()
        self.service: CompanionService | None = None
        self.bot: NeuroBot | None = None

    async def start_service(self) -> None:
        config = AppConfig()
        history = ChatHistory(self.root / "history")
        brain = CompanionBrain(config, self.model, history, None, mood_path=self.root / "memory" / "mood.json")
        self.service = CompanionService(config, brain, FakeTTS(), history=history)
        await self.service.start(port=0, background=False)

    async def stop_service(self) -> None:
        service, self.service = self.service, None
        self.model.life += 1
        if service is not None:
            await service.stop()

    async def start_bot(self, listener: Any = None) -> None:
        async def find(_config: AppConfig) -> ServiceInfo | None:
            return ServiceInfo(port=self.service.port, token=self.service.token) if self.service is not None else None

        async def pause(_delay: float) -> None:
            await asyncio.sleep(0.005)

        async def fetch_channel(_channel_id: int) -> Room:
            return self.room

        config = DiscordConfig(guild_id=1, chat_channel_id=CHANNEL_ID, owner_user_id=OWNER_ID)
        self.bot = bot = NeuroBot(config, ServiceClient(AppConfig(), find=find, sleep=pause))
        bot.fetch_channel = fetch_channel  # type: ignore[method-assign, assignment]
        bot.bridge.follow.start = lambda: None  # type: ignore[method-assign]
        bot._connection.user = discord.Object(BOT_ID)  # type: ignore[assignment]  # noqa: SLF001
        if listener is not None:
            bot.add_listener(listener)
        await bot.on_ready()

    async def stop_bot(self) -> None:
        bot, self.bot = self.bot, None
        if bot is not None:
            await bot.close()

    async def say(self, text: str) -> None:
        """The user writes it. Without a bot it only stays in the channel."""
        self.room.past.append(message := _message(text, channel=self.room))
        if self.bot is not None:
            await self.bot.on_message(message)

    async def react(self, emoji: str) -> None:
        said = types.SimpleNamespace(author=discord.Object(BOT_ID), content="answer 1")
        self.room.messages[1] = said
        await self.bot.on_raw_reaction_add(types.SimpleNamespace(  # type: ignore[union-attr, arg-type]
            user_id=OWNER_ID, channel_id=CHANNEL_ID, message_id=1, member=None, emoji=emoji))

    async def until(self, predicate: Any) -> None:
        async with asyncio.timeout(5):
            while not predicate():
                await asyncio.sleep(0.002)

    async def thinks(self, times: int) -> None:
        await self.until(lambda: len(self.model.asked) >= times)

    async def answered(self, count: int) -> list[str]:
        """What the bot has posted, once there are ``count`` messages and time for one too many."""
        await self.until(lambda: len(self.room.sent) >= count)
        await asyncio.sleep(0.1)
        await self.until(lambda: self.room.typing_now == 0)
        return self.room.sent


@pytest.fixture
async def world(tmp_path: Path) -> AsyncIterator[World]:
    world = World(tmp_path)
    await world.start_service()
    yield world
    world.model.gate.set()
    await world.stop_bot()
    await world.stop_service()


async def test_quick_messages_get_one_answer(world: World) -> None:
    await world.start_bot()
    world.model.gate.clear()
    await world.say("one")
    await world.thinks(1)
    await world.say("two")
    await world.say("three")
    await world.until(lambda: world.model.asked[-1].endswith("one\ntwo\nthree"))
    world.model.gate.set()
    assert await world.answered(1) == ["answer 1"]


async def test_emojis_do_not_split_quick_messages_nor_make_her_busy(world: World) -> None:
    await world.start_bot()
    world.model.gate.clear()
    await world.say("one")
    await world.thinks(1)
    for emoji in "abcdefg":
        await world.react(emoji)
    await world.say("two")
    await asyncio.sleep(0.05)
    world.model.gate.set()
    assert await world.answered(1) == ["answer 1"]
    assert world.model.asked[-1].endswith("one\ntwo")


async def test_a_service_that_is_restarted_answers_quick_messages_once(world: World) -> None:
    await world.start_bot()
    world.model.gate.clear()
    for text in ("one", "two", "three"):
        await world.say(text)
    await world.thinks(1)
    await world.stop_service()
    await world.until(lambda: not world.bot.service.connected)  # type: ignore[union-attr]
    world.model.gate.set()
    await world.start_service()
    assert await world.answered(1) == ["answer 1"]
    assert world.model.asked[-1].endswith("one\ntwo\nthree")


async def test_a_bot_that_is_restarted_while_she_thinks_posts_one_answer(world: World) -> None:
    await world.start_bot()
    world.model.gate.clear()
    await world.say("one")
    await world.thinks(1)
    await world.say("two")  # waits, or is part of it
    await world.stop_bot()
    await world.say("three")
    await world.start_bot()
    await asyncio.sleep(0.05)
    world.model.gate.set()
    assert await world.answered(1) == ["answer 1"]
    assert world.model.asked[-1].endswith("one\ntwo\nthree")


async def test_what_waits_when_the_bot_goes_is_not_taken_for_the_terminals(world: World) -> None:
    await world.start_bot()
    world.model.gate.clear()
    await world.service._busy.acquire()  # type: ignore[union-attr]  # noqa: SLF001 - she is at something else
    await world.say("one")
    await asyncio.sleep(0.02)
    await world.stop_bot()
    await world.start_bot()
    world.service._busy.release()  # type: ignore[union-attr]  # noqa: SLF001
    world.model.gate.set()
    assert await world.answered(1) == ["answer 1"]


async def test_a_connection_that_broke_costs_no_answer(world: World) -> None:
    await world.start_bot()
    world.model.gate.clear()
    await world.say("one")
    await world.thinks(1)
    await world.bot.service._ws.close()  # type: ignore[union-attr]  # noqa: SLF001
    await world.until(lambda: not world.service.discord_connected())  # type: ignore[union-attr]
    world.model.gate.set()
    assert await world.answered(1) == ["answer 1"]


@pytest.mark.parametrize("error", [GeminiBlockedError("no"), PromptBudgetExceeded("too long")])
async def test_a_message_that_can_never_be_answered_does_not_spoil_the_next(world: World, error: Exception) -> None:
    await world.start_bot()
    world.model.errors = [error]
    await world.say("bad")
    assert await world.answered(1) == [ERROR_TEXT[type(error).__name__]]  # and no promise to read it later
    await world.say("good")
    assert await world.answered(2) == [ERROR_TEXT[type(error).__name__], "answer 1"]
    assert "bad" not in world.model.prompts[-1]
    await world.stop_bot()
    await world.start_bot()
    assert len(await world.answered(2)) == 2


async def test_a_message_that_timed_out_is_found_again_by_the_next_bot(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("core.companion_service.TURN_TIMEOUT_S", 0.05)
    await world.start_bot()
    world.model.gate.clear()
    await world.say("one")
    assert await world.answered(1) == [ERROR_TEXT["timeout"] + KEPT]
    monkeypatch.undo()  # a busy PC may need longer than that for the next one
    world.model.gate.set()
    await world.stop_bot()
    await world.start_bot()  # the new bot has not kept it, but finds it again: what it was told is no answer
    assert (await world.answered(2))[1:] == ["answer 1"]
    await world.say("two")
    assert (await world.answered(3))[2:] == ["answer 2"]
    assert world.model.asked == ["one", "one", "two"]


async def test_after_no_answer_a_restarted_service_is_not_asked_again(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bridge_module, "TYPING_TIMEOUT_S", 0.05)
    await world.start_bot()
    world.model.gate.clear()
    await world.say("one")
    assert await world.answered(1) == [bridge_module.NO_ANSWER]
    await world.stop_service()
    world.model.gate.set()
    await world.start_service()
    await world.until(lambda: world.bot.service.connected)  # type: ignore[union-attr]
    assert await world.answered(1) == [bridge_module.NO_ANSWER]


async def test_missed_messages_are_looked_for_again_if_the_service_did_not_say_what_it_has(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fails(*_args: Any) -> Any:
        raise ServiceUnavailable("HTTP 500")

    await world.say("one")
    with monkeypatch.context() as patch:
        patch.setattr(ServiceClient, "get_json", fails)
        await world.start_bot()
    assert world.room.sent == []
    await world.bot.on_ready()  # type: ignore[union-attr]  # a new session
    assert await world.answered(1) == ["answer 1"]


async def test_a_voice_note_that_was_answered_is_not_heard_again(world: World) -> None:
    """Its answer was deleted. The features come before the bridge, but not before that question."""
    heard: list[Any] = []

    async def takes(message: Any) -> bool:
        heard.append(message)
        return True

    await world.say("")
    world.room.past[-1].attachments = [types.SimpleNamespace(filename="voice-message.ogg", content_type="audio/ogg", size=5)]
    world.service.history.append(world.service.history.create_chat("Companion"), "user", "[voice note] hey")  # type: ignore[union-attr]
    await world.start_bot(takes)
    assert heard == [] and world.room.sent == []
