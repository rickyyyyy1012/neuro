"""Phase 7a: the Discord bot, offline. discord.py objects are fakes; nothing connects to Discord."""

from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timedelta, timezone
from itertools import count
import logging
from pathlib import Path
import subprocess
import sys
import types
from typing import Any

import pytest

discord = pytest.importorskip("discord")
import aiohttp  # noqa: E402

from core.companion_service import CompanionService  # noqa: E402
from core.config import AppConfig  # noqa: E402
from core.fakes import FakeBrain, FakeTTS  # noqa: E402
from core.service_link import ServiceInfo  # noqa: E402
from discord_bot import bot as bot_module, bridge_screen as screen_part, messages as messages_module  # noqa: E402
from discord_bot import screen as screen_module  # noqa: E402
from discord_bot.bot import run  # noqa: E402
from discord_bot.bridge import Bridge  # noqa: E402
from discord_bot.client import NeuroBot  # noqa: E402
from discord_bot.config import BotConfigError, DiscordConfig, load_discord_config, resolve_token  # noqa: E402
from discord_bot.messages import MAX_IMAGE_BYTES, TEXT_FILE_CHARS, split_message  # noqa: E402
from discord_bot.service_client import ServiceClient, ServiceUnavailable, backoff_delay  # noqa: E402

CHANNEL_ID, BOT_ID = 42, 999
FRIENDS_ID, OWNER_ID = 43, 7
MESSAGE_IDS = count(100_000)
TWO_CHANNELS = {str(CHANNEL_ID): "Companion", str(FRIENDS_ID): "Friends"}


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


class FakeTyping:
    """``channel.typing()``: counts who is inside, or refuses like Discord does."""

    def __init__(self, channel: Any) -> None:
        self.channel = channel

    async def __aenter__(self) -> None:
        if self.channel.typing_error is not None:
            raise self.channel.typing_error
        self.channel.typing_started += 1
        self.channel.typing_now += 1

    async def __aexit__(self, *_exc: Any) -> None:
        self.channel.typing_now -= 1


class FakeChannel:
    def __init__(self, channel_id: int = CHANNEL_ID) -> None:
        self.id = channel_id
        self.mention = f"<#{channel_id}>"
        self.sent: list[str] = []
        self.nonces: list[str | None] = []  # of every attempt
        self.posted: list[FakePosted] = []
        self.threads: list[tuple[str, Any, FakeChannel]] = []
        self.past: list[Any] = []  # what ``history`` finds, oldest first
        self.fail_after: int | None = None
        self.error: Exception = _http_error(503, discord.DiscordServerError)
        self.messages: dict[int, Any] = {}  # what fetch_message finds
        self.fetched: list[int] = []
        self.typing_started = self.typing_now = 0
        self.typing_error: Exception | None = None

    def typing(self) -> FakeTyping:
        return FakeTyping(self)

    async def send(self, text: str, *, nonce: str | None = None, suppress_embeds: bool = False) -> Any:
        self.nonces.append(nonce)
        if self.fail_after is not None and len(self.sent) >= self.fail_after:
            raise self.error
        self.sent.append(text)
        self.posted.append(FakePosted())
        return self.posted[-1]

    async def history(self, *, limit: int) -> Any:
        for message in self.past[::-1][:limit]:
            yield message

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
        self.proxy_url, self.width, self.height = "https://media.discordapp.net/a?ex=1&hm=2", 4000, 2000
        self.size = len(data) if size is None else size

    async def read(self) -> bytes:
        return self.data


def _message(text: str = "hi", *, channel: FakeChannel | None = None, author_id: int = OWNER_ID, bot: bool = False,
             name: str = "Ric",
             attachments: tuple[FakeAttachment, ...] = (), webhook_id: int | None = None, system: bool = False,
             reference: Any = None, at: datetime | None = None, **extra: Any) -> Any:
    return types.SimpleNamespace(
        id=next(MESSAGE_IDS), created_at=at or datetime.now(timezone.utc),
        **{"stickers": [], "poll": None, "message_snapshots": [], **extra},
        author=types.SimpleNamespace(id=author_id, bot=bot, display_name=name), channel=channel or FakeChannel(), clean_content=text,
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
                        reply_to: Any = None, speaker: Any = None, source: str = "discord",
                        channel_id: int | None = None, **typed: str) -> Any:
        if not self.up:
            return None
        self.sent.append({"text": text, "chat_id": chat_id, "image": image, "request_id": request_id,
                          "reply_to": reply_to, "speaker": speaker, "source": source, "channel_id": channel_id, **typed})
        return request_id

    async def get_json(self, path: str) -> Any:
        return self.responses.get(path)


