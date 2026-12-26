"""Where a reminder goes if its channel is gone, and what the chat history hears of it. Offline."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
import types
from typing import Any

import pytest

discord = pytest.importorskip("discord")

from discord_bot.client import NeuroBot  # noqa: E402
from discord_bot.command_log import CommandLog  # noqa: E402
from discord_bot.config import DiscordConfig  # noqa: E402
from discord_bot.features import reminders as feature  # noqa: E402
from discord_bot.rp import ThreadRegistry  # noqa: E402
from tests.test_reminders import ALICE, CHANNEL_ID, MINUTE, Channel, Clock, _http_error, _store  # noqa: E402

MAIN_ID = 1
GONE = _http_error(404, discord.NotFound)
CLOSED = _http_error(403, discord.Forbidden)


class Posts:
    """The service, as far as the command log needs it."""

    def __init__(self, roleplay: bool = False) -> None:
        self.roleplay = roleplay
        self.posts: list[tuple[str, dict[str, Any]]] = []

    async def get_json(self, _path: str) -> Any:
        return {"mode": "roleplay"} if self.roleplay else None

    async def post_json(self, path: str, body: dict[str, Any], timeout_s: float | None = None) -> Any:
        self.posts.append((path, body))
        return {"ok": True}


def _log(service: Any) -> CommandLog:
    config = DiscordConfig(guild_id=1, chat_channel_id=MAIN_ID, owner_user_id=ALICE,
                           channels={str(MAIN_ID): "Companion", str(CHANNEL_ID): "Friends"})
    return CommandLog(config, service, ThreadRegistry())


def _reminders(store: Any, channels: dict[int, Any], service: Any = None, user: Any = None) -> Any:
    async def fetch_channel(_channel_id: int) -> Any:
        raise GONE

    bot = types.SimpleNamespace(get_channel=channels.get, fetch_channel=fetch_channel, get_user=lambda _id: user)
    return feature.Reminders(bot, store, main_channel_id=MAIN_ID, posted=_log(service or Posts()).reminded)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def store(tmp_path: Path, clock: Clock) -> Any:
    return _store(tmp_path / "memory" / "reminders.json", clock)


@pytest.mark.parametrize("error", [GONE, CLOSED])
async def test_a_reminder_whose_channel_is_gone_goes_to_the_main_one(
    store: Any, clock: Clock, caplog: pytest.LogCaptureFixture, error: Exception
) -> None:
    main, service = Channel(OSError("away")), Posts()
    reminders = _reminders(store, {CHANNEL_ID: Channel(error, error), MAIN_ID: main}, service)
    store.add(ALICE, CHANNEL_ID, MINUTE, "secret tea")
    clock.now += MINUTE
    await reminders.check()
    assert main.sent == [] and store.for_user(ALICE)  # the network was away: it is not lost
    await reminders.check()
    await reminders.check()
    (text, mentions), = main.sent
    assert text == "⏰ <@7> reminder: secret tea" + feature.HERE_INSTEAD and [user.id for user in mentions.users] == [ALICE]
    assert store.for_user(ALICE) == [] and "secret" not in caplog.text
    assert [body["chat_id"] for _, body in service.posts] == ["Companion"]


@pytest.mark.parametrize(("error", "note", "left"), [(GONE, feature.SERIES_ENDS, 0), (CLOSED, feature.HERE_INSTEAD, 1)])
async def test_a_series_whose_channel_is_gone_says_that_it_ends(
    store: Any, clock: Clock, error: Exception, note: str, left: int
) -> None:
    main = Channel()
    reminders = _reminders(store, {CHANNEL_ID: Channel(error), MAIN_ID: main})
    store.add(ALICE, CHANNEL_ID, "every 2 hours", "water")
    clock.now += timedelta(hours=2)
    await reminders.check()
    await reminders.check()
    assert [text for text, _ in main.sent] == ["⏰ <@7> reminder: water" + note] and len(store.for_user(ALICE)) == left


async def test_a_private_reminder_never_shows_its_text_in_the_main_channel(store: Any, clock: Clock) -> None:
    main, service = Channel(), Posts()
    reminders = _reminders(store, {MAIN_ID: main}, service, user=Channel(*[CLOSED] * 9))
    store.add(ALICE, CHANNEL_ID, MINUTE, "secret tea", private=True)
    for _ in range(9):
        clock.now += timedelta(hours=16)
        await reminders.check()
    (text, _), = main.sent
    assert feature.DM_REFUSED in text and "secret" not in text and service.posts == [] and store.for_user(ALICE) == []


async def test_neuro_hears_of_a_posted_reminder_but_not_of_a_private_one(store: Any, clock: Clock) -> None:
    channel, service, user = Channel(), Posts(), Channel()
    reminders = _reminders(store, {CHANNEL_ID: channel}, service, user)
    store.add(ALICE, CHANNEL_ID, MINUTE, "call mum")
    store.add(ALICE, CHANNEL_ID, MINUTE, "secret", private=True)
    clock.now += MINUTE
    await reminders.check()
    await reminders.check()
    assert len(channel.sent) == len(user.sent) == 1
    (path, body), = service.posts
    assert path == "/history/append" and body["chat_id"] == "Friends"
    assert body["turns"] == [{"role": "assistant", "content": "⏰ reminder: call mum"}]
    assert body["speaker"]["id"] == str(ALICE) and body["speaker"]["is_owner"]


async def test_what_cannot_be_recorded_costs_nothing(caplog: pytest.LogCaptureFixture) -> None:
    class Away(Posts):
        async def post_json(self, *_args: Any, **_kw: Any) -> Any:
            raise ConnectionError("secret")

    await _log(Away()).reminded(CHANNEL_ID, ALICE, "secret")
    assert "not recorded (ConnectionError)" in caplog.text and "secret" not in caplog.text
    roleplay, other = Posts(roleplay=True), Posts()
    await _log(roleplay).reminded(CHANNEL_ID, ALICE, "tea")
    await _log(other).reminded(999, ALICE, "tea")  # a thread
    assert roleplay.posts == other.posts == []


def test_the_feature_is_wired_to_the_command_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    made: list[Any] = []
    monkeypatch.setattr(feature, "register", lambda _bot, reminders, **_kw: made.append(reminders))
    bot = NeuroBot(DiscordConfig(guild_id=1, chat_channel_id=MAIN_ID), None)  # type: ignore[arg-type]
    config: Any = types.SimpleNamespace(paths=types.SimpleNamespace(memory_dir=str(tmp_path)),
                                        reminders=types.SimpleNamespace(max_per_user=5, dm_option=True))
    feature.setup(bot, lambda: config)
    assert made[0]._posted == bot.command_log.reminded and made[0].main_channel_id == MAIN_ID  # noqa: SLF001
