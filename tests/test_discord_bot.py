"""Phase 7a: the Discord bot, offline. discord.py objects are fakes; nothing connects to Discord."""

from __future__ import annotations

import asyncio
import base64
from pathlib import Path
import sys
import types
from typing import Any

import pytest

discord = pytest.importorskip("discord")

from core.companion_service import CompanionService  # noqa: E402
from core.config import AppConfig  # noqa: E402
from core.orb_fakes import FakeBrain, FakeTTS  # noqa: E402
from core.service_link import ServiceInfo  # noqa: E402
from discord_bot import bot as bot_module  # noqa: E402
from discord_bot.bot import MAX_IMAGE_BYTES, Bridge, NeuroBot, run, split_message  # noqa: E402
from discord_bot.config import BotConfigError, DiscordConfig, load_discord_config, resolve_token  # noqa: E402
from discord_bot.service_client import ServiceClient, ServiceUnavailable, backoff_delay  # noqa: E402

CHANNEL_ID, BOT_ID = 42, 999
REPO = Path(__file__).resolve().parents[1]


def _http_error(status: int, cls: Any = discord.HTTPException) -> Exception:
    return cls(types.SimpleNamespace(status=status, reason="nope"), "nope")


class FakePosted:
    """A message the bot can react to."""

    def __init__(self, error: Exception | None = None) -> None:
        self.reactions: list[str] = []
        self.error = error

    async def add_reaction(self, emoji: str) -> None:
        if self.error is not None:
            raise self.error
        self.reactions.append(emoji)


class FakeChannel:
    def __init__(self, channel_id: int = CHANNEL_ID) -> None:
        self.id = channel_id
        self.mention = f"<#{channel_id}>"
        self.sent: list[str] = []
        self.posted: list[FakePosted] = []
        self.threads: list[tuple[str, Any, FakeChannel]] = []
        self.fail_after: int | None = None
        self.error: Exception = _http_error(503, discord.DiscordServerError)
        self.messages: dict[int, Any] = {}  # what fetch_message finds
        self.fetched: list[int] = []

    async def send(self, text: str) -> Any:
        if self.fail_after is not None and len(self.sent) >= self.fail_after:
            raise self.error
        self.sent.append(text)
        self.posted.append(FakePosted())
        return self.posted[-1]

    async def fetch_message(self, message_id: int) -> Any:
        self.fetched.append(message_id)
        if message_id not in self.messages:
            raise _http_error(404, discord.NotFound)
        return self.messages[message_id]

    async def create_thread(self, *, name: str, type: Any) -> FakeChannel:
        thread = FakeChannel(1000 + len(self.threads))
        self.threads.append((name, type, thread))
        return thread


class FakeAttachment:
    def __init__(self, filename: str, content_type: str | None, data: bytes = b"data", size: int | None = None):
        self.filename, self.content_type, self.data = filename, content_type, data
        self.size = len(data) if size is None else size

    async def read(self) -> bytes:
        return self.data


def _message(text: str = "hi", *, channel: FakeChannel | None = None, author_id: int = 7, bot: bool = False,
             attachments: tuple[FakeAttachment, ...] = (), webhook_id: int | None = None, system: bool = False,
             reference: Any = None) -> Any:
    return types.SimpleNamespace(
        author=types.SimpleNamespace(id=author_id, bot=bot), channel=channel or FakeChannel(), clean_content=text,
        attachments=list(attachments), webhook_id=webhook_id, is_system=lambda: system,
        reference=reference,
    )


def _reference(resolved: Any = None, message_id: int | None = 555) -> Any:
    return types.SimpleNamespace(message_id=message_id, resolved=resolved)


def _referenced(content: str, *, author_id: int = BOT_ID, name: str = "Neuro") -> Any:
    return types.SimpleNamespace(content=content, author=types.SimpleNamespace(id=author_id, display_name=name))


class FakeService:
    def __init__(self, responses: dict[str, Any] | None = None) -> None:
        self.sent: list[dict[str, Any]] = []
        self.responses = responses or {}
        self.up = True

    async def send_chat(self, text: str, *, chat_id: str, image: Any = None, request_id: str | None = None,
                        reply_to: Any = None, source: str = "discord") -> Any:
        if not self.up:
            return None
        self.sent.append({"text": text, "chat_id": chat_id, "image": image, "request_id": request_id,
                          "reply_to": reply_to, "source": source})
        return request_id

    async def get_json(self, path: str) -> Any:
        return self.responses.get(path)