def _bridge(service: Any = None, **config: Any) -> tuple[Bridge, FakeChannel, Any]:
    service = service or FakeService()
    bridge = Bridge(DiscordConfig(guild_id=1, chat_channel_id=CHANNEL_ID, **config), service)
    channel = FakeChannel()
    bridge.channel, bridge.bot_user_id = channel, BOT_ID
    return bridge, channel, service


def _two_channels(service: Any = None, **config: Any) -> tuple[Bridge, FakeChannel, FakeChannel, Any]:
    """The main channel (chat Companion) and a second one (chat Friends)."""
    bridge, main, service = _bridge(service, channels=dict(TWO_CHANNELS), owner_user_id=OWNER_ID, **config)
    friends = FakeChannel(FRIENDS_ID)
    bridge.channels = {FRIENDS_ID: friends}
    return bridge, main, friends, service


@pytest.fixture
def shots(monkeypatch: pytest.MonkeyPatch) -> list[bytes]:
    """Replaces the screen capture; every capture is recorded. No test looks at the real screen."""
    taken: list[bytes] = []

    def capture() -> bytes:
        taken.append(b"\x89PNG%d" % len(taken))
        return taken[-1]

    monkeypatch.setattr(screen_part, "capture_primary_png", capture)
    return taken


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
        _message("  ", channel=channel),  # nothing we know
    ):
        await bridge.on_message(message)
    assert service.sent == []


async def _no_download(_url: str) -> Any:
    raise aiohttp.ClientError


async def test_attachments(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(messages_module, "download", _no_download)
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
        FakeAttachment("mystery", None),
    )
    await bridge.on_message(_message("files", channel=channel, attachments=others))
    assert service.sent[-1]["image"] is None
    assert service.sent[-1]["text"].splitlines() == [
        "files", "[attachment: notes.pdf (you cannot open it)]",
        "[attachment: huge.png (the download failed, so you cannot see it)]", "[attachment: mystery (you cannot open it)]",
    ]

    await bridge.on_message(_message("both", channel=channel, attachments=(png, jpg)))
    assert service.sent[-1]["image"] == (b"\x89PNG", "image/png")
    assert service.sent[-1]["text"] == (
        "both\n[attachment: b.jpg (another picture, but you can see only the first one of a message)]")


@pytest.mark.parametrize(("size", "mime"), [(MAX_IMAGE_BYTES + 1, "image/png"), (10, "image/gif")])
async def test_a_picture_she_could_not_see_comes_smaller_from_discord(
    monkeypatch: pytest.MonkeyPatch, size: int, mime: str
) -> None:
    asked: list[str] = []

    async def download(url: str) -> tuple[bytes, str]:
        asked.append(url)
        return b"small", "image/webp"

    monkeypatch.setattr(messages_module, "download", download)
    bridge, channel, service = _bridge()
    await bridge.on_message(_message("look", channel=channel, attachments=(FakeAttachment("a", mime, size=size),)))
    assert service.sent[0]["image"] == (b"small", "image/webp") and service.sent[0]["text"] == "look"
    url, = asked
    assert "ex=1&hm=2" in url and "format=webp" in url and "width=1600&height=800" in url


async def test_a_text_file_is_read() -> None:
    """Discord turns a long paste into message.txt."""
    bridge, channel, service = _bridge()
    paste = FakeAttachment("message.txt", "text/plain; charset=utf-8", "\ufeffd\u00e9j\u00e0 vu\n".encode())
    await bridge.on_message(_message("", channel=channel, attachments=(paste, FakeAttachment("b.py", None, b"x"))))
    assert service.sent[-1]["text"] == "[attachment: message.txt]\nd\u00e9j\u00e0 vu\n[attachment: b.py (you cannot open it)]"
    long = FakeAttachment("a.log", "application/octet-stream", b"x" * (TEXT_FILE_CHARS + 5))
    await bridge.on_message(_message("why", channel=channel, attachments=(long,)))
    assert service.sent[-1]["text"].endswith("x\n[5 more characters left out]")
    await bridge.on_message(_message("", channel=channel, attachments=(FakeAttachment("b.txt", "text/plain", size=10**7),)))
    assert service.sent[-1]["text"] == "[attachment: b.txt (you cannot open it)]"


