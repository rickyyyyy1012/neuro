"""Phase 13: ``/rp`` and roleplay threads in the Discord bot. Offline: Discord and the service are fakes."""

from __future__ import annotations

from datetime import datetime, timezone
import json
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
from discord_bot import bot as bot_module  # noqa: E402
from discord_bot.bridge import Bridge  # noqa: E402
from discord_bot.client import NeuroBot  # noqa: E402
from discord_bot.config import DiscordConfig  # noqa: E402
from discord_bot.rp import ThreadRegistry  # noqa: E402
from discord_bot.service_client import ServiceClient, ServiceUnavailable  # noqa: E402
from tests.test_discord_bot import (  # noqa: E402
    BOT_ID, CHANNEL_ID, OWNER_ID, FakeChannel, FakeInteraction, FakeService, _http_error, _message, _reply,
)

NOW = datetime(2026, 12, 22, 21, 15, tzinfo=timezone.utc)
THREAD_ID = 1000
CHAT = "2026-12-22-2115"
SCENARIO = "a noir detective and a talking cat in 1940s London"
OWNER = types.SimpleNamespace(id=OWNER_ID, display_name="Ric")
GUEST = types.SimpleNamespace(id=8, display_name="Alice")


class FakeThread(FakeChannel):
    type = discord.ChannelType.public_thread

    def __init__(self, thread_id: int = THREAD_ID, *, archived: bool = False) -> None:
        super().__init__(thread_id)
        self.archived = archived
        self.edits: list[dict[str, Any]] = []
        self.edit_error: Exception | None = None

    async def edit(self, **changes: Any) -> None:
        if self.edit_error is not None:
            raise self.edit_error
        self.edits.append({**changes, "sent_before": len(self.sent)})
        self.archived = changes.get("archived", self.archived)


class TextChannel(FakeChannel):
    type = discord.ChannelType.text
    refuse = False

    async def create_thread(self, *, name: str, type: Any, auto_archive_duration: int) -> FakeThread:  # type: ignore[override]
        if self.refuse:
            raise _http_error(403, discord.Forbidden)
        assert auto_archive_duration == 10080 and type is discord.ChannelType.public_thread
        thread = FakeThread(THREAD_ID + len(self.threads))
        self.threads.append((name, type, thread))
        return thread


class RpService(FakeService):
    """Answers ``/rp/*`` like the service; ``posts`` records what was asked."""

    def __init__(self) -> None:
        super().__init__()
        self.posts: list[tuple[str, dict[str, Any]]] = []

    async def post_json(self, path: str, body: dict[str, Any]) -> Any:
        if not self.up:
            raise ServiceUnavailable("ClientConnectorError")
        self.posts.append((path, body))
        if path == "/rp/rename":
            return {"ok": True}
        starts = sum(p == "/rp/start" for p, _ in self.posts)
        return {"ok": True, "chat_id": CHAT if starts == 1 else f"{CHAT}-{starts}",
                "title": body["title"] or "Generated Title", "scenario": body["scenario"]}


class Replies(list[str]):
    async def __call__(self, text: str) -> None:
        self.append(text)


def _setup(path: Path | None = None) -> tuple[Bridge, TextChannel, RpService]:
    service = RpService()
    config = DiscordConfig(guild_id=1, chat_channel_id=CHANNEL_ID, owner_user_id=OWNER_ID)
    bridge = Bridge(config, service, ThreadRegistry(path, clock=lambda: NOW))
    bridge.channel = channel = TextChannel()
    bridge.bot_user_id = BOT_ID
    return bridge, channel, service


async def _start(bridge: Bridge, channel: TextChannel, title: str | None = None) -> FakeThread:
    await bridge.rp_start(OWNER, channel, SCENARIO, title, Replies())
    return channel.threads[-1][2]  # type: ignore[return-value]


# ----------------------------------------------------------------- start