def _bridge(service: Any = None, **config: Any) -> tuple[Bridge, FakeChannel, Any]:
    service = service or FakeService()
    bridge = Bridge(DiscordConfig(guild_id=1, chat_channel_id=CHANNEL_ID, **config), service)
    channel = FakeChannel()
    bridge.channel, bridge.bot_user_id = channel, BOT_ID
    return bridge, channel, service


# ------------------------------------------------------- Discord -> service


async def test_channel_message_is_forwarded_with_a_request_id() -> None:
    bridge, channel, service = _bridge()
    await bridge.on_message(_message("hi there", channel=channel))
    await bridge.on_message(_message("again", channel=channel))
    first, second = service.sent
    assert first["text"] == "hi there" and first["chat_id"] == "Companion" and first["image"] is None
    assert first["request_id"] and first["request_id"] != second["request_id"]
    assert channel.sent == []


async def test_ignored_messages() -> None:
    bridge, channel, service = _bridge()
    for message in (
        _message(channel=channel, author_id=BOT_ID),  # ourselves
        _message(channel=channel, bot=True),  # another bot
        _message(channel=channel, webhook_id=5),
        _message(channel=channel, system=True),  # "started a thread", pins, joins
        _message(channel=FakeChannel(43)),  # another channel, or an import thread
        _message("  ", channel=channel),  # a sticker
    ):
        await bridge.on_message(message)
    assert service.sent == []


async def test_attachments() -> None:
    bridge, channel, service = _bridge()
    png = FakeAttachment("a.png", "image/png", b"\x89PNG")
    await bridge.on_message(_message("look", channel=channel, attachments=(png,)))
    assert service.sent[-1]["image"] == (b"\x89PNG", "image/png") and service.sent[-1]["text"] == "look"

    jpg = FakeAttachment("b.jpg", "image/jpeg; charset=x", b"jpg")
    await bridge.on_message(_message("", channel=channel, attachments=(jpg,)))
    assert service.sent[-1]["image"] == (b"jpg", "image/jpeg") and service.sent[-1]["text"] == ""

    others = (
        FakeAttachment("notes.pdf", "application/pdf"),
        FakeAttachment("huge.png", "image/png", size=MAX_IMAGE_BYTES + 1),
        FakeAttachment("dance.gif", "image/gif"),
        FakeAttachment("mystery", None),
    )
    await bridge.on_message(_message("files", channel=channel, attachments=others))
    assert service.sent[-1]["image"] is None
    assert service.sent[-1]["text"].splitlines() == [
        "files", "[attachment: notes.pdf]", "[attachment: huge.png]", "[attachment: dance.gif]",
        "[attachment: mystery]",
    ]


async def test_service_down_is_said_in_the_channel() -> None:
    bridge, channel, service = _bridge()
    service.up = False
    await bridge.on_message(_message("hi", channel=channel))
    assert len(channel.sent) == 1 and "isn't reachable" in channel.sent[0]


THUMB = "\U0001f44d"


def _reaction(emoji: Any = None, *, user_id: int = 7, channel_id: int = CHANNEL_ID, bot: bool = False) -> Any:
    return types.SimpleNamespace(
        user_id=user_id, channel_id=channel_id, message_id=555, emoji=emoji or discord.PartialEmoji(name=THUMB),
        member=types.SimpleNamespace(bot=bot),
    )


@pytest.mark.parametrize(("emoji", "shown"), [
    (discord.PartialEmoji(name=THUMB), THUMB), (discord.PartialEmoji(name="kek", id=12), "<:kek:12>"),
])
async def test_reaction_on_a_bot_message_is_a_chat_turn(emoji: Any, shown: str) -> None:
    bridge, channel, service = _bridge(owner_name="sam")
    channel.messages[555] = _referenced("y" * 300)
    await bridge.on_reaction(_reaction(emoji))
    sent, = service.sent
    assert sent["text"] == f'[sam reacted {shown} to your message: "{"y" * 200}"]'
    assert sent["source"] == "discord-reaction" and sent["chat_id"] == "Companion" and sent["request_id"]
    # our own turn is not echoed; its reply is posted
    await bridge.on_event({"type": "user_message", "source": "discord-reaction", "text": sent["text"],
                           "request_id": sent["request_id"]})
    await bridge.on_event({"type": "reply", "reply": "ha", "input_source": "discord-reaction", "display": "all",
                           "request_id": sent["request_id"]})
    assert channel.sent == ["ha"]