async def test_stickers_polls_and_forwarded_messages_are_not_dropped() -> None:
    named, texts = types.SimpleNamespace, []
    bridge, channel, service = _bridge()
    for extra in (
        {"stickers": [named(name="wave")]},
        {"message_snapshots": [named(content="see you at 8", attachments=[named(filename="map.png")])]},
        {"poll": named(question="Tea?", answers=[named(text="yes"), named(text="no")])},
    ):
        await bridge.on_message(_message("", channel=channel, **extra))
        texts.append(service.sent[-1]["text"])
    assert texts == ["[sticker: wave]", "[forwarded message: see you at 8 [attachment: map.png]]", "[poll: Tea? | yes | no]"]


async def test_service_down_is_said_in_the_channel() -> None:
    bridge, channel, service = _bridge()
    service.up = False
    await bridge.on_message(_message("hi", channel=channel))
    assert len(channel.sent) == 1 and "isn't reachable" in channel.sent[0]


THUMB = "\U0001f44d"


def _reaction(emoji: Any = None, *, user_id: int = OWNER_ID, channel_id: int = CHANNEL_ID, bot: bool = False) -> Any:
    return types.SimpleNamespace(
        user_id=user_id, channel_id=channel_id, message_id=555, emoji=emoji or discord.PartialEmoji(name=THUMB),
        member=types.SimpleNamespace(bot=bot, display_name="Alice"),
    )


@pytest.mark.parametrize(("emoji", "shown"), [
    (discord.PartialEmoji(name=THUMB), THUMB), (discord.PartialEmoji(name="kek", id=12), "<:kek:12>"),
])
async def test_a_reaction_on_a_bot_message_is_passed_on_and_not_waited_for(emoji: Any, shown: str) -> None:
    bridge, channel, service = _bridge(owner_name="sam", owner_user_id=OWNER_ID)
    channel.messages[555] = _referenced("y" * 300)
    await bridge.on_reaction(_reaction(emoji))
    sent, = service.sent
    assert sent["text"] == f'[sam reacted {shown} to your message: "{"y" * 200}"]'
    assert sent["source"] == "discord-reaction" and sent["chat_id"] == "Companion"
    assert sent["speaker"] == {"id": "7", "name": "sam", "is_owner": True}
    await bridge.on_event({"type": "user_message", "source": "discord-reaction", "text": sent["text"], "request_id": None})
    assert channel.sent == [] and not bridge._pending and not bridge._typing_tasks  # noqa: SLF001
    service.up = False
    await bridge.on_reaction(_reaction(emoji))
    assert channel.sent == []


async def test_a_guests_reaction_in_a_second_channel() -> None:
    bridge, main, friends, service = _two_channels()
    friends.messages[555] = _referenced("hm")
    await bridge.on_reaction(_reaction(user_id=8, channel_id=FRIENDS_ID))
    sent, = service.sent
    assert sent["text"] == f'[Alice reacted {THUMB} to your message: "hm"]' and sent["chat_id"] == "Friends"
    assert sent["speaker"] == {"id": "8", "name": "Alice", "is_owner": False}
    assert main.fetched == []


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
    for source, display in (("discord", "all"), ("screenshot", "all"), ("proactive", "all"), ("terminal", "terminal")):
        kind = "proactive" if source == "proactive" else "reply"
        await bridge.on_event({"type": kind, "id": "x", "reply": f"r-{source}",
                               "input_source": source, "display": display})
    assert channel.sent == ["r-discord", "r-screenshot", "r-proactive", "r-terminal"]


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
    await bridge.on_message(message)
    await bridge.on_event(_reply(service.sent[1]["request_id"]))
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
    await bridge.on_event({"type": "something_new"})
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


OWNER = types.SimpleNamespace(id=OWNER_ID, display_name="Ric")


