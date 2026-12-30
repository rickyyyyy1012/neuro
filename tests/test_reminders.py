"""``/remind``: the store and the bot's part, offline. The clock is a list with the current time in it."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import types
from typing import Any

import pytest

from core.config import AppConfig, PathsSection, RemindersSection
from core.features import reminders as core_reminders
from core.features.reminders import TEXT_MAX_CHARS, ReminderError, ReminderStore, due_at

discord = pytest.importorskip("discord")

from discord_bot.client import NeuroBot  # noqa: E402
from discord_bot.config import DiscordConfig  # noqa: E402
from discord_bot.features import reminders as feature  # noqa: E402

CHANNEL_ID, ALICE, BOB = 42, 7, 8
START = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
MINUTE = timedelta(minutes=1)


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now


class Channel:
    def __init__(self, *errors: Exception) -> None:
        self.errors = list(errors)
        self.sent: list[tuple[str, Any]] = []
        self.nonces: list[str | None] = []

    async def send(self, text: str, *, allowed_mentions: Any = None, nonce: str | None = None, suppress_embeds: bool = False) -> None:
        if self.errors:
            raise self.errors.pop(0)
        self.sent.append((text, allowed_mentions))
        self.nonces.append(nonce)


class Interaction:
    def __init__(self, user_id: int = ALICE, channel_id: int = CHANNEL_ID) -> None:
        self.user, self.channel_id = types.SimpleNamespace(id=user_id), channel_id
        self.answers: list[str] = []
        self.response = types.SimpleNamespace(send_message=self._answer, defer=self._defer)
        self.followup = types.SimpleNamespace(send=self._answer)
        self.extras: dict[str, Any] = {}

    async def _answer(self, text: str, **_kw: Any) -> None:
        self.answers.append(text)

    async def _defer(self, **_kw: Any) -> None: ...


def _http_error(status: int, cls: Any) -> Exception:
    return cls(types.SimpleNamespace(status=status, reason="nope"), "nope")


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "memory" / "reminders.json"


def _store(path: Path, clock: Clock, cap: int = 50) -> ReminderStore:
    return ReminderStore(path, cap, clock=clock, sleep=lambda _s: None)


def _bot() -> NeuroBot:
    return NeuroBot(DiscordConfig(guild_id=1, chat_channel_id=CHANNEL_ID), None)  # type: ignore[arg-type]


def _reminders(store: ReminderStore, channels: dict[int, Any], fetch_error: Exception | None = None) -> Any:
    async def fetch_channel(_channel_id: int) -> Any:
        raise fetch_error or _http_error(404, discord.NotFound)

    return feature.Reminders(types.SimpleNamespace(get_channel=channels.get, fetch_channel=fetch_channel), store)


# ------------------------------------------------------------------ times


def test_times_in_and_out_of_bounds() -> None:
    assert due_at("10s", START) == START + timedelta(seconds=10) and due_at(" 2H ", START) == START + timedelta(hours=2)
    for text in ("9s", "0m", "367d"):
        with pytest.raises(ReminderError, match="between 10 seconds and a year"):
            due_at(text, START)
    with pytest.raises(ReminderError, match="passed already"):
        due_at("2026-01-01 09:00", START)
    for text in ("", "10", "soon", "every day at 9:00", "9" * 5000 + "s"):
        with pytest.raises(ReminderError, match="like 10m, .* every 2 hours"):
            due_at(text, START)


# ------------------------------------------------------------------ the store


def test_reminders_survive_a_restart_and_ids_are_not_reused(path: Path, clock: Clock) -> None:
    store = _store(path, clock)
    first = store.add(ALICE, CHANNEL_ID, MINUTE, " tea é ")
    second = store.add(ALICE, CHANNEL_ID, timedelta(seconds=30), "bus")
    assert first.text == "tea é" and first.due == START + MINUTE
    assert json.loads(path.read_text(encoding="utf-8"))["reminders"][0]["due"] == "2026-01-02T03:05:05+00:00"

    again = _store(path, clock)
    assert again.for_user(ALICE) == [second, first] and again.for_user(BOB) == []
    assert again.remove(second.id, ALICE)
    assert _store(path, clock).add(ALICE, CHANNEL_ID, MINUTE, "x").id not in (first.id, second.id)


def test_due(path: Path, clock: Clock) -> None:
    store = _store(path, clock)
    reminder = store.add(ALICE, CHANNEL_ID, MINUTE, "tea")
    clock.now += MINUTE - timedelta(seconds=1)
    assert store.due() == []
    clock.now += timedelta(seconds=1)
    assert store.due() == [reminder]


def test_cap_is_per_user(path: Path, clock: Clock) -> None:
    store = _store(path, clock, cap=2)
    first = store.add(ALICE, CHANNEL_ID, MINUTE, "a")
    store.add(ALICE, CHANNEL_ID, MINUTE, "b")
    with pytest.raises(ReminderError, match="already have 2"):
        store.add(ALICE, CHANNEL_ID, MINUTE, "c")
    store.add(BOB, CHANNEL_ID, MINUTE, "c")
    store.remove(first.id, ALICE)
    store.add(ALICE, CHANNEL_ID, MINUTE, "c")


def test_text_limits(path: Path, clock: Clock) -> None:
    store = _store(path, clock)
    for text in ("  ", "x" * (TEXT_MAX_CHARS + 1)):
        with pytest.raises(ReminderError):
            store.add(ALICE, CHANNEL_ID, MINUTE, text)
    assert not path.exists()


@pytest.mark.parametrize("content", [
    b"{oops", b"", b"\xff\xfe", b"[]", b"null", b'{"next_id": 1}',
    b'{"next_id": 2, "reminders": [{"id": 1, "user_id": 7, "channel_id": 42, "due": "2026-01-01T00:00:00", "text": "x"}]}',
])
def test_a_corrupt_file_is_kept_aside(path: Path, clock: Clock, content: bytes) -> None:
    path.parent.mkdir()
    path.write_bytes(content)
    store = _store(path, clock)
    assert store.for_user(ALICE) == []
    store.add(ALICE, CHANNEL_ID, MINUTE, "tea")
    aside, = path.parent.glob("reminders.corrupt-*.json")
    assert aside.read_bytes() == content
    assert len(_store(path, clock).for_user(ALICE)) == 1


def _failing_replace(monkeypatch: pytest.MonkeyPatch, failures: int) -> None:
    left, real = [failures], os.replace

    def replace(source: Any, target: Any) -> None:
        if left[0]:
            left[0] -= 1
            raise PermissionError("in use")
        real(source, target)

    monkeypatch.setattr(core_reminders.os, "replace", replace)


def test_a_file_in_use_is_tried_again(path: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    store = _store(path, clock)
    _failing_replace(monkeypatch, core_reminders.FILE_ATTEMPTS - 1)
    store.add(ALICE, CHANNEL_ID, MINUTE, "tea")
    assert len(_store(path, clock).for_user(ALICE)) == 1


def test_a_reminder_that_cannot_be_saved_is_not_pending(
    path: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store(path, clock)
    _failing_replace(monkeypatch, core_reminders.FILE_ATTEMPTS)
    with pytest.raises(OSError):
        store.add(ALICE, CHANNEL_ID, MINUTE, "tea")
    assert store.for_user(ALICE) == []


# ------------------------------------------------------------------ posting


async def test_due_reminders_are_posted_once_and_ping_only_their_user(path: Path, clock: Clock) -> None:
    store, channel = _store(path, clock), Channel()
    reminders = _reminders(store, {CHANNEL_ID: channel})
    store.add(ALICE, CHANNEL_ID, MINUTE, "tea @everyone <@8> <@&9>")
    await reminders.check()
    assert channel.sent == []
    clock.now += MINUTE
    await reminders.check()
    await reminders.check()
    (text, mentions), = channel.sent
    assert text == "⏰ <@7> reminder: tea @everyone <@8> <@&9>"
    # as discord.py sends it: merged into the bot's own default
    assert _bot().allowed_mentions.merge(mentions).to_dict() == {"parse": [], "users": [ALICE]}
    assert _store(path, clock).for_user(ALICE) == []


async def test_an_overdue_reminder_fires_after_a_restart(path: Path, clock: Clock) -> None:
    _store(path, clock).add(ALICE, CHANNEL_ID, MINUTE, "tea")
    clock.now += timedelta(days=2)
    channel = Channel()
    await _reminders(_store(path, clock), {CHANNEL_ID: channel}).check()
    (text, _), = channel.sent
    assert text.startswith("⏰ <@7> reminder: tea\n-# It was due <t:") and text.endswith("but I was offline.")


async def test_a_temporary_failure_is_retried_and_does_not_stop_the_others(
    path: Path, clock: Clock, caplog: pytest.LogCaptureFixture
) -> None:
    store, other = _store(path, clock), Channel()
    flaky = Channel(_http_error(503, discord.DiscordServerError), OSError("no network"))
    reminders = _reminders(store, {CHANNEL_ID: flaky, 43: other})
    store.add(ALICE, CHANNEL_ID, MINUTE, "secret tea")
    store.add(BOB, 43, MINUTE, "bus")
    clock.now += MINUTE
    await reminders.check()
    assert flaky.sent == [] and len(other.sent) == 1 and len(store.for_user(ALICE)) == 1
    await reminders.check()
    assert flaky.sent == []
    await reminders.check()
    assert len(flaky.sent) == 1 and len(other.sent) == 1 and store.for_user(ALICE) == []
    assert "not posted (DiscordServerError)" in caplog.text and "secret" not in caplog.text


@pytest.mark.parametrize("error", [_http_error(404, discord.NotFound), _http_error(403, discord.Forbidden)])
@pytest.mark.parametrize("cached", [True, False])
async def test_an_unreachable_channel_drops_the_reminder(
    path: Path, clock: Clock, caplog: pytest.LogCaptureFixture, error: Exception, cached: bool
) -> None:
    store = _store(path, clock)
    store.add(ALICE, CHANNEL_ID, MINUTE, "secret tea")
    clock.now += MINUTE
    await _reminders(store, {CHANNEL_ID: Channel(error)} if cached else {}, error).check()
    assert _store(path, clock).for_user(ALICE) == []
    assert "dropped" in caplog.text and "secret" not in caplog.text


async def test_a_posted_reminder_is_not_repeated_when_the_file_cannot_be_written(
    path: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, channel = _store(path, clock), Channel()
    reminders = _reminders(store, {CHANNEL_ID: channel})
    store.add(ALICE, CHANNEL_ID, MINUTE, "tea")
    clock.now += MINUTE
    _failing_replace(monkeypatch, core_reminders.FILE_ATTEMPTS)
    await reminders.check()
    assert len(_store(path, clock).for_user(ALICE)) == 1  # still in the file
    await reminders.check()
    assert len(channel.sent) == 1 and _store(path, clock).for_user(ALICE) == []


async def test_the_loop_checks_at_once_and_then_every_20_seconds(path: Path, clock: Clock) -> None:
    store, channel, slept = _store(path, clock), Channel(), []
    reminders = _reminders(store, {CHANNEL_ID: channel})
    store.add(ALICE, CHANNEL_ID, timedelta(seconds=30), "tea")

    async def sleep(seconds: float) -> None:
        slept.append((seconds, len(channel.sent)))
        clock.now += timedelta(seconds=seconds)
        if len(slept) == 3:
            raise asyncio.CancelledError

    reminders._sleep = sleep  # noqa: SLF001
    with pytest.raises(asyncio.CancelledError):
        await reminders.run()
    assert slept == [(20.0, 0), (20.0, 0), (20.0, 1)]


# ------------------------------------------------------------------ private ones


def _private(store: ReminderStore, user: Any, channel: Any) -> Any:
    """Reminders whose bot knows one user (or fails to fetch them, if ``user`` is an error) and one channel."""
    async def fetch_user(_user_id: int) -> Any:
        if isinstance(user, Exception):
            raise user
        return user

    return feature.Reminders(
        types.SimpleNamespace(get_channel=lambda _id: channel, get_user=lambda _id: None, fetch_user=fetch_user), store)


async def test_a_private_reminder_is_a_direct_message(path: Path, clock: Clock) -> None:
    user, channel = Channel(), Channel()
    _store(path, clock).add(ALICE, CHANNEL_ID, MINUTE, "secret tea", private=True)
    clock.now += MINUTE
    store = _store(path, clock)  # it is still private after a restart
    await _private(store, user, channel).check()
    assert [text for text, _ in user.sent] == ["⏰ Reminder: secret tea"] and channel.sent == []
    assert _store(path, clock).for_user(ALICE) == []


@pytest.mark.parametrize("error", [_http_error(404, discord.NotFound), _http_error(403, discord.Forbidden)])
async def test_a_refused_direct_message_is_said_once_and_tried_again(
    path: Path, clock: Clock, caplog: pytest.LogCaptureFixture, error: Exception
) -> None:
    user, channel = Channel(error, error), Channel()
    _store(path, clock).add(ALICE, CHANNEL_ID, MINUTE, "secret tea", private=True)
    clock.now += MINUTE
    for delay in feature.DM_RETRY_DELAYS[:2]:
        reminders = _private(_store(path, clock), user, channel)  # restarts do not make it say so again
        await reminders.check()
        await reminders.check()
        kept, = _store(path, clock).for_user(ALICE)
        assert kept.due == clock.now + delay and kept.text == "secret tea" and user.sent == []
        clock.now += delay
    (text, mentions), = channel.sent
    assert text == f"⏰ <@{ALICE}> {feature.DM_REFUSED} for about a day, then I drop it."
    assert _bot().allowed_mentions.merge(mentions).to_dict() == {"parse": [], "users": [ALICE]}
    await _private(_store(path, clock), user, channel).check()
    assert len(user.sent) == 1 and len(channel.sent) == 1 and _store(path, clock).for_user(ALICE) == []
    assert "secret" not in caplog.text


@pytest.mark.parametrize("channel_error", [None, _http_error(403, discord.Forbidden)])
async def test_a_direct_message_that_is_always_refused_is_dropped_after_a_day(
    path: Path, clock: Clock, channel_error: Exception | None
) -> None:
    store, channel = _store(path, clock), Channel(*[channel_error] if channel_error else [])
    reminders = _private(store, _http_error(404, discord.NotFound), channel)
    store.add(ALICE, CHANNEL_ID, MINUTE, "tea", private=True)
    clock.now += MINUTE
    checks = 0
    while store.for_user(ALICE):
        await reminders.check()
        checks += 1
        clock.now += max(feature.DM_RETRY_DELAYS)
    assert checks == len(feature.DM_RETRY_DELAYS) + 1 and len(channel.sent) == (0 if channel_error else 1)
    assert timedelta(hours=23) < sum(feature.DM_RETRY_DELAYS, timedelta()) < timedelta(hours=25)


async def test_temporary_errors_do_not_count_as_refused(path: Path, clock: Clock) -> None:
    store = _store(path, clock)
    down, refused = _http_error(503, discord.DiscordServerError), _http_error(403, discord.Forbidden)
    user, channel = Channel(down, refused, refused), Channel(down)
    reminders = _private(store, user, channel)
    reminder = store.add(ALICE, CHANNEL_ID, MINUTE, "tea", private=True)
    clock.now += MINUTE
    await reminders.check()  # the direct message fails for a moment
    await reminders.check()  # it is refused, and the channel fails for a moment: nobody was told yet
    assert store.for_user(ALICE) == [reminder] and channel.sent == []
    await reminders.check()
    assert len(channel.sent) == 1 and store.for_user(ALICE)[0].dm_refusals == 1


async def test_one_cancelled_while_it_is_refused_stays_cancelled(path: Path, clock: Clock) -> None:
    store = _store(path, clock)
    reminder = store.add(ALICE, CHANNEL_ID, MINUTE, "tea", private=True)
    assert store.remove(reminder.id, ALICE)
    store.refused(reminder.id, MINUTE)
    assert store.for_user(ALICE) == []


def test_the_list_hides_private_text(path: Path, clock: Clock) -> None:
    store = _store(path, clock)
    store.add(ALICE, CHANNEL_ID, MINUTE, "secret tea", private=True)
    store.add(ALICE, CHANNEL_ID, 2 * MINUTE, "bus")
    first, second = feature.list_text(store.for_user(ALICE)).splitlines()
    assert first.startswith("`1` <t:") and first.endswith(": (private)") and second.endswith(": bus")


def test_a_file_from_before_private_reminders_loads(path: Path, clock: Clock) -> None:
    path.parent.mkdir()
    old = {"id": 1, "user_id": ALICE, "channel_id": CHANNEL_ID, "due": "2026-01-02T03:05:05+00:00", "text": "tea"}
    path.write_text(json.dumps({"next_id": 2, "reminders": [old]}), encoding="utf-8")
    reminder, = _store(path, clock).for_user(ALICE)
    assert (reminder.text, reminder.private, reminder.dm_refusals) == ("tea", False, 0)
    assert core_reminders.pending_for(path.parent, ALICE) == [reminder]


@pytest.mark.parametrize("dm_option", [True, False])
async def test_the_private_option(tmp_path: Path, dm_option: bool) -> None:
    bot = _bot()
    config = AppConfig(paths=PathsSection(memory_dir=str(tmp_path)), reminders=RemindersSection(dm_option=dm_option))
    feature.setup(bot, lambda: config)
    remind: Any = bot.tree.get_command("remind").get_command("in")  # type: ignore[union-attr]
    options = {p.name: p for p in remind.parameters}
    assert list(options) == ["duration", "text"] + ["private"] * dm_option
    if dm_option:
        assert not options["private"].required and options["private"].description == "Send it as a direct message"
        interaction = Interaction()
        await remind.callback(interaction, "10m", "secret tea", True)
        answer, = interaction.answers
        assert "direct message" in answer and "secret" not in answer
        saved, = core_reminders.pending_for(tmp_path, ALICE)
        assert saved.private and saved.text == "secret tea"


# ------------------------------------------------------------------ commands


async def test_commands(tmp_path: Path) -> None:
    bot = _bot()
    config = AppConfig(paths=PathsSection(memory_dir=str(tmp_path)), reminders=RemindersSection(max_per_user=1))
    feature.setup(bot, lambda: config)
    commands = {c.name: c for c in bot.tree.get_commands()}
    remind = commands["remind"].get_command("in")  # type: ignore[union-attr]
    assert len(bot._loops) == 1  # noqa: SLF001

    async def call(command: Any, *args: Any, user: int = ALICE, channel: int = CHANNEL_ID) -> str:
        interaction = Interaction(user, channel)
        await command.callback(interaction, *args)
        answer, = interaction.answers
        return answer

    assert await call(remind, "10m", "tea", channel=43) == "Use this in the companion channel."
    assert "like 10m, 2h, 18:30" in await call(remind, "soon", "tea")
    assert (await call(remind, "10m", "tea")).startswith("Reminder `1` is set for <t:")
    assert "already have 1" in await call(remind, "10m", "more tea")
    listed = await call(commands["reminders"])
    assert listed.startswith("`1` <t:") and ":R>" in listed and listed.endswith(": tea")
    assert await call(commands["reminders"], user=BOB) == "You have no reminders."

    assert "You have no reminder `1`" in await call(commands["unremind"], 1, user=BOB)
    assert await call(commands["reminders"]) == listed
    assert "cancelled" in await call(commands["unremind"], 1)
    assert "You have no reminder `1`" in await call(commands["unremind"], 1)


async def test_a_reminder_that_cannot_be_saved_is_said(
    path: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    reminders, answers = _reminders(_store(path, clock), {}), []

    async def respond(text: str) -> None:
        answers.append(text)

    _failing_replace(monkeypatch, core_reminders.FILE_ATTEMPTS)
    await reminders.add(ALICE, CHANNEL_ID, "10m", "tea", respond)
    assert "couldn't save" in answers[0]


def test_messages_fit_in_2000_characters(path: Path, clock: Clock) -> None:
    store = _store(path, clock)
    for _ in range(50):
        store.add(ALICE, CHANNEL_ID, MINUTE, "x" * TEXT_MAX_CHARS)
    text = feature.list_text(store.for_user(ALICE))
    shown = text.count("\n")
    assert len(text) <= 2000 and text.endswith(f"... and {50 - shown} more")
    assert len(f"⏰ <@{10**19}> reminder: ") + TEXT_MAX_CHARS <= 2000


# ------------------------------------------------------------------ the inbox: reminders that the service hands over


def _hand_over(path: Path, clock: Clock, text: str = "tea", *, channel: int = CHANNEL_ID, private: bool = False,
               delay: timedelta = MINUTE, cap: int = 50) -> None:
    core_reminders.hand_over(path.parent, ALICE, channel, clock.now + delay, text, private=private, max_per_user=cap)


def _inbox(path: Path) -> list[str]:
    return sorted(p.name for p in (path.parent / core_reminders.INBOX_DIR).iterdir())


async def test_a_handed_over_reminder_is_posted_when_it_is_due(path: Path, clock: Clock) -> None:
    channel = Channel()
    reminders = _reminders(_store(path, clock), {CHANNEL_ID: channel})
    _hand_over(path, clock)
    waiting, = core_reminders.pending_for(path.parent, ALICE)
    assert waiting.id == 0 and waiting.due == START + MINUTE
    clock.now += MINUTE / 2  # the due time does not shift with the moment the bot takes it
    await reminders.check()
    assert channel.sent == [] and _inbox(path) == []
    saved, = core_reminders.pending_for(path.parent, ALICE)
    assert (saved.id, saved.due, saved.text) == (1, START + MINUTE, "tea")
    clock.now += MINUTE / 2
    await _reminders(_store(path, clock), {CHANNEL_ID: channel}).check()  # after a restart
    assert [text for text, _ in channel.sent] == [f"⏰ <@{ALICE}> reminder: tea"]
    assert core_reminders.pending_for(path.parent, ALICE) == []


async def test_one_from_the_pc_goes_to_the_main_channel(tmp_path: Path, clock: Clock) -> None:
    bot = _bot()
    config = AppConfig(paths=PathsSection(memory_dir=str(tmp_path)))
    feature.setup(bot, lambda: config)
    core_reminders.hand_over(tmp_path, ALICE, core_reminders.MAIN_CHANNEL, datetime.now(timezone.utc) + MINUTE, "tea",
                             private=False, max_per_user=50)
    interaction = Interaction()
    await bot.tree.get_command("reminders").callback(interaction)  # type: ignore[union-attr]
    answer, = interaction.answers
    assert answer.startswith("`1` <t:") and answer.endswith(": tea")  # at once, not only after the next check
    saved, = core_reminders.pending_for(tmp_path, ALICE)
    assert saved.channel_id == CHANNEL_ID


async def test_what_waited_while_the_bot_was_off_comes_late_but_comes(path: Path, clock: Clock) -> None:
    _hand_over(path, clock, private=True)
    clock.now += timedelta(days=3)
    user = Channel()
    await _private(_store(path, clock), user, Channel()).check()
    (text, _), = user.sent
    assert text.startswith("⏰ Reminder: tea\n-# It was due <t:") and _inbox(path) == []


async def test_a_file_that_cannot_be_deleted_is_not_taken_twice(
    path: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same as a crash between saving and deleting; and here the reminder is even posted before the restart."""
    def unlink(_path: Path, missing_ok: bool = False) -> None:
        raise PermissionError("in use")

    channel = Channel()
    _hand_over(path, clock)
    clock.now += MINUTE
    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", unlink)
        store = _store(path, clock)
        store.take_inbox(1)
        store.take_inbox(1)
        assert len(store.for_user(ALICE)) == len(core_reminders.pending_for(path.parent, ALICE)) == 1
        await _reminders(store, {CHANNEL_ID: channel}).check()
        await _reminders(_store(path, clock), {CHANNEL_ID: channel}).check()
    assert len(channel.sent) == 1 and len(_inbox(path)) == 1
    await _reminders(_store(path, clock), {CHANNEL_ID: channel}).check()
    assert len(channel.sent) == 1 and _inbox(path) == []