async def test_start(tmp_path: Path) -> None:
    path = tmp_path / "thread_registry.json"
    bridge, channel, service = _setup(path)
    replies = Replies()
    await bridge.rp_start(OWNER, channel, f" {SCENARIO} ", None, replies)
    (name, _kind, thread), = channel.threads
    assert service.posts == [("/rp/start", {"scenario": SCENARIO, "title": ""})] and name == "Generated Title"
    assert thread.sent == [
        f"**Generated Title**\n_{SCENARIO}_\n\nSet the scene \u2014 or I can open it for you."
    ]
    assert replies == [f"Roleplay started \u2192 {thread.mention}"] and channel.sent == []
    assert json.loads(path.read_text("utf-8")) == {str(THREAD_ID): {
        "chat_id": CHAT, "title": "Generated Title", "scenario_preview": SCENARIO, "created_at": NOW.isoformat(),
    }}
    await bridge.rp_start(OWNER, channel, SCENARIO, "My title", replies)
    assert channel.threads[1][0] == "My title"


async def test_start_is_refused() -> None:
    bridge, channel, service = _setup()

    async def answer(user: Any, where: Any, scenario: str = SCENARIO) -> str:
        replies = Replies()
        await bridge.rp_start(user, where, scenario, None, replies)
        return replies[0]

    assert await answer(GUEST, channel) == "Only my owner can start roleplay."
    assert await answer(OWNER, FakeThread()) == (
        "You can't start roleplay from inside a thread \u2014 use the main channel.")
    assert "can't have threads" in await answer(OWNER, types.SimpleNamespace(id=5, type=discord.ChannelType.voice))
    for bad in ("  ", "x" * 2001):
        assert await answer(OWNER, channel, bad) == "A scenario needs 1 to 2000 characters."
    assert service.posts == [] and channel.threads == []

    channel.refuse = True
    assert "Create Public Threads" in await answer(OWNER, channel)
    assert bridge.roleplays.newest_first() == []


# ------------------------------------------------------ status, list, rename, end


async def test_status_and_list() -> None:
    bridge, channel, _ = _setup()
    assert await bridge.rp_list_text() == "No roleplays yet."
    thread = await _start(bridge, channel, "One")
    await _start(bridge, channel, "Two")
    replies = Replies()
    for where in (thread, FakeThread(5), channel):
        await bridge.rp_status(where, replies)
    assert replies == [f"Roleplay: One (chat {CHAT})", "This thread isn't a roleplay.", "Not in roleplay."]
    assert await bridge.rp_list_text() == f"<#1001> \u2014 Two (chat {CHAT}-2)\n<#1000> \u2014 One (chat {CHAT})"
    for _ in range(30):
        await _start(bridge, channel, "t" * 100)
    text = await bridge.rp_list_text()
    assert len(text) <= 2000 and all(line.endswith(")") for line in text.splitlines())


async def test_rename() -> None:
    bridge, channel, service = _setup()
    thread = await _start(bridge, channel)
    replies = Replies()
    await bridge.rp_rename(OWNER, thread, "The Cat " + "x" * 200, replies)
    title = ("The Cat " + "x" * 200)[:100]
    assert replies == ["Renamed."] and thread.edits[0]["name"] == title
    assert service.posts[-1] == ("/rp/rename", {"chat_id": CHAT, "new_title": title})
    await bridge.rp_status(thread, replies)
    assert replies[-1] == f"Roleplay: {title} (chat {CHAT})"

    await bridge.rp_rename(GUEST, thread, "mine", replies)
    await bridge.rp_rename(OWNER, FakeThread(5), "other", replies)
    await bridge.rp_rename(OWNER, thread, "  ", replies)
    assert replies[-3:] == ["Only my owner can change a roleplay.", "Not a roleplay thread.", "A title can't be empty."]
    service.up = False
    with pytest.raises(ServiceUnavailable):  # said by NeuroBot._answer
        await bridge.rp_rename(OWNER, thread, "lost", replies)
    assert len(thread.edits) == 1 and bridge.roleplays.get(THREAD_ID)["title"] == title  # type: ignore[index]