async def _import(wanted: str) -> tuple[FakeChannel, list[str]]:
    bridge, channel, _ = _bridge(FakeService(RESPONSES), owner_user_id=OWNER_ID)
    answers: list[str] = []

    async def respond(text: str) -> None:
        answers.append(text)

    await bridge.import_chat(OWNER, wanted, channel, respond)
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
    bridge, channel, _ = _bridge(FakeService(RESPONSES), owner_user_id=OWNER_ID)
    thread = FakeChannel(1)
    thread.fail_after = 1

    async def create_thread(**_kw: Any) -> FakeChannel:
        return thread

    channel.create_thread = create_thread  # type: ignore[method-assign]

    async def respond(_text: str) -> None:
        pass

    await bridge.import_chat(OWNER, "2026-12-20-1210", channel, respond)
    assert thread.sent == ["**Ric:** hello"]  # no footer claiming a finished import


async def test_chats_and_status_text() -> None:
    bridge, _channel, _ = _bridge(FakeService(RESPONSES))
    assert (await bridge.chats_text()).splitlines() == [
        "`2026-12-20-1210` Companion (2 messages)", "`2026-12-20-1209` Old (0 messages)",
    ]
    assert await bridge.status_text() == "Requests today: 7 / 500\nModel: some-model\nMood: energy 0.50, mischief 0.25"
    bridge.service = FakeService({"/status": {**RESPONSES["/status"], "requests": {"a": 450, "b": 34}, "model_limit": 500}})
    assert (await bridge.status_text()).startswith("Requests today:\n- a: 450 / 500\n- b: 34 / 500\nModel: some-model\n")


class FakeInteraction:
    def __init__(self, channel_id: int = CHANNEL_ID) -> None:
        self.channel_id = channel_id
        self.channel = FakeChannel(channel_id)
        self.user = types.SimpleNamespace(id=OWNER_ID, display_name="Ric")
        self.log: list[tuple[str, Any]] = []
        self.response = types.SimpleNamespace(send_message=self._send, defer=self._defer)
        self.followup = types.SimpleNamespace(send=self._followup)
        self.extras: dict[str, Any] = {}

    async def _send(self, text: str, *, ephemeral: bool = False) -> None:
        self.log.append(("ephemeral" if ephemeral else "message", text))

    async def _defer(self, *, thinking: bool = False) -> None:
        self.log.append(("defer", thinking))

    async def _followup(self, text: str, *, suppress_embeds: bool = False) -> None:
        self.log.append(("followup", text))


@pytest.mark.parametrize(("owner", "user", "refusal"), [
    (OWNER_ID, OWNER_ID + 1, "Only my owner can see the saved chats."),
    (0, OWNER_ID, "Saved chats are locked until `owner_user_id` is set under [discord] in config.toml."),
    (0, 0, "Saved chats are locked until `owner_user_id` is set under [discord] in config.toml."),
])
async def test_only_the_owner_gets_at_the_saved_chats(owner: int, user: int, refusal: str) -> None:
    service = FakeService(RESPONSES)
    bot = NeuroBot(DiscordConfig(guild_id=1, chat_channel_id=CHANNEL_ID, owner_user_id=owner), service)  # type: ignore[arg-type]
    bot.bridge.roleplays.add(1000, chat_id="2026-12-20-1210", title="Secret", scenario_preview="")
    commands: dict[str, Any] = {c.name: c for c in bot.tree.get_commands()}
    rp_list = next(c for c in commands["rp"].commands if c.name == "list")
    for command, args in ((commands["chats"], ()), (commands["import"], ("Companion",)), (rp_list, ())):
        interaction = FakeInteraction()
        interaction.user = types.SimpleNamespace(id=user, display_name="Sam")
        await command.callback(interaction, *args)
        assert interaction.log == [("defer", True), ("followup", refusal)]
        assert interaction.channel.threads == [] and interaction.channel.sent == []


async def test_registered_commands_answer_in_the_chat_channel_only() -> None:
    bot = NeuroBot(DiscordConfig(guild_id=1, chat_channel_id=CHANNEL_ID, owner_user_id=OWNER_ID), FakeService(RESPONSES))  # type: ignore[arg-type]
    commands = {c.name: c for c in bot.tree.get_commands()}
    assert set(commands) == {"import", "chats", "status", "join", "leave", "vmute", "vcstatus", "screenshot",
                             "watch", "rp", "autovoice"}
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