def test_a_request_that_cannot_be_saved_stays(path: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    store = _store(path, clock)
    _hand_over(path, clock)
    with monkeypatch.context() as patch:
        _failing_replace(patch, core_reminders.FILE_ATTEMPTS)
        store.take_inbox(1)
        assert store.for_user(ALICE) == [] and len(_inbox(path)) == 1
    store.take_inbox(1)
    assert len(store.for_user(ALICE)) == 1 and _inbox(path) == []


@pytest.mark.parametrize("change", [
    b"{oops", b"[]", {"due": "2026-01-02T03:05:05"}, {"user_id": 0}, {"channel_id": -1}, {"text": " "},
    {"text": "secret" * 1000}, {"text": "secret \ud800"},
])
def test_a_damaged_request_is_set_aside(
    path: Path, clock: Clock, caplog: pytest.LogCaptureFixture, change: Any
) -> None:
    _hand_over(path, clock, "secret one")
    name, = _inbox(path)
    file = path.parent / core_reminders.INBOX_DIR / name
    if isinstance(change, dict):
        change = json.dumps({**json.loads(file.read_bytes()), **change}).encode()
    file.write_bytes(change)
    _hand_over(path, clock, "bus")
    store = _store(path, clock)
    store.take_inbox(1)
    assert [r.text for r in store.for_user(ALICE)] == ["bus"]
    assert _inbox(path) == [name.replace(".json", ".damaged")]
    assert name in caplog.text and "secret" not in caplog.text


def test_the_cap_of_the_inbox(path: Path, clock: Clock) -> None:
    store = _store(path, clock, cap=2)
    first = store.add(ALICE, CHANNEL_ID, timedelta(hours=1), "a")
    _hand_over(path, clock, "b", cap=2)
    with pytest.raises(ReminderError, match="already have 2"):
        _hand_over(path, clock, "c", cap=2)
    store.add(ALICE, CHANNEL_ID, timedelta(hours=1), "d")  # it got ahead of "b", which the user was promised
    store.take_inbox(1)
    assert [r.text for r in store.for_user(ALICE)] == ["a", "d"] and len(_inbox(path)) == 1
    clock.now += MINUTE
    store.take_inbox(1)
    assert [r.text for r in store.due()] == ["b"] and _inbox(path) == []
    assert store.remove(first.id, ALICE)


def test_a_request_that_cannot_be_written_leaves_nothing(
    path: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _failing_replace(monkeypatch, 1)
    with pytest.raises(OSError):
        _hand_over(path, clock)
    with pytest.raises(ValueError):
        _hand_over(path, clock, "\ud800")
    assert _inbox(path) == []


# ---------------------------------------------------------------- cancelled


def _cancel_all(path: Path) -> None:
    for reminder in core_reminders.pending_for(path.parent, ALICE):
        core_reminders.cancel(path.parent, reminder)


def test_the_service_can_cancel_one_that_the_bot_has(path: Path, clock: Clock) -> None:
    store = _store(path, clock)
    store.add(ALICE, CHANNEL_ID, MINUTE, "tea")
    store.add(ALICE, CHANNEL_ID, timedelta(hours=1), "bus")
    core_reminders.cancel(path.parent, core_reminders.pending_for(path.parent, ALICE)[0])
    assert [r.text for r in core_reminders.pending_for(path.parent, ALICE)] == ["bus"]  # at once, also before the bot knows
    store.take_inbox(1)
    assert [r.text for r in _store(path, clock).for_user(ALICE)] == ["bus"] and _inbox(path) == []


def test_one_that_still_waits_can_be_cancelled_and_set_again(path: Path, clock: Clock) -> None:
    _hand_over(path, clock)
    _cancel_all(path)
    assert core_reminders.pending_for(path.parent, ALICE) == []
    _hand_over(path, clock)  # the same text and time
    assert len(core_reminders.pending_for(path.parent, ALICE)) == 1
    store = _store(path, clock)
    store.take_inbox(1)
    assert len(store.for_user(ALICE)) == 1 and _inbox(path) == []


def test_a_cancelled_one_does_not_come_back(path: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    _store(path, clock).add(ALICE, CHANNEL_ID, MINUTE, "tea")
    _cancel_all(path)
    store = _store(path, clock)
    with monkeypatch.context() as patch:
        _failing_replace(patch, core_reminders.FILE_ATTEMPTS)
        store.take_inbox(1)
    assert store.for_user(ALICE) == [] and len(_inbox(path)) == 1  # not saved, so the request stays
    again = _store(path, clock)  # after a crash
    again.take_inbox(1)
    assert again.for_user(ALICE) == _store(path, clock).for_user(ALICE) == [] and _inbox(path) == []


# ------------------------------------------------------------------ again and again


def _at(text: str) -> datetime:
    """A time on the wall of whichever PC runs this."""
    return datetime.fromisoformat(text).astimezone(timezone.utc)


def _next(path: Path, clock: Clock) -> list[datetime]:
    return [reminder.due for reminder in _store(path, clock).for_user(ALICE)]


async def test_a_repeating_reminder_goes_on_by_its_rhythm(path: Path, clock: Clock) -> None:
    clock.now = _at("2026-01-02 12:00")  # a Friday
    store, channel = _store(path, clock, cap=1), Channel()
    reminders = _reminders(store, {CHANNEL_ID: channel})
    store.add(ALICE, CHANNEL_ID, "every weekday at 8:30", "pills")
    with pytest.raises(ReminderError, match="already have 1"):  # a series counts once
        store.add(ALICE, CHANNEL_ID, "10m", "tea")
    for came, following in (("2026-01-05", "2026-01-06"), ("2026-01-06", "2026-01-07")):
        assert _next(path, clock) == [_at(f"{came} 08:30")]
        clock.now = _at(f"{came} 08:30") + timedelta(seconds=19)  # the bot looks every 20 seconds
        await reminders.check()
        await reminders.check()
        assert _next(path, clock) == [_at(f"{following} 08:30")]
    assert [text for text, _ in channel.sent] == ["⏰ <@7> reminder: pills"] * 2 and len(set(channel.nonces)) == 2
    assert max(len(nonce) for nonce in channel.nonces) <= 25  # Discord's limit
    assert store.remove(1, ALICE) and _next(path, clock) == []


async def test_what_was_missed_comes_once_and_late(path: Path, clock: Clock) -> None:
    clock.now = _at("2026-01-01 12:00")
    _store(path, clock).add(ALICE, CHANNEL_ID, "every day at 9", "pills")
    clock.now, channel = _at("2026-01-08 12:00"), Channel()
    for _ in range(2):
        await _reminders(_store(path, clock), {CHANNEL_ID: channel}).check()
    (text, _), = channel.sent
    assert text == f"⏰ <@7> reminder: pills\n-# It was due {feature.when(_at('2026-01-08 09:00'))}, but I was offline."
    assert _next(path, clock) == [_at("2026-01-09 09:00")]


async def test_a_crash_around_the_post_neither_loses_one_nor_starts_the_series_again(path: Path, clock: Clock) -> None:
    class Crash(BaseException): ...

    store = _store(path, clock)
    store.add(ALICE, CHANNEL_ID, "every 2 hours", "water")
    first = clock.now + timedelta(hours=2)
    clock.now = first
    with pytest.raises(Crash):
        await _reminders(store, {CHANNEL_ID: Channel(Crash())}).check()
    kept, = _store(path, clock).for_user(ALICE)  # the next one was written before the post, and so was what is owed
    assert (kept.due, kept.owed) == (first + timedelta(hours=2), first)

    class CrashesAfter(Channel):
        async def send(self, text: str, **options: Any) -> None:
            await super().send(text, **options)
            raise Crash

    channel, after = Channel(), CrashesAfter()
    with pytest.raises(Crash):
        await _reminders(_store(path, clock), {CHANNEL_ID: after}).check()
    await _reminders(_store(path, clock), {CHANNEL_ID: channel}).check()
    assert after.nonces == channel.nonces and len(channel.nonces) == 1  # Discord does not show the second one
    kept, = _store(path, clock).for_user(ALICE)
    assert (kept.due, kept.owed) == (first + timedelta(hours=2), None)


async def test_a_long_outage_of_discord_owes_only_the_last_one(path: Path, clock: Clock, caplog: pytest.LogCaptureFixture) -> None:
    store, channel = _store(path, clock), Channel(*[OSError("no network")] * 5)
    reminders = _reminders(store, {CHANNEL_ID: channel})
    store.add(ALICE, CHANNEL_ID, "every 15 minutes", "secret tea")
    for _ in range(5):
        clock.now += 15 * MINUTE
        await reminders.check()
    clock.now += MINUTE
    await reminders.check()
    await reminders.check()
    assert [text for text, _ in channel.sent] == ["⏰ <@7> reminder: secret tea"] and _next(path, clock) == [clock.now + 14 * MINUTE]
    assert "secret" not in caplog.text


@pytest.mark.parametrize(("error", "kept"), [(_http_error(404, discord.NotFound), 0), (_http_error(403, discord.Forbidden), 1)])
async def test_a_series_ends_with_its_channel_but_not_when_that_is_closed(path: Path, clock: Clock, error: Exception, kept: int) -> None:
    store, channel = _store(path, clock), Channel(error)
    store.add(ALICE, CHANNEL_ID, "every 2 hours", "water")
    clock.now += timedelta(hours=2)
    for _ in range(2):
        await _reminders(store, {CHANNEL_ID: channel}).check()
    assert channel.sent == [] and _next(path, clock) == [clock.now + timedelta(hours=2)] * kept


async def test_a_private_series_survives_refused_direct_messages(path: Path, clock: Clock, caplog: pytest.LogCaptureFixture) -> None:
    clock.now = _at("2026-01-01 12:00")
    refused = 9
    user, channel = Channel(*[_http_error(403, discord.Forbidden)] * refused), Channel()
    store = _store(path, clock)
    reminders = _private(store, user, channel)
    store.add(ALICE, CHANNEL_ID, "every 2 days at 9", "secret pills", private=True)
    clock.now = _at("2026-01-03 09:00")
    while user.errors:
        await reminders.check()
        assert store.for_user(ALICE)[0].due > clock.now  # the rhythm does not move with the tries
        clock.now += MINUTE * 10
    assert [text for text, _ in channel.sent] == [f"⏰ <@{ALICE}> {feature.DM_REFUSED}."]
    clock.now += max(feature.DM_RETRY_DELAYS)
    await reminders.check()
    assert [text for text, _ in user.sent] == ["⏰ Reminder: secret pills"]
    kept, = _store(path, clock).for_user(ALICE)
    assert (kept.owed, kept.dm_refusals) == (None, 0) and kept.due.astimezone().hour == 9 and kept.due.astimezone().day % 2 == 1
    listed = feature.list_text(store.for_user(ALICE))
    assert "every 2 days at 09:00: (private)" in listed and "secret" not in listed + caplog.text


async def test_one_cancelled_while_another_is_posted_does_not_come(path: Path, clock: Clock) -> None:
    store = _store(path, clock)

    class Cancels(Channel):
        async def send(self, text: str, **options: Any) -> None:
            await super().send(text, **options)
            store.remove(2, ALICE)

    channel = Cancels()
    for text in ("water", "tea"):
        store.add(ALICE, CHANNEL_ID, "every 2 hours", text)
    clock.now += timedelta(hours=2)
    await _reminders(store, {CHANNEL_ID: channel}).check()
    assert len(channel.sent) == 1 and [r.text for r in store.for_user(ALICE)] == ["water"]


async def test_a_handed_over_series_can_be_cancelled_after_it_came(path: Path, clock: Clock) -> None:
    due, rhythm = core_reminders.schedule("2h", clock.now, "every 2 hours")
    core_reminders.hand_over(path.parent, ALICE, CHANNEL_ID, due, "water", private=False, max_per_user=5, repeat=rhythm)
    seen, = core_reminders.pending_for(path.parent, ALICE)
    assert (seen.due, seen.repeat) == (due, rhythm)
    clock.now, channel = due, Channel()
    reminders = _reminders(_store(path, clock), {CHANNEL_ID: channel})
    await reminders.check()
    core_reminders.cancel(path.parent, seen)  # what the service saw before it came
    assert core_reminders.pending_for(path.parent, ALICE) == []
    clock.now += timedelta(hours=2)
    await reminders.check()
    assert len(channel.sent) == 1 and _next(path, clock) == [] and _inbox(path) == []


def test_files_from_before_repeating_reminders(path: Path, clock: Clock) -> None:
    old = {"id": 3, "user_id": ALICE, "channel_id": CHANNEL_ID, "due": (START + MINUTE).isoformat(), "text": "tea", "private": False, "dm_refusals": 0}
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"next_id": 4, "taken": [], "reminders": [old]}), encoding="utf-8")
    (path.parent / "reminders_inbox").mkdir()
    (path.parent / "reminders_inbox" / "1-a.json").write_text(json.dumps({**old, "id": 0, "text": "bus"}), encoding="utf-8")
    store = _store(path, clock)
    store.take_inbox(CHANNEL_ID)
    assert [(r.id, r.text, r.repeat, r.owed) for r in store.for_user(ALICE)] == [(3, "tea", None, None), (4, "bus", None, None)]