async def test_end(tmp_path: Path) -> None:
    path = tmp_path / "thread_registry.json"
    bridge, channel, service = _setup(path)
    thread = await _start(bridge, channel)
    refused = Replies()
    await bridge.rp_end(GUEST, thread, refused)
    await bridge.rp_end(OWNER, FakeThread(5), refused)
    assert refused == ["Only my owner can change a roleplay.", "Not a roleplay thread."] and not thread.archived

    async def respond(text: str) -> None:  # the answer to a command is a post in the thread
        thread.sent.append(text)

    await bridge.rp_end(OWNER, thread, respond)
    assert thread.sent[-1] == f"Roleplay ended. History kept as chat {CHAT}."
    assert thread.edits == [{"archived": True, "sent_before": 2}]  # archived last: a post would reopen it
    assert json.loads(path.read_text("utf-8")) == {}
    await bridge.on_message(_message("still there?", channel=thread))
    assert service.sent == [] and thread.archived and await bridge.rp_list_text() == "No roleplays yet."


# --------------------------------------------------------------- messages


async def test_messages_go_to_the_threads_own_chat(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("DEBUG", logger="discord_bot")
    bridge, channel, service = _setup()
    thread = await _start(bridge, channel)
    await bridge.on_message(_message("I light a cigarette", channel=thread))
    await bridge.on_message(_message("hi", channel=channel))
    await bridge.on_message(_message("me too", channel=thread, author_id=8, name="Alice"))
    assert [(s["chat_id"], s["channel_id"]) for s in service.sent] == [
        (CHAT, THREAD_ID), ("Companion", CHANNEL_ID), (CHAT, THREAD_ID)]
    await bridge.on_event({**_reply(service.sent[0]["request_id"], react=None), "chat_id": CHAT})
    assert thread.sent[1:] == ["ok"] and channel.sent == [] and thread.edits == []

    await bridge.on_message(_message("anyone?", channel=FakeThread(5)))
    assert len(service.sent) == 3 and "ignoring a message in channel 5" in caplog.text
    bridge.stop_all_typing()


async def test_an_archived_thread_is_opened_before_the_answer() -> None:
    bridge, channel, service = _setup()
    thread = await _start(bridge, channel)
    thread.archived = True
    order: list[str] = []
    edit, send_chat = thread.edit, service.send_chat

    async def spy_edit(**changes: Any) -> None:
        order.append("edit")
        await edit(**changes)

    async def spy_send(*args: Any, **kw: Any) -> Any:
        order.append("send")
        return await send_chat(*args, **kw)

    thread.edit, service.send_chat = spy_edit, spy_send  # type: ignore[method-assign]
    await bridge.on_message(_message("back again", channel=thread))
    assert order == ["edit", "send"] and thread.edits[0]["archived"] is False and not thread.archived

    thread.archived, thread.edit_error = True, _http_error(403, discord.Forbidden)
    await bridge.on_message(_message("and again", channel=thread))  # the message still gets through
    assert len(service.sent) == 2
    bridge.stop_all_typing()


# --------------------------------------------------------------- registry


async def test_the_registry_survives_a_restart(tmp_path: Path) -> None:
    path = tmp_path / "thread_registry.json"
    bridge, channel, _ = _setup(path)
    thread = await _start(bridge, channel)
    again, _, service = _setup(path)
    await again.on_message(_message("remember me?", channel=thread))
    assert service.sent[0]["chat_id"] == CHAT
    again.stop_all_typing()


@pytest.mark.parametrize("content", ["{oops", "[]", '{"5": {"title": "no chat"}}', '{"5": 5}'])
def test_an_unreadable_registry_is_kept_aside(tmp_path: Path, content: str) -> None:
    path = tmp_path / "thread_registry.json"
    path.write_text(content, "utf-8")
    registry = ThreadRegistry(path)
    assert registry.newest_first() == [] and path.with_suffix(".json.bad").read_text("utf-8") == content
    registry.add(1, chat_id=CHAT, title="t", scenario_preview="s")
    assert ThreadRegistry(path).get(1) is not None


# --------------------------------------------------------------- commands


async def test_commands_and_where_they_work() -> None:
    config = DiscordConfig(guild_id=1, chat_channel_id=CHANNEL_ID, owner_user_id=OWNER_ID)
    bot = NeuroBot(config, RpService())  # type: ignore[arg-type]
    rp = {c.name: c for c in bot.tree.get_commands()}["rp"]
    commands = {c.name: c for c in rp.commands}  # type: ignore[union-attr]
    assert set(commands) == {"start", "status", "list", "rename", "end"}
    assert [p.required for p in commands["start"].parameters] == [True, False]

    async def call(name: str, where: Any, *args: Any) -> str:
        interaction = FakeInteraction(where.id)
        interaction.channel = where
        await commands[name].callback(interaction, *args)
        return interaction.log[-1][1]

    channel = TextChannel()
    assert await call("start", channel, SCENARIO) == "Roleplay started \u2192 <#1000>"
    thread = channel.threads[0][2]
    assert await call("status", thread) == f"Roleplay: Generated Title (chat {CHAT})"
    assert await call("list", channel) == f"<#1000> \u2014 Generated Title (chat {CHAT})"
    # titles are private like /chats: not for a channel the bot is not used in
    assert await call("list", TextChannel(44)) == "Use this in the companion channel."
    assert await call("rename", thread, "New") == "Renamed."
    assert (await call("end", thread)).startswith("Roleplay ended.")
    bot.bridge.service.up = False
    assert "isn't reachable" in await call("start", channel, SCENARIO)


def test_the_real_file_is_only_used_by_the_running_bot() -> None:
    assert ThreadRegistry().path is None
    assert bot_module.REGISTRY_PATH == Path(bot_module.__file__).with_name("thread_registry.json")
    ignored = (Path(__file__).resolve().parents[1] / ".gitignore").read_text("utf-8").splitlines()
    assert "/discord_bot/thread_registry.json*" in ignored


# ------------------------------------------------------------- end to end


async def test_a_roleplay_through_the_real_service(tmp_path: Path) -> None:
    class Model:
        systems: list[str] = []

        async def generate_json(self, system: str, *_a: Any, source: str = "chat", **_kw: Any) -> dict[str, Any]:
            if source == "title":
                return {"title": "The Cat and the Detective"}
            self.systems.append(system)
            return {"reply": "Rain again.", "mood_delta": {}, "new_memory": None, "react": None}

    history = ChatHistory(tmp_path / "history", clock=lambda: NOW)
    model = Model()
    brain = CompanionBrain(AppConfig(), model, history, mood_path=tmp_path / "mood.json", clock=lambda: NOW)
    server = CompanionService(AppConfig(), brain, FakeTTS(), history=history)
    port = await server.start(port=0, background=False)

    async def find(_config: AppConfig) -> ServiceInfo:
        return ServiceInfo(port=port, token=server.token)

    client = ServiceClient(AppConfig(), find=find)
    bridge, channel, _ = _setup()
    bridge.service = client
    try:
        await client.connect()
        thread = await _start(bridge, channel)
        assert channel.threads[0][0] == "The Cat and the Detective"
        for where in (thread, channel, thread):
            await bridge.on_message(_message("hello", channel=where))
            while bridge._pending:  # noqa: SLF001
                await bridge.on_event(await client._ws.receive_json(timeout=5))  # type: ignore[union-attr]  # noqa: SLF001
        assert ["ROLEPLAY MODE" in s for s in model.systems] == [True, False, True]
        assert thread.sent[1:] == ["Rain again."] * 2 and channel.sent == ["Rain again."]
        assert len(history.load_messages(CHAT)) == 4
        replies = Replies()
        await bridge.rp_rename(OWNER, thread, "The Cat", replies)
        assert replies == ["Renamed."] and history.get_meta(CHAT)["title"] == "The Cat"
        assert await client.post_json("/rp/rename", {"chat_id": "2020-01-01-0000", "new_title": "x"}) is None
    finally:
        await client.close()
        await server.stop()