async def test_commands_work_in_a_second_channel(shots: list[bytes]) -> None:
    config = DiscordConfig(guild_id=1, chat_channel_id=CHANNEL_ID, channels=dict(TWO_CHANNELS), owner_user_id=OWNER_ID)
    bot = NeuroBot(config, FakeService(RESPONSES))  # type: ignore[arg-type]
    commands = {c.name: c for c in bot.tree.get_commands()}
    bot.bridge.channel = main = FakeChannel()

    async def call(name: str, *args: Any) -> FakeInteraction:
        interaction = FakeInteraction(FRIENDS_ID)
        await commands[name].callback(interaction, *args)
        assert interaction.log[0] == ("defer", True)
        return interaction

    assert "Requests today: 7 / 500" in (await call("status")).log[1][1]
    assert "`2026-12-20-1210` Companion" in (await call("chats")).log[1][1]
    importing = await call("import", "Companion")
    assert importing.channel.threads[0][2].sent[0] == "**Ric:** hello" and main.threads == []

    shot = await call("screenshot")
    assert shot.log[1] == ("followup", "[screenshot] Look at my screen.")
    await call("screenshot", "  rate my desktop ")
    first, second = bot.bridge.service.sent  # type: ignore[attr-defined]
    assert first["text"] == "Look at my screen." and second["text"] == "rate my desktop"
    assert [first["image"], second["image"]] == [(png, "image/png") for png in shots] and len(shots) == 2
    assert first["chat_id"] == "Friends" and first["speaker"] == {"id": "7", "name": "Ric", "is_owner": True}
    await bot.bridge.on_event(_reply(first["request_id"], react=None))
    assert shot.channel.sent == ["ok"] and main.sent == []

    elsewhere = FakeInteraction(44)
    await commands["screenshot"].callback(elsewhere)
    assert elsewhere.log[0][0] == "ephemeral" and len(shots) == 2


# -------------------------------------------------- channels and speakers