async def test_ignored_reactions() -> None:
    bridge, channel, service = _bridge()
    channel.messages[555] = _referenced("hm")
    await bridge.on_reaction(_reaction(user_id=BOT_ID))  # Neuro's own reaction
    await bridge.on_reaction(_reaction(bot=True))  # another bot
    await bridge.on_reaction(_reaction(channel_id=43))
    assert channel.fetched == []
    for message in (_referenced("mine", author_id=7), _referenced("**ricky (terminal)** \u2014 my own words")):
        channel.messages[555] = message
        await bridge.on_reaction(_reaction())
    channel.messages.clear()  # deleted meanwhile
    await bridge.on_reaction(_reaction())
    assert service.sent == [] and channel.sent == []


async def test_gateway_reactions_reach_the_bridge() -> None:
    bot = NeuroBot(DiscordConfig(guild_id=1, chat_channel_id=CHANNEL_ID), FakeService())  # type: ignore[arg-type]
    await bot.on_raw_reaction_add(_reaction())  # not ready yet: ignored
    channel = FakeChannel()
    bot.bridge.channel, bot.bridge.bot_user_id = channel, BOT_ID
    channel.messages[555] = _referenced("hm")
    await bot.on_raw_reaction_add(_reaction())
    assert bot.bridge.service.sent[0]["source"] == "discord-reaction"  # type: ignore[attr-defined]


async def _reply_to(reference: Any, channel: FakeChannel | None = None, **config: Any) -> Any:
    bridge, _, service = _bridge(**config)
    await bridge.on_message(_message("about that...", channel=channel, reference=reference))
    assert service.sent[0]["text"] == "about that..."  # the context travels separately
    return service.sent[0]["reply_to"]


async def test_reply_to_a_resolved_message() -> None:
    channel = FakeChannel()
    assert await _reply_to(_reference(_referenced("x" * 400)), channel) == {
        "message_id": "555", "author_name": "Neuro", "is_from_bot": True, "content": "x" * 300,
    }
    assert channel.fetched == []
    other = await _reply_to(_reference(_referenced("mine", author_id=7, name="Ric")))
    assert other["author_name"] == "Ric" and other["is_from_bot"] is False


async def test_reply_to_an_unresolved_message_fetches_it() -> None:
    channel = FakeChannel()
    channel.messages[555] = _referenced("from the archive")
    reply_to = await _reply_to(_reference(), channel)
    assert channel.fetched == [555]
    assert reply_to["content"] == "from the archive" and reply_to["is_from_bot"] is True


@pytest.mark.parametrize("resolved", [None, discord.DeletedReferencedMessage(_reference())])
async def test_reply_to_a_message_that_is_gone(resolved: Any) -> None:
    assert await _reply_to(_reference(resolved)) == {
        "message_id": "555", "author_name": "unknown", "is_from_bot": False, "content": "(could not fetch)",
    }


async def test_reply_to_a_mirrored_terminal_line_is_the_owners_not_the_bots() -> None:
    reply_to = await _reply_to(_reference(_referenced("**sam (terminal)** — fix it")), owner_name="sam")
    assert reply_to["author_name"] == "sam" and reply_to["is_from_bot"] is False and reply_to["content"] == "fix it"


async def test_messages_that_are_not_replies_carry_no_reply_to() -> None:
    assert await _reply_to(None) is None
    assert await _reply_to(_reference(message_id=None)) is None


# ------------------------------------------------------- service -> Discord


async def test_replies_are_posted_by_display() -> None:
    bridge, channel, _ = _bridge()
    for source, display in (("discord", "all"), ("screenshot", "all"), ("proactive", "all"), ("terminal", "terminal"),
                            ("voice", "both")):
        kind = "proactive" if source == "proactive" else "reply"
        await bridge.on_event({"type": kind, "id": "x", "reply": f"r-{source}", "emotion": "smug",
                               "input_source": source, "display": display})
    assert channel.sent == ["r-discord", "r-screenshot", "r-proactive", "r-terminal"]  # voice stays at the PC


