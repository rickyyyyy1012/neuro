"""Turns of the companion service when the bot goes and comes back, when it stops, and what becomes one turn."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import aiohttp
import pytest

from core import companion_service as service_module
from core.companion_service import CompanionService
from core.config import AppConfig
from core.fakes import FakeBrain, FakeTTS
from core.history import ChatHistory

OWNER = {"id": "1", "name": "Sam", "is_owner": True}


class Brain(FakeBrain):
    """Answers when ``gate`` is open. ``started`` counts the turns."""

    def __init__(self, *, can_start_over: bool = False, fails: bool = False) -> None:
        super().__init__()
        self.gate, self.can_start_over, self.fails = asyncio.Event(), can_start_over, fails
        self.started: list[str] = []
        self.typed: list[Any] = []

    async def companion_turn(self, user_text: str, *args: Any, **kwargs: Any) -> Any:
        self.started.append(user_text)
        self.typed.append(kwargs.pop("typed", "not passed"))
        await self.gate.wait()
        if self.fails:
            raise RuntimeError
        return await super().companion_turn(user_text, *args, **kwargs)


async def _until(predicate: Any) -> None:
    async with asyncio.timeout(3):
        while not predicate():
            await asyncio.sleep(0.01)


@asynccontextmanager
async def running(tmp_path: Path, brain: Brain, **kw: Any) -> AsyncIterator[Any]:
    config = kw.pop("config", AppConfig())
    server = CompanionService(config, brain, FakeTTS(), history=ChatHistory(tmp_path / "history"), **kw)
    base = f"http://127.0.0.1:{await server.start(port=0, background=False)}"
    try:
        async with aiohttp.ClientSession() as session:
            def connect(client: str = "discord", **more: str) -> Any:
                return session.ws_connect(f"{base}/ws", params={"token": server.token, "client": client, **more})

            yield SimpleNamespace(server=server, connect=connect)
    finally:
        brain.gate.set()
        await server.stop()


def ask(text: str, request_id: str, **more: Any) -> dict[str, Any]:
    return {"type": "chat", "source": "discord", "text": text, "request_id": request_id, "chat_id": "c", "speaker": OWNER,
            "channel_id": 7, **more}


async def everything(ws: Any) -> list[dict[str, Any]]:
    """The replies and errors that have arrived by now."""
    await ws.send_json({"type": "nonsense"})
    found: list[dict[str, Any]] = []
    while not found or found[-1].get("error") != "unknown_type":
        found.append(await ws.receive_json(timeout=3))
    return [event for event in found[:-1] if event["type"] in ("reply", "error")]


# ------------------------------------------------------------ the bot goes


@pytest.mark.parametrize("source, restarts", [("discord-voice", 0), ("discord", service_module.MAX_RESTARTS)])
async def test_a_turn_that_changed_nothing_is_dropped_with_its_bot(tmp_path: Path, source: str, restarts: int) -> None:
    brain = Brain(can_start_over=True)
    async with running(tmp_path, brain) as it:
        async with it.connect() as bot:
            for number in range(restarts + 1):
                await bot.send_json(ask(f"m{number}", f"r{number}", source=source))
                await _until(lambda: len(brain.started) == number + 1)  # noqa: B023
        await _until(lambda: not it.server._busy.locked())  # noqa: SLF001
        assert brain.calls == [] and not it.server._answers  # noqa: SLF001


async def test_a_reply_waits_for_the_bot(tmp_path: Path) -> None:
    brain = Brain()
    async with running(tmp_path, brain) as it, it.connect("terminal") as terminal:
        async with it.connect() as bot:
            await bot.send_json(ask("hi", "r1"))
            await _until(lambda: brain.started)
        await _until(lambda: not it.server.discord_connected())
        brain.gate.set()
        await _until(lambda: it.server._answers and not it.server._busy.locked())  # noqa: SLF001
        assert [e["reply"] for e in await everything(terminal)] == ["you said: hi"]
        async with it.connect() as bot:
            [reply] = await everything(bot)
            assert (reply["reply"], reply["request_id"], reply["channel_id"], reply["speak"]) == ("you said: hi", "r1", 7, False)
            await bot.send_json(ask("hi", "r1"))  # it asks again before it has read that
            assert await everything(bot) == []
        async with it.connect() as bot:
            assert await everything(bot) == []  # once
        assert await everything(terminal) == [] and brain.started == ["hi"]


async def test_a_reply_does_not_wait_for_ever(tmp_path: Path) -> None:
    brain, clock = Brain(), SimpleNamespace(now=1000.0)
    async with running(tmp_path, brain, clock=lambda: clock.now) as it:
        async with it.connect() as bot:
            await bot.send_json(ask("hi", "r1"))
            await _until(lambda: brain.started)
        await _until(lambda: not it.server.discord_connected())
        brain.gate.set()
        await _until(lambda: it.server._answers)  # noqa: SLF001
        clock.now += service_module.KEEP_ANSWERS_S + 1
        async with it.connect() as bot:
            assert await everything(bot) == []


@pytest.mark.parametrize("text, request_id", [
    ("one\ntwo", "new"), ("[written 12 minutes ago, while you were offline]\none\ntwo", "new"), ("one", "r1"), ("two", "r2"),
])
async def test_what_is_asked_again_during_its_turn_gets_one_answer(tmp_path: Path, text: str, request_id: str) -> None:
    """A bot that was started anew has a new request id, and the reply must have it to find its message."""
    brain = Brain(can_start_over=True)
    async with running(tmp_path, brain) as it:
        async with it.connect() as bot:
            await bot.send_json(ask("one", "r1"))
            await _until(lambda: brain.started)
            await bot.send_json(ask("two", "r2"))
            await _until(lambda: brain.started == ["one", "one\ntwo"])
            brain.can_start_over = False  # a tool was used
        await _until(lambda: not it.server.discord_connected())
        async with it.connect() as bot:
            await bot.send_json(ask(text, request_id))
            assert await everything(bot) == []
            brain.gate.set()
            await _until(lambda: not it.server._busy.locked())  # noqa: SLF001
            [reply] = await everything(bot)
            assert reply["reply"] == "you said: one\ntwo" and reply["request_id"] == request_id
            assert {request_id, *reply["merged"]} == {"r1", "r2", request_id}
        assert len(brain.started) == 2


async def test_the_error_goes_to_the_bot_that_asked_again(tmp_path: Path) -> None:
    brain = Brain(fails=True)
    async with running(tmp_path, brain) as it:
        async with it.connect() as bot:
            await bot.send_json(ask("hi", "r1"))
            await _until(lambda: brain.started)
        await _until(lambda: not it.server.discord_connected())
        async with it.connect() as bot:
            await bot.send_json(ask("hi", "r2"))
            assert await everything(bot) == []
            brain.gate.set()
            await _until(lambda: not it.server._busy.locked())  # noqa: SLF001
            assert [(e["error"], e["request_id"]) for e in await everything(bot)] == [("RuntimeError", "r2")]


@pytest.mark.parametrize("process", [{}, {"bot": "new"}])
async def test_the_same_words_after_a_kept_reply_are_a_new_message(tmp_path: Path, process: dict[str, str]) -> None:
    brain = Brain()
    async with running(tmp_path, brain) as it:
        async with it.connect(**({"bot": "old"} if process else {})) as bot:
            await bot.send_json(ask("ok", "r1"))
            await _until(lambda: brain.started)
        await _until(lambda: not it.server.discord_connected())
        brain.gate.set()
        await _until(lambda: it.server._answers)  # noqa: SLF001
        async with it.connect(**process) as bot:
            assert [e["request_id"] for e in await everything(bot)] == ["r1"]
            await bot.send_json(ask("ok", "r2"))
            await _until(lambda: len(brain.calls) == 2)


async def test_the_same_words_from_the_same_bot_during_the_turn_are_a_new_message(tmp_path: Path) -> None:
    """It asks again with the ids it knows, so another id is another message."""
    brain = Brain()
    async with running(tmp_path, brain) as it:
        async with it.connect(bot="one") as bot:
            await bot.send_json(ask("ok", "r1"))
            await _until(lambda: brain.started)
        await _until(lambda: not it.server.discord_connected())
        async with it.connect(bot="one") as bot:
            await bot.send_json(ask("ok", "r1"))
            await bot.send_json(ask("ok", "r2"))
            await _until(lambda: len(it.server._waiting) == 1)  # noqa: SLF001
            brain.gate.set()
            await _until(lambda: len(brain.calls) == 2 and not it.server._busy.locked())  # noqa: SLF001
            assert [e["request_id"] for e in await everything(bot)] == ["r1", "r2"]


async def test_a_reply_that_was_sent_but_not_read_answers_all_its_messages(tmp_path: Path) -> None:
    brain = Brain(can_start_over=True)
    async with running(tmp_path, brain) as it:
        async with it.connect(bot="one") as bot:
            await bot.send_json(ask("one", "r1"))
            await _until(lambda: brain.started)
            await bot.send_json(ask("two", "r2"))
            await _until(lambda: brain.started == ["one", "one\ntwo"])
            brain.gate.set()
            await _until(lambda: it.server._answers and not it.server._busy.locked())  # noqa: SLF001
        async with it.connect(bot="one") as bot:
            await bot.send_json(ask("one", "r1"))
            await bot.send_json(ask("two", "r2"))
            [reply] = await everything(bot)
            assert (reply["reply"], reply["request_id"], reply["merged"]) == ("you said: one\ntwo", "r1", ["r2"])
    assert len(brain.started) == 2


async def test_two_pictures_without_a_word_are_not_the_same_question(tmp_path: Path) -> None:
    brain = Brain()
    async with running(tmp_path, brain) as it:
        async with it.connect() as bot:
            await bot.send_json(ask("", "r1", image_b64="aGk="))
            await _until(lambda: brain.started)
        await _until(lambda: not it.server.discord_connected())
        async with it.connect() as bot:
            await bot.send_json(ask("", "r2", image_b64="aG8="))
            await _until(lambda: it.server._waiting)  # noqa: SLF001
            brain.gate.set()
            await _until(lambda: [call[2][0] for call in brain.calls] == [b"hi", b"ho"])


async def test_the_same_words_twice_are_two_messages(tmp_path: Path) -> None:
    """Also if the bot was started anew in between: the first one was answered as usual."""
    brain = Brain()
    brain.gate.set()
    async with running(tmp_path, brain) as it:
        for number in range(3):
            async with it.connect() as bot:
                await bot.send_json(ask("hi", f"r{number}"))
                assert (await bot.receive_json(timeout=3))["type"] == "user_message"
                assert (await bot.receive_json(timeout=3))["reply"] == "you said: hi"
    assert brain.started == ["hi"] * 3


# --------------------------------------------------------------- the end


async def test_stop_lets_a_turn_finish_that_changed_something(tmp_path: Path) -> None:
    brain = Brain()
    async with running(tmp_path, brain) as it, it.connect("terminal") as terminal, it.connect() as bot:
        await bot.send_json(ask("remind me", "r1"))
        await bot.send_json(ask("and this", "r2", chat_id="d"))
        await _until(lambda: brain.started and it.server._waiting)  # noqa: SLF001
        stopping = asyncio.create_task(it.server.stop())
        await asyncio.sleep(0.05)
        assert not stopping.done()
        brain.gate.set()
        await stopping
        assert [call[1] for call in brain.calls] == ["remind me"] and not it.server._turns  # noqa: SLF001
        assert [(await terminal.receive_json(timeout=3))["type"] for _ in range(2)] == ["user_message", "reply"]


@pytest.mark.parametrize("can_start_over", [True, False])
async def test_stop_does_not_wait_long(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, can_start_over: bool) -> None:
    monkeypatch.setattr(service_module, "STOP_TURN_S", 0.1 if not can_start_over else 60)
    brain = Brain(can_start_over=can_start_over)
    async with running(tmp_path, brain) as it, it.connect() as bot:
        await bot.send_json(ask("hi", "r1"))
        await _until(lambda: brain.started)
        async with asyncio.timeout(3):
            await it.server.stop()
        assert not it.server._turns and not it.server._busy.locked() and brain.calls == []  # noqa: SLF001


# ------------------------------------------------------------ one turn


@pytest.mark.parametrize("messages, text, typed", [
    ([{"text": "hi"}], "hi", "not passed"),
    ([{"text": "hi\n[file]", "typed": "hi"}], "hi\n[file]", "hi"),
    ([{"text": "[file]", "typed": ""}], "[file]", ""),
    ([{"text": "hi", "typed": 5}], "hi", "not passed"),
    ([{"text": "a"}, {"text": "b\n[file]", "typed": "b"}, {"text": "c"}], "a\nb\n[file]\nc", "a\nb\nc"),
    ([{"text": "[file]", "typed": ""}, {"text": "b"}], "[file]\nb", "b"),
    ([{"text": "a"}, {"text": "b"}], "a\nb", "not passed"),
])
async def test_what_was_typed_reaches_the_brain(tmp_path: Path, messages: list[dict[str, Any]], text: str, typed: str) -> None:
    brain = Brain(can_start_over=True)
    async with running(tmp_path, brain) as it, it.connect() as bot:
        for number, message in enumerate(messages):
            await bot.send_json({**ask("", f"r{number}"), **message})
        await _until(lambda: brain.started and brain.started[-1] == text)
        assert brain.typed[-1] == typed


async def test_a_plain_message_after_a_reply_belongs_to_it(tmp_path: Path) -> None:
    brain = Brain(can_start_over=True)
    first = {"message_id": "5", "author_name": "Neuro", "is_from_bot": True, "content": "tea?"}
    async with running(tmp_path, brain) as it, it.connect() as bot:
        await bot.send_json(ask("yes", "r1", reply_to=first))
        await bot.send_json(ask("with milk", "r2"))
        await _until(lambda: brain.started[-1:] == ["yes\nwith milk"])
        await bot.send_json(ask("no", "r3", reply_to={**first, "message_id": "6"}))  # about something else
        await _until(lambda: it.server._waiting)  # noqa: SLF001
        brain.gate.set()
        await _until(lambda: len(brain.calls) == 2)
    assert brain.reply_tos == [first, {**first, "message_id": "6"}] and brain.calls[1][1] == "no"


async def test_quick_messages_at_the_pc_get_one_answer_and_one_mirror(tmp_path: Path) -> None:
    brain = Brain(can_start_over=True)
    async with running(tmp_path, brain) as it, it.connect("terminal") as terminal, it.connect() as bot:
        for number in range(3):
            await terminal.send_json({"type": "chat", "text": f"m{number}", "request_id": f"r{number}", "chat_id": "c"})
        await _until(lambda: brain.started[-1:] == ["m0\nm1\nm2"])
        brain.gate.set()
        said, reply = [await bot.receive_json(timeout=3) for _ in range(2)]
        assert (said["type"], said["text"], said["source"]) == ("user_message", "m0\nm1\nm2", "terminal")
        for event in (reply, await terminal.receive_json(timeout=3)):
            assert (event["user_text"], event["request_id"], event["merged"]) == ("m0\nm1\nm2", "r2", ["r0", "r1"])
    assert len(brain.calls) == 1


async def test_a_message_from_the_pc_is_answered_although_its_window_is_closed(tmp_path: Path) -> None:
    brain = Brain(can_start_over=True)
    async with running(tmp_path, brain) as it:
        async with it.connect("terminal") as terminal:
            await terminal.send_json({"type": "chat", "text": "hi", "chat_id": "c"})
            await _until(lambda: brain.started)
        await _until(lambda: not it.server._sockets)  # noqa: SLF001
        brain.gate.set()
        await _until(lambda: brain.calls)


# ------------------------------------------------- others, and lost chats


async def test_the_other_clients_see_a_discord_message_that_got_no_answer(tmp_path: Path) -> None:
    brain = Brain(fails=True)
    brain.gate.set()
    async with running(tmp_path, brain) as it, it.connect("terminal") as terminal, it.connect() as bot:
        await bot.send_json(ask("hi", "r1"))
        said = await terminal.receive_json(timeout=3)
        assert (said["type"], said["text"]) == ("user_message", "hi")


async def test_a_reaction_during_a_turn_is_noted(tmp_path: Path) -> None:
    brain = Brain()
    async with running(tmp_path, brain) as it, it.connect() as bot:
        await bot.send_json(ask("hi", "r1"))
        await _until(lambda: brain.started)
        await bot.send_json(ask("[a reaction]", "r2", source="discord-reaction"))
        assert await everything(bot) == [] and [text for text, *_ in brain.reactions] == ["[a reaction]"]


async def test_a_roleplay_that_is_gone_does_not_go_on_as_a_chat(tmp_path: Path) -> None:
    brain, config = Brain(), AppConfig()
    brain.gate.set()
    config.discord.channels = {"7": "2026-01-01-1200"}  # odd, but it is a title that the user chose
    async with running(tmp_path, brain, config=config) as it, it.connect() as bot:
        chat_id = it.server.history.create_roleplay_chat("Ship", "A ship.")
        for chat in (chat_id, "Companion", "2026-01-01-1200"):
            await bot.send_json(ask("hi", chat, chat_id=chat))
            assert [(await bot.receive_json(timeout=3))["type"] for _ in range(2)] == ["user_message", "reply"]
        it.server.history.delete_chat(chat_id)
        for source in ("discord", "watch", "discord-reaction"):
            await bot.send_json(ask("hi", "r2", chat_id=chat_id, source=source))
        lost = {"type": "error", "error": "unknown_chat", "request_id": "r2"}
        assert [await bot.receive_json(timeout=3) for _ in range(2)] == [lost] * 2 and await everything(bot) == []
    assert len(brain.started) == 3 and brain.reactions == []