async def test_each_channel_talks_to_its_own_chat_and_says_who_is_talking(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("DEBUG", logger="discord_bot")
    bridge, main, friends, service = _two_channels()
    await bridge.on_message(_message("mine", channel=main))
    await bridge.on_message(_message("hello", channel=friends, author_id=8, name="Alice"))
    assert [(s["chat_id"], s["speaker"]) for s in service.sent] == [
        ("Companion", {"id": "7", "name": "Ric", "is_owner": True}),
        ("Friends", {"id": "8", "name": "Alice", "is_owner": False}),
    ]
    await bridge.on_message(_message("nobody hears this", channel=FakeChannel(44)))
    assert len(service.sent) == 2 and "channel 44: not in [discord] channels" in caplog.text


async def test_without_an_owner_id_everyone_is_a_guest() -> None:
    bridge, channel, service = _bridge()
    await bridge.on_message(_message(channel=channel))
    assert service.sent[0]["speaker"]["is_owner"] is False


async def test_replies_and_errors_go_back_to_the_channel_that_asked() -> None:
    bridge, main, friends, service = _two_channels()
    for channel in (friends, main, friends):
        await bridge.on_message(_message(channel=channel))
    a, b, c = (s["request_id"] for s in service.sent)
    await bridge.on_event({"type": "error", "error": "busy", "request_id": c})
    # Answers may arrive in any order, and the origin wins over what the chat id says.
    await bridge.on_event({**_reply(b, react=None), "reply": "to main"})
    await bridge.on_event({**_reply(a, react=None), "reply": "to friends", "chat_id": "Companion"})
    assert main.sent == ["to main"]
    assert len(friends.sent) == 2 and friends.sent[0].startswith("Still answering") and friends.sent[1] == "to friends"
    assert not bridge._pending  # noqa: SLF001

    service.up = False
    await bridge.on_message(_message(channel=friends))
    assert "isn't reachable" in friends.sent[-1] and not bridge._pending  # noqa: SLF001


async def test_turns_we_did_not_send_follow_the_chat_or_go_to_the_main_channel() -> None:
    bridge, main, friends, _ = _two_channels()

    async def reply(text: str, chat_id: str | None, source: str = "discord", kind: str = "reply") -> None:
        display = "terminal" if source == "terminal" else "all"
        await bridge.on_event({"type": kind, "reply": text, "input_source": source, "display": display,
                               "request_id": None, "chat_id": chat_id})

    await reply("friends", "Friends")
    await reply("companion", "Companion")
    await reply("proactive", None, "proactive", "proactive")
    await reply("unmapped", "2026-12-20-1210", "screenshot")
    await reply("terminal", "Friends", "terminal")  # the mirror never leaves the main channel
    await bridge.on_event({"type": "user_message", "text": "typed", "source": "terminal", "chat_id": "Friends",
                           "request_id": "t1"})
    assert friends.sent == ["friends"]
    assert main.sent == ["companion", "proactive", "unmapped", "terminal", "**ricky (terminal)** — typed"]


async def test_registering_commands_does_not_hold_up_the_start() -> None:
    bot = NeuroBot(DiscordConfig(guild_id=1, chat_channel_id=CHANNEL_ID), FakeService())  # type: ignore[arg-type]
    syncing = asyncio.Event()

    async def rate_limited(**_kw: Any) -> None:  # discord.py waits, for up to a minute
        syncing.set()
        await asyncio.Event().wait()

    bot.tree.sync = rate_limited  # type: ignore[method-assign, assignment]
    await asyncio.wait_for(bot.setup_hook(), 1)
    await asyncio.wait_for(syncing.wait(), 1)
    bot.service.close = lambda: asyncio.sleep(0)  # type: ignore[method-assign, assignment]
    await asyncio.wait_for(bot.close(), 2)
    assert bot._sync_task is not None and bot._sync_task.cancelled()  # noqa: SLF001


async def test_ready_opens_every_mapped_channel(caplog: pytest.LogCaptureFixture) -> None:
    class Service(FakeService):
        async def connect(self) -> None: ...

        async def run(self, *_a: Any) -> None: ...

        async def close(self) -> None: ...

    config = DiscordConfig(guild_id=1, chat_channel_id=CHANNEL_ID, channels={**TWO_CHANNELS, "44": "Gone"})
    bot = NeuroBot(config, Service())  # type: ignore[arg-type]

    async def fetch_channel(channel_id: int) -> FakeChannel:
        if channel_id == 44:
            raise _http_error(403, discord.Forbidden)
        return FakeChannel(channel_id)

    bot.fetch_channel = fetch_channel  # type: ignore[method-assign, assignment]
    await bot.on_ready()
    assert bot.bridge.channel.id == CHANNEL_ID and list(bot.bridge.channels) == [FRIENDS_ID] and bot.exit_code == 0
    assert "cannot open channel 44" in caplog.text


# ------------------------------------------------------------- screenshots


@pytest.mark.parametrize("text", ["LOOK at my Screen please", "hey, what\u2019s on my screen?"])
async def test_a_trigger_phrase_attaches_a_screenshot(shots: list[bytes], text: str) -> None:
    bridge, _main, friends, service = _two_channels()
    await bridge.on_message(_message(text, channel=friends))
    sent, = service.sent
    assert sent["image"] == (shots[0], "image/png") and sent["text"] == text
    assert sent["chat_id"] == "Friends" and sent["speaker"] == {"id": "7", "name": "Ric", "is_owner": True}


@pytest.mark.parametrize(("owner_id", "user_id", "answer"), [
    (OWNER_ID, 8, "Only my owner"), (0, OWNER_ID, "`owner_user_id`"),  # not set: nobody, the owner included
])
async def test_only_the_owner_can_trigger_a_screenshot(shots: list[bytes], owner_id: int, user_id: int,
                                                       answer: str) -> None:
    bridge, channel, service = _bridge(owner_user_id=owner_id)
    message = _message("look at my screen", channel=channel, author_id=user_id)
    await bridge.on_message(message)
    assert service.sent[0]["text"] == "look at my screen" and service.sent[0]["image"] is None  # still a normal turn
    answers: list[str] = []

    async def respond(text: str) -> None:
        answers.append(text)

    await bridge.screenshot(message.author, channel, "peek", respond)
    assert answer in answers[0] and len(service.sent) == 1 and shots == []


async def test_no_screenshot_without_a_phrase_in_a_mapped_channel(shots: list[bytes]) -> None:
    bridge, main, _friends, service = _two_channels()
    await bridge.on_message(_message("my screen is dirty", channel=main))
    await bridge.on_message(_message("look at my screen", channel=FakeChannel(44)))
    own = FakeAttachment("a.png", "image/png", b"mine")  # their own picture is the one they mean
    await bridge.on_message(_message("look at my screen", channel=main, attachments=(own,)))
    assert shots == [] and [s["image"] for s in service.sent] == [None, (b"mine", "image/png")]


async def test_a_failed_capture_is_said_and_never_loses_the_message(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken() -> bytes:
        raise screen_module.ScreenCaptureError("ScreenShotError")

    monkeypatch.setattr(screen_part, "capture_primary_png", broken)
    bridge, channel, service = _bridge(owner_user_id=OWNER_ID)
    await bridge.on_message(_message("look at my screen", channel=channel))
    assert service.sent[0]["image"] is None
    assert service.sent[0]["text"] == "look at my screen\n[the screenshot could not be taken]"
    answers: list[str] = []

    async def respond(text: str) -> None:
        answers.append(text)

    await bridge.screenshot(_message().author, channel, None, respond)
    assert len(service.sent) == 1 and "couldn't take a screenshot" in answers[0]


def _fake_mss(monkeypatch: pytest.MonkeyPatch, png: bytes) -> list[Any]:
    grabbed: list[Any] = []

    class Screen:
        primary_monitor = {"left": 0, "top": 0, "width": 2, "height": 1}

        def __enter__(self) -> Screen:
            return self

        def __exit__(self, *exc: object) -> None: ...

        def grab(self, monitor: Any) -> Any:
            grabbed.append(monitor)
            return types.SimpleNamespace(rgb=b"rgbrgb", size=(2, 1))

    tools = types.ModuleType("mss.tools")
    tools.to_png = lambda rgb, size: png if (rgb, size) == (b"rgbrgb", (2, 1)) else None  # type: ignore[attr-defined]
    package = types.ModuleType("mss")
    package.MSS, package.tools = Screen, tools  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "mss", package)
    monkeypatch.setitem(sys.modules, "mss.tools", tools)
    return grabbed


def test_capture_takes_the_primary_monitor(monkeypatch: pytest.MonkeyPatch) -> None:
    grabbed = _fake_mss(monkeypatch, b"\x89PNGsmall")
    assert screen_module.capture_primary_png() == b"\x89PNGsmall"
    assert len(grabbed) == 1 and grabbed[0]["left"] == 0
    monkeypatch.setitem(sys.modules, "mss", None)  # not installed
    with pytest.raises(screen_module.ScreenCaptureError, match="ModuleNotFoundError"):
        screen_module.capture_primary_png()


def test_a_large_capture_is_scaled_down() -> None:
    image_module = pytest.importorskip("PIL.Image")
    import io
    import random

    noise = random.Random(1).randbytes(200 * 100 * 3)  # does not compress
    out = io.BytesIO()
    image_module.frombytes("RGB", (200, 100), noise).save(out, format="PNG")
    png = out.getvalue()
    assert screen_module.shrink_png(png, len(png)) is png
    small = screen_module.shrink_png(png, 20_000)
    assert len(small) <= 20_000
    with image_module.open(io.BytesIO(small)) as image:
        assert image.format == "PNG" and image.width < 200 and abs(image.width - 2 * image.height) <= 1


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
        assert brain.speakers[0] == {"id": "7", "name": "Ric", "is_owner": False}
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
    speaker = {"id": "8", "name": "Alice", "is_owner": False}
    await client.send_chat("hey", chat_id="Friends", speaker=speaker)
    assert ws.sent[2]["speaker"] == speaker and "speaker" not in ws.sent[1]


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


async def test_ready_without_a_service_waits_for_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                    caplog: pytest.LogCaptureFixture) -> None:
    async def nobody(_config: AppConfig) -> None:
        return None

    async def fetch_channel(self: Any, _id: int) -> FakeChannel:
        return FakeChannel()

    async def gateway(self: Any, token: str) -> None:
        await self.on_ready()
        assert self.bridge.channel is not None and not self._service_task.done()

    monkeypatch.setattr(bot_module, "ServiceClient", lambda config: ServiceClient(config, find=nobody))
    monkeypatch.setattr(NeuroBot, "fetch_channel", fetch_channel)
    monkeypatch.setattr(NeuroBot, "start", gateway)
    monkeypatch.setenv("DISCORD_TOKEN", "t")
    assert await run(_config_file(tmp_path, "guild_id = 1\nchat_channel_id = 2")) == 0
    assert "start `python -m core.companion_service`. Waiting" in caplog.text


