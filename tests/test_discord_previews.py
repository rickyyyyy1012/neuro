"""Discord opens no link by itself in a text that the model wrote or that comes from a file: the address could carry something out."""

from __future__ import annotations

from pathlib import Path
import types
from typing import Any

import pytest

pytest.importorskip("discord")

from core.config import AppConfig  # noqa: E402
from discord_bot.client import NeuroBot  # noqa: E402
from discord_bot.config import DiscordConfig  # noqa: E402
from discord_bot.features import doc_rag, tts_attach  # noqa: E402
from tests.test_discord_bot import CHANNEL_ID, OWNER, OWNER_ID, RESPONSES, FakeChannel, FakeInteraction, FakeService, _bridge  # noqa: E402
from tests.test_discord_rp import Replies, TextChannel, _setup  # noqa: E402
from tests.test_reminder_posting import MAIN_ID, _reminders  # noqa: E402
from tests.test_reminders import ALICE, MINUTE, Channel, Clock, _store  # noqa: E402

LINK = "https://example.com/?q=secret"


class Recorder:
    """Any ``send``: which texts came without ``suppress_embeds``."""

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.with_previews: list[str] = []

    async def __call__(self, text: str, *, suppress_embeds: bool = False, **_kw: Any) -> Any:
        self.sent.append(text)
        if not suppress_embeds:
            self.with_previews.append(text)
        return types.SimpleNamespace()


class Service(FakeService):
    async def post_json(self, _path: str, _body: Any, timeout_s: float | None = None) -> Any:
        return {"answer": f"See {LINK}", "documents": ["a.txt"]}

    async def post_for_audio(self, _path: str, _body: Any) -> tuple[bytes, str]:
        return b"ID3", ""


async def test_the_answer_to_a_command() -> None:
    bot: Any = NeuroBot(DiscordConfig(guild_id=1, chat_channel_id=CHANNEL_ID, owner_user_id=OWNER_ID), Service())  # type: ignore[arg-type]
    doc_rag.setup(bot, AppConfig)
    tts_attach.setup(bot, AppConfig)
    for command in (bot.tree.get_command("doc").get_command("ask"), bot.tree.get_command("say")):
        interaction: Any = FakeInteraction()
        interaction.followup.send = send = Recorder()
        await command.callback(interaction, LINK)
        assert LINK in send.sent[0] and send.with_previews == []


async def test_an_imported_chat() -> None:
    chat = [{"ts": "1", "role": role, "content": LINK} for role in ("user", "assistant")]
    bridge, channel, _ = _bridge(FakeService({**RESPONSES, "/history/2026-12-20-1210/messages": chat}), owner_user_id=OWNER_ID)
    thread: Any = FakeChannel(1)
    thread.send = send = Recorder()

    async def create_thread(**_kw: Any) -> Any:
        return thread

    channel.create_thread = create_thread  # type: ignore[method-assign]
    await bridge.import_chat(OWNER, "companion", channel, Replies())
    assert [text for text in send.sent if LINK in text] == [f"**Ric:** {LINK}", LINK]
    assert not any(LINK in text for text in send.with_previews)


async def test_the_title_that_the_model_gave_a_roleplay() -> None:
    bridge, channel, _ = _setup()
    send, create = Recorder(), channel.create_thread

    async def create_thread(**kw: Any) -> Any:
        thread = await create(**kw)
        thread.send = send  # type: ignore[method-assign]
        return thread

    channel.create_thread = create_thread  # type: ignore[method-assign]
    await bridge.rp_start(OWNER, channel, "at sea", LINK, Replies())
    assert LINK in send.sent[0] and send.with_previews == [] and isinstance(channel, TextChannel)


@pytest.mark.parametrize("private", [False, True])
async def test_a_reminder_which_she_may_have_set_herself(tmp_path: Path, private: bool) -> None:
    clock, target = Clock(), Channel()
    target.send = send = Recorder()  # type: ignore[method-assign, assignment]
    store = _store(tmp_path / "memory" / "reminders.json", clock)
    store.add(ALICE, MAIN_ID, MINUTE, LINK, private=private)
    clock.now += MINUTE
    await _reminders(store, {MAIN_ID: target}, user=target).check()
    assert len(send.sent) == 1 and LINK in send.sent[0] and send.with_previews == []