async def test_the_command_takes_a_rhythm(path: Path, clock: Clock) -> None:
    reminders, answers = _reminders(_store(path, clock), {}), []

    async def respond(text: str) -> None:
        answers.append(text)

    for when in ("every monday and thursday 18:00", "every 5 minutes", "every full moon"):
        await reminders.add(ALICE, CHANNEL_ID, when, "gym", respond)
    assert "It comes every monday and thursday at 18:00, until you cancel it with `/unremind 1`." in answers[0]
    assert "every 15 minutes is the most" in answers[1] and "again and again: every day at 9:00" in answers[2]
    await reminders.show(ALICE, respond)
    assert answers[3].endswith(", every monday and thursday at 18:00: gym")
    assert len(feature.WHEN) <= 100  # Discord's limit for the description of an option
    for when in feature.WHEN.split(", "):
        core_reminders.schedule(when, clock.now)


async def test_a_reminder_that_discord_refuses_is_not_tried_for_ever(path: Path, clock: Clock, caplog: pytest.LogCaptureFixture) -> None:
    store = _store(path, clock)
    reminders = _reminders(store, {CHANNEL_ID: Channel(_http_error(400, discord.HTTPException))})
    store.add(ALICE, CHANNEL_ID, MINUTE, "secret tea")
    clock.now += MINUTE
    await reminders.check()
    assert store.for_user(ALICE) == [] and "refuses it (HTTP 400)" in caplog.text and "secret" not in caplog.text