def test_owner_name_defaults_to_ricky(tmp_path: Path) -> None:
    assert load_discord_config(_config_file(tmp_path, "guild_id = 1")).owner_name == "ricky"
    assert load_discord_config(_config_file(tmp_path, 'owner_name = " "')).owner_name == "ricky"
    assert load_discord_config(_config_file(tmp_path, 'owner_name = "sam"')).owner_name == "sam"


def test_the_old_single_channel_config_still_works(tmp_path: Path) -> None:
    config = load_discord_config(_config_file(tmp_path, "guild_id = 1\nchat_channel_id = 42"))
    assert config.channels == {"42": "Companion"} and config.owner_user_id == 0
    assert "look at my screen" in config.screen_trigger_phrases
    empty = load_discord_config(_config_file(tmp_path, "chat_channel_id = 42\nchannels = {}"))
    assert empty.channels == {"42": "Companion"}


def test_channels_owner_and_phrases_are_loaded(tmp_path: Path) -> None:
    body = ('guild_id = 1\nchat_channel_id = 42\nowner_user_id = 7\nscreen_trigger_phrases = ["peek", " "]\n'
            'channels = { "42" = "Companion", "43" = "Friends", "44" = "Friends" }')
    config = load_discord_config(_config_file(tmp_path, body))
    config.validate()
    assert config.owner_user_id == 7
    assert config.triggers_screenshot("Peek!") and not config.triggers_screenshot("hello there")  # " " is dropped
    assert (config.chat_for(43), config.chat_for(45), config.chat_for(None)) == ("Friends", None, None)
    assert [config.channel_for(c) for c in ("Friends", "Companion", None, "other")] == [43, 42, 42, 42]
    for bad in ('{ "general" = "Friends" }', '{ "43" = " " }'):
        with pytest.raises(BotConfigError, match="channels must map"):
            load_discord_config(_config_file(tmp_path, f"guild_id = 1\nchat_channel_id = 42\nchannels = {bad}")).validate()