async def test_user_messages_are_mirrored_except_our_own() -> None:
    bridge, channel, service = _bridge()
    await bridge.on_event({"type": "user_message", "text": "hello", "source": "terminal", "request_id": "t1"})
    assert channel.sent == ["**ricky (terminal)** — hello"]
    await bridge.on_message(_message("mine", channel=channel))
    own = service.sent[0]["request_id"]
    await bridge.on_event({"type": "user_message", "text": "mine", "source": "discord", "request_id": own})
    await bridge.on_event({"type": "user_message", "text": "mine", "source": "other", "request_id": own})
    await bridge.on_event({"type": "user_message", "text": "mine", "source": "discord", "request_id": None})
    assert channel.sent == ["**ricky (terminal)** — hello"]


async def test_only_terminal_messages_are_attributed_to_the_owner() -> None:
    bridge, channel, _ = _bridge()
    for source in ("terminal", "other"):
        await bridge.on_event({"type": "user_message", "text": "test", "source": source, "request_id": "t1"})
    assert channel.sent == ["**ricky (terminal)** — test", "[other] test"]
    bridge, channel, _ = _bridge(owner_name="sam")
    await bridge.on_event({"type": "user_message", "text": "test", "source": "terminal", "request_id": "t1"})
    assert channel.sent == ["**sam (terminal)** — test"]


def _reply(request_id: Any, react: Any = THUMB, source: str = "discord") -> dict[str, Any]:
    display = "terminal" if source == "terminal" else "all"
    return {"type": "reply", "reply": "ok", "input_source": source, "display": display, "request_id": request_id,
            "react": react}


async def test_neuro_reacts_to_the_message_that_started_the_turn() -> None:
    bridge, channel, service = _bridge()
    message = _message("hi", channel=channel)
    message.add_reaction = (target := FakePosted()).add_reaction
    await bridge.on_message(message)
    request_id = service.sent[0]["request_id"]
    await bridge.on_event(_reply(request_id, react=None))
    assert target.reactions == []
    await bridge.on_event(_reply(request_id))
    assert target.reactions == [THUMB] and channel.sent == ["ok", "ok"]

    # typed in the terminal: the reaction goes on the mirrored line
    await bridge.on_event({"type": "user_message", "text": "yo", "source": "terminal", "request_id": "t1"})
    mirrored = channel.posted[-1]
    await bridge.on_event(_reply("t1", source="terminal"))
    assert mirrored.reactions == [THUMB]