def test_the_bot_is_on_and_has_a_chat_by_default(tmp_path: Path) -> None:
    config = load_discord_config(_config_file(tmp_path, "guild_id = 1\nchat_channel_id = 42"))
    assert config.active_chat_id and config.enabled
    assert not load_discord_config(_config_file(tmp_path, "enabled = false")).enabled


# --------------------------------------------------------------- the entry point


def test_noisy_libraries_only_log_problems(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(discord.utils, "setup_logging", lambda: None)  # it adds a handler for good
    reader = logging.getLogger("discord.ext.voice_recv.reader")
    others = [logging.getLogger(name) for name in ("discord.voice_state", "discord_bot", "discord_bot.voice")]
    before = [logger.getEffectiveLevel() for logger in others]
    levels = {name: logging.getLogger(name).level for name in bot_module.NOISY_LOGGERS}
    try:
        bot_module.set_up_logging()
        assert not reader.isEnabledFor(logging.INFO) and reader.isEnabledFor(logging.WARNING)
        assert not logging.getLogger("httpx2").isEnabledFor(logging.INFO)
        assert [logger.getEffectiveLevel() for logger in others] == before
    finally:
        for name, level in levels.items():
            logging.getLogger(name).setLevel(level)


def test_nothing_imports_the_entry_point() -> None:
    """It runs as ``__main__``: importing it by name would load it a second time."""
    code = (
        "import sys, discord_bot.client\n"
        "from importlib import import_module\n"
        "from discord_bot.features._registry import FEATURE_MODULES\n"
        "[import_module('discord_bot.features.' + name) for name in FEATURE_MODULES]\n"
        "assert 'discord_bot.bot' not in sys.modules"
    )
    done = subprocess.run([sys.executable, "-c", code], cwd=Path(bot_module.__file__).parents[1], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