async def test_reactions_that_cannot_be_added_are_skipped(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO")
    bridge, channel, _ = _bridge()
    await bridge.on_event(_reply("unknown"))
    await bridge.on_event(_reply(None))
    assert caplog.text.count("no Discord message to react to") == 1
    for n in range(21):
        bridge._track(str(n), FakePosted(_http_error(400)))  # noqa: SLF001
    assert len(bridge._messages) == 20 and "0" not in bridge._messages  # noqa: SLF001
    await bridge.on_event(_reply("20"))  # Discord refuses the emoji
    assert channel.sent == ["ok"] * 3


async def test_mirroring_can_be_turned_off() -> None:
    bridge, channel, _ = _bridge(mirror_terminal=False)
    await bridge.on_event({"type": "user_message", "text": "private", "source": "terminal", "request_id": "t1"})
    await bridge.on_event({"type": "reply", "reply": "also", "input_source": "terminal", "display": "terminal"})
    assert channel.sent == []


async def test_errors_for_our_turns_only() -> None:
    bridge, channel, service = _bridge()
    await bridge.on_message(_message("hi", channel=channel))
    await bridge.on_event({"type": "error", "error": "busy", "request_id": service.sent[0]["request_id"]})
    await bridge.on_event({"type": "error", "error": "busy", "request_id": "someone else"})
    await bridge.on_event({"type": "orb_state", "state": "idle"})
    assert len(channel.sent) == 1 and channel.sent[0].startswith("Still answering")


@pytest.mark.parametrize("error", [_http_error(403, discord.Forbidden), _http_error(503, discord.DiscordServerError),
                                   ConnectionResetError()])
async def test_discord_send_failures_do_not_raise(error: Exception) -> None:
    bridge, channel, _ = _bridge()
    channel.fail_after, channel.error = 0, error
    await bridge.on_event({"type": "reply", "reply": "x", "input_source": "discord", "display": "all"})
    assert channel.sent == []


def test_long_messages_are_split() -> None:
    text = "word " * 900
    pieces = split_message(text)
    assert len(pieces) == 3 and all(len(p) <= 2000 for p in pieces) and " ".join(pieces) == text.strip()
    assert [len(p) for p in split_message("x" * 4001)] == [2000, 2000, 1]
    assert split_message("   ") == []


# ---------------------------------------------------------------- commands

CHATS = [
    {"chat_id": "2026-12-20-1210", "title": "Companion", "updated_at": "2026-12-21T10:00:00", "message_count": 2},
    {"chat_id": "2026-12-20-1209", "title": "Old", "updated_at": "2026-12-20T10:00:00", "message_count": 0},
]
RESPONSES = {
    "/history/list": CHATS,
    "/history/2026-12-20-1210/messages": [
        {"ts": "1", "role": "user", "content": "hello"}, {"ts": "2", "role": "assistant", "content": "what"},
    ],
    "/history/2026-12-20-1209/messages": [],
    "/status": {"ok_count": 7, "daily_limit": 500, "model": "some-model", "mood": {"energy": 0.5, "mischief": 0.25}},
}


async def _import(wanted: str, **channel_kw: Any) -> tuple[FakeChannel, list[str]]:
    bridge, channel, _ = _bridge(FakeService(RESPONSES))
    answers: list[str] = []

    async def respond(text: str) -> None:
        answers.append(text)

    await bridge.import_chat(wanted, "Ric", respond)
    return channel, answers


@pytest.mark.parametrize("wanted", ["2026-12-20-1210", "companion"])
async def test_import_replays_oldest_first_into_a_thread(wanted: str) -> None:
    channel, answers = await _import(wanted)
    (name, kind, thread), = channel.threads
    assert name == "Companion" and kind is discord.ChannelType.public_thread
    assert thread.sent == ["**Ric:** hello", "what", "*imported from terminal history*"]
    assert answers == [f"Importing 2 messages into {thread.mention}."] and channel.sent == []


async def test_import_unknown_or_empty_chat_creates_no_thread() -> None:
    channel, answers = await _import("2020-01-01-0000")
    assert channel.threads == [] and "No chat with that id" in answers[0]
    channel, answers = await _import("2026-12-20-1209")
    assert channel.threads == [] and "no messages" in answers[0]


async def test_import_stops_when_discord_refuses() -> None:
    bridge, channel, _ = _bridge(FakeService(RESPONSES))
    thread = FakeChannel(1)
    thread.fail_after = 1

    async def create_thread(**_kw: Any) -> FakeChannel:
        return thread

    channel.create_thread = create_thread  # type: ignore[method-assign]

    async def respond(_text: str) -> None:
        pass

    await bridge.import_chat("2026-12-20-1210", "Ric", respond)
    assert thread.sent == ["**Ric:** hello"]  # no footer claiming a finished import


async def test_chats_and_status_text() -> None:
    bridge, _channel, _ = _bridge(FakeService(RESPONSES))
    assert (await bridge.chats_text()).splitlines() == [
        "`2026-12-20-1210` Companion (2 messages)", "`2026-12-20-1209` Old (0 messages)",
    ]
    assert await bridge.status_text() == "Requests today: 7 / 500\nModel: some-model\nMood: energy 0.50, mischief 0.25"


class FakeInteraction:
    def __init__(self, channel_id: int = CHANNEL_ID) -> None:
        self.channel_id = channel_id
        self.user = types.SimpleNamespace(display_name="Ric")
        self.log: list[tuple[str, Any]] = []
        self.response = types.SimpleNamespace(send_message=self._send, defer=self._defer)
        self.followup = types.SimpleNamespace(send=self._followup)

    async def _send(self, text: str, *, ephemeral: bool = False) -> None:
        self.log.append(("ephemeral" if ephemeral else "message", text))

    async def _defer(self, *, thinking: bool = False) -> None:
        self.log.append(("defer", thinking))

    async def _followup(self, text: str) -> None:
        self.log.append(("followup", text))


async def test_registered_commands_answer_in_the_chat_channel_only() -> None:
    bot = NeuroBot(DiscordConfig(guild_id=1, chat_channel_id=CHANNEL_ID), FakeService(RESPONSES))  # type: ignore[arg-type]
    commands = {c.name: c for c in bot.tree.get_commands()}
    assert set(commands) == {"import", "chats", "status", "join", "leave", "vmute", "vcstatus"}
    assert bot.intents.message_content and bot.allowed_mentions.everyone is False

    here = FakeInteraction()
    await commands["status"].callback(here)
    assert here.log[0] == ("defer", True) and here.log[1][1].startswith("Requests today: 7 / 500")
    elsewhere = FakeInteraction(43)
    await commands["chats"].callback(elsewhere)
    assert elsewhere.log == [("ephemeral", "Use this in the companion channel.")]

    async def down(_path: str) -> Any:
        raise ServiceUnavailable("ClientConnectorError")

    bot.bridge.service.get_json = down
    broken = FakeInteraction()
    await commands["chats"].callback(broken)
    assert "isn't reachable" in broken.log[-1][1]

    bot.bridge.channel = channel = FakeChannel()
    bot.bridge.service = FakeService(RESPONSES)
    importing = FakeInteraction()
    await commands["import"].callback(importing, "Companion")
    assert channel.threads[0][2].sent[0] == "**Ric:** hello"


# ---------------------------------------------------------- service client


async def test_client_and_bridge_against_a_real_service() -> None:
    """Payload shape, reconnect after a restart with a new token, and the whole Discord round trip."""
    brain = FakeBrain()
    servers = [CompanionService(AppConfig(), brain, FakeTTS()), CompanionService(AppConfig(), brain, FakeTTS())]
    current: list[ServiceInfo | None] = [None]
    waits: list[float] = []

    async def find(_config: AppConfig) -> ServiceInfo | None:
        return current[0]

    async def sleep(seconds: float) -> None:
        waits.append(seconds)
        await asyncio.sleep(0.01)

    async def until(predicate: Any) -> None:
        async def loop() -> None:
            while not predicate():
                await asyncio.sleep(0.01)

        await asyncio.wait_for(loop(), 5)

    client = ServiceClient(AppConfig(), find=find, sleep=sleep)
    with pytest.raises(ServiceUnavailable):
        await client.connect()
    bridge, channel, _ = _bridge(client)
    task = None
    try:
        port = await servers[0].start(port=0, background=False)
        current[0] = ServiceInfo(port=port, token="wrong")
        with pytest.raises(ServiceUnavailable) as info:
            await client.connect()
        assert "wrong" not in str(info.value)
        current[0] = ServiceInfo(port=port, token=servers[0].token)
        await client.connect()
        assert list(servers[0]._kinds.values()) == ["discord"]  # noqa: SLF001
        task = asyncio.create_task(client.run(bridge.on_event))

        await bridge.on_message(_message("yo", channel=channel, attachments=(
            FakeAttachment("a.webp", "image/webp", b"webp"),)))
        await until(lambda: channel.sent)
        assert channel.sent == ["you said: yo"]  # the reply once, our own message not echoed
        assert brain.calls[0] == ("chat", "yo", (b"webp", "image/webp"))
        assert brain.chat_kwargs[0] == {"chat_id": "Companion", "input_source": "discord"}
        assert await client.get_json("/history/nope/messages") is None

        current[0] = None
        await servers[0].stop()
        await until(lambda: len(waits) >= 6)
        assert waits[:6] == [1, 2, 4, 8, 10, 10]
        assert await client.send_chat("lost", chat_id="Companion") is None
        port = await servers[1].start(port=0, background=False)
        current[0] = ServiceInfo(port=port, token=servers[1].token)
        await until(lambda: client.connected)
        await bridge.on_message(_message("back", channel=channel))
        await until(lambda: len(channel.sent) == 2)
        assert channel.sent[-1] == "you said: back"
    finally:
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await client.close()
        for server in servers:
            await server.stop()


async def test_chat_payload_shape() -> None:
    class Ws:
        closed = False
        sent: list[Any] = []

        async def send_json(self, payload: Any) -> None:
            self.sent.append(payload)

    client = ServiceClient(AppConfig())
    client._ws = ws = Ws()  # type: ignore[assignment]  # noqa: SLF001
    rid = await client.send_chat("look", chat_id="Companion", image=(b"img", "image/png"))
    assert rid and ws.sent == [{
        "type": "chat", "text": "look", "chat_id": "Companion", "source": "discord", "request_id": rid,
        "image_b64": base64.b64encode(b"img").decode(), "image_mime": "image/png",
    }]
    reply_to = {"message_id": "5", "author_name": "Neuro", "is_from_bot": True, "content": "hm"}
    await client.send_chat("why", chat_id="Companion", reply_to=reply_to)
    assert ws.sent[1]["reply_to"] == reply_to


def test_backoff() -> None:
    assert [backoff_delay(n) for n in (0, 1, 2, 3, 4, 5000)] == [1, 2, 4, 8, 10, 10]


# ---------------------------------------------------------- startup errors


def _no_keyring_token(monkeypatch: pytest.MonkeyPatch, value: str | None = None) -> None:
    monkeypatch.delenv("DISCORD_TOKEN", raising=False)
    fake = types.SimpleNamespace(get_password=lambda service, user: value if (service, user) == ("discord", "token")
                                 else None)
    monkeypatch.setitem(sys.modules, "keyring", fake)


def test_token_resolution(monkeypatch: pytest.MonkeyPatch) -> None:
    _no_keyring_token(monkeypatch, "from-keyring")
    assert resolve_token() == "from-keyring"
    monkeypatch.setenv("DISCORD_TOKEN", "from-env")
    assert resolve_token() == "from-env"
    _no_keyring_token(monkeypatch)
    with pytest.raises(BotConfigError, match="DISCORD_TOKEN"):
        resolve_token()


def _config_file(tmp_path: Path, body: str) -> str:
    path = tmp_path / "config.toml"
    path.write_text(f"[discord]\n{body}\n", encoding="utf-8")
    return str(path)


async def test_startup_errors_exit_non_zero(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                            caplog: pytest.LogCaptureFixture) -> None:
    async def no_login(self: Any, token: str) -> None:
        raise AssertionError("must not reach Discord")

    monkeypatch.setattr(NeuroBot, "start", no_login)
    _no_keyring_token(monkeypatch)
    assert await run(_config_file(tmp_path, "guild_id = 0")) == 1
    assert "guild_id and chat_channel_id" in caplog.text
    assert await run(_config_file(tmp_path, "guild_id = 1\nchat_channel_id = 2")) == 1
    assert "no Discord bot token" in caplog.text
    assert await run(_config_file(tmp_path, "enabled = false")) == 0

    async def rejected(self: Any, token: str) -> None:
        raise discord.LoginFailure("Improper token has been passed.")

    monkeypatch.setattr(NeuroBot, "start", rejected)
    monkeypatch.setenv("DISCORD_TOKEN", "sup3rs3cret")
    assert await run(_config_file(tmp_path, "guild_id = 1\nchat_channel_id = 2")) == 1
    assert "rejected the bot token" in caplog.text and "sup3rs3cret" not in caplog.text


async def test_ready_without_a_service_exits_non_zero(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                      caplog: pytest.LogCaptureFixture) -> None:
    async def nobody(_config: AppConfig) -> None:
        return None

    async def fetch_channel(self: Any, _id: int) -> FakeChannel:
        return FakeChannel()

    async def gateway(self: Any, token: str) -> None:
        await self.on_ready()

    monkeypatch.setattr(bot_module, "ServiceClient", lambda config: ServiceClient(config, find=nobody))
    monkeypatch.setattr(NeuroBot, "fetch_channel", fetch_channel)
    monkeypatch.setattr(NeuroBot, "start", gateway)
    monkeypatch.setenv("DISCORD_TOKEN", "t")
    assert await run(_config_file(tmp_path, "guild_id = 1\nchat_channel_id = 2")) == 1
    assert "start `python -m core.companion_service` first" in caplog.text


def test_owner_name_defaults_to_ricky(tmp_path: Path) -> None:
    assert load_discord_config(_config_file(tmp_path, "guild_id = 1")).owner_name == "ricky"
    assert load_discord_config(_config_file(tmp_path, 'owner_name = " "')).owner_name == "ricky"
    assert load_discord_config(_config_file(tmp_path, 'owner_name = "sam"')).owner_name == "sam"


def test_repo_config_has_a_discord_section() -> None:
    config = load_discord_config(REPO / "config.toml")
    assert config.active_chat_id == "Companion" and config.enabled
