"""The daily brief: when it is due, what is in it, and how it gets to Discord. Offline, with a scripted model."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import random
from types import SimpleNamespace
from typing import Any

import aiohttp
import pytest

from core.companion_service import CompanionService
from core.config import AppConfig, BriefSection, DiscordSection
from core.fakes import FakeBrain, FakeTTS
from core.features._registry import FeatureContext
from core.features.daily_brief import (
    BRIEF_MAX_CHARS, MAX_TRIES, MODEL_TRIES, PAUSE, TITLE, YESTERDAY_MAX_WORDS, DailyBrief, parse_time, without_mentions,
)
from core.features.reminders import ReminderStore
from core.history import ChatHistory
from core.memory import MemoryStore
from providers.gemini import GeminiRateLimitError, TextAnswer

ZONE = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 12, 22, 9, 0, tzinfo=ZONE)
YESTERDAY = NOW - timedelta(days=1)
OWNER_ID, GUEST_ID = 7, 8
SUMMARY = "You fought a bug and the bug won."


class World:
    """A brief in a temporary folder. ``sent`` is what was announced."""

    def __init__(self, tmp_path: Path, *, owner_id: int = OWNER_ID, **brief: Any) -> None:
        self.dir = tmp_path / "memory"
        self.config = AppConfig(
            brief=BriefSection(**{"enabled": True, **brief}),
            discord=DiscordSection(active_chat_id="Companion", owner_user_id=owner_id),
        )
        self.at = NOW
        self.history = ChatHistory(tmp_path / "history", clock=lambda: self.at)
        self.prompts: list[str] = []
        self.kw: dict[str, Any] = {}
        self.answer = SUMMARY
        self.model_error: Exception | None = None
        self.connected = self.delivered = self.quota_ok = True
        self.sent: list[tuple[str, str, str]] = []
        self.memory: Any = None
        self.log = tmp_path / "logs" / "brief.log"
        self.ctx = FeatureContext(
            self.config, self, self.history, memory_dir=self.dir, logs_dir=tmp_path / "logs",
            quota=SimpleNamespace(can_proactive=lambda _now=None: self.quota_ok),
        )
        self.brief = self.new()
        self.ctx.listening, self.ctx.announce = lambda: self.connected, self.announce  # after setup, as in the service

    def new(self) -> DailyBrief:
        """As after a restart."""
        self.brief = DailyBrief(self.ctx, random.Random(1))
        return self.brief

    async def generate_text(self, _system: str, contents: list[dict[str, Any]], **kw: Any) -> TextAnswer:
        self.prompts.append(contents[0]["parts"][0]["text"])
        self.kw = kw
        if self.model_error is not None:
            raise self.model_error
        return TextAnswer(self.answer)

    async def announce(self, text: str, source: str, chat_id: str) -> bool:
        if self.delivered:
            self.sent.append((text, source, chat_id))
        return self.delivered

    def say(self, text: str, at: datetime = YESTERDAY, role: str = "user", chat: str | None = None) -> str:
        chat = chat or self.history.find_titled("Companion") or self.history.create_chat("Companion")
        self.at = at
        self.history.append(chat, role, text)
        self.at = NOW
        return chat

    def remind(self, text: str, due: datetime, user_id: int = OWNER_ID) -> None:
        store = ReminderStore(self.dir / "reminders.json", 50, clock=lambda: due - timedelta(hours=1))
        store.add(user_id, 1, timedelta(hours=1), text)

    def remember(self, **options: Any) -> MemoryStore:
        self.memory = self.ctx.memory = MemoryStore(
            self.config, embedder=lambda _text: [1.0] + [0.0] * 383, base_dir=self.dir.parent, **options)
        self.memory._now = lambda: NOW.astimezone(timezone.utc) - timedelta(days=2)  # noqa: SLF001
        return self.memory

    def entries(self) -> list[dict[str, Any]]:
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]


@pytest.fixture
def world(tmp_path: Path) -> Any:
    world = World(tmp_path)
    yield world
    if world.memory is not None:
        world.memory.close()


# --------------------------------------------------------------------- when


@pytest.mark.parametrize(("raw", "expected"), [
    ("09:00", "09:00"), ("9:05", "09:05"), (" 23:59 ", "23:59"), ("00:00", "00:00"),
    ("24:00", None), ("9", None), ("", None), ("09:60", None), ("09:00:00", None), ("٠٩:٠٠", None)])
def test_parse_time(raw: str, expected: str | None) -> None:
    parsed = parse_time(raw)
    assert (parsed and f"{parsed:%H:%M}") == expected


async def test_once_a_day_at_the_local_time(world: World) -> None:
    world.say("hello")
    await world.brief.tick(NOW - timedelta(seconds=1))  # 03:29 UTC
    assert world.sent == []
    await world.brief.tick(NOW)
    await world.brief.tick(NOW + timedelta(minutes=1))
    await world.new().tick(NOW + timedelta(hours=14, minutes=59))
    assert len(world.sent) == 1 and world.sent[0][1:] == ("brief", "Companion")
    world.say("more", NOW + timedelta(hours=1))
    tomorrow = NOW + timedelta(days=1)
    await world.brief.tick(tomorrow.replace(hour=0))  # another day, but too early
    assert len(world.sent) == 1
    await world.brief.tick(tomorrow)
    assert len(world.sent) == 2 and "more" in world.prompts[1] and "hello" not in world.prompts[1]
    assert not list(world.dir.glob("*.tmp"))


async def test_a_late_start_still_sends(world: World) -> None:
    world.say("hello")
    await world.brief.tick(NOW.replace(hour=23, minute=59))
    assert len(world.sent) == 1


async def test_disabled_and_invalid_time(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    for options, complaints in (({"enabled": False, "time_local": "nine"}, 0), ({"time_local": "nine"}, 1)):
        world = World(tmp_path, **options)
        world.say("hello")
        for minute in range(3):
            await world.brief.tick(NOW + timedelta(minutes=minute))
        assert world.sent == world.prompts == [] and not world.log.exists()
        assert capsys.readouterr().err.count("time_local") == complaints


async def test_waits_for_the_bot_without_a_model_call(world: World) -> None:
    world.say("hello")
    world.connected = False
    await world.brief.tick(NOW)
    assert world.prompts == [] and not world.log.exists()
    world.connected = True
    await world.brief.tick(NOW + timedelta(minutes=1))
    assert len(world.sent) == 1


async def test_a_brief_that_nobody_got_is_kept(world: World) -> None:
    world.say("hello")
    world.delivered = False
    await world.brief.tick(NOW)
    world.delivered = True
    await world.new().tick(NOW + PAUSE - timedelta(seconds=1))
    assert world.sent == []
    await world.brief.tick(NOW + PAUSE)
    assert len(world.sent) == 1 and SUMMARY in world.sent[0][0] and len(world.prompts) == 1
    assert [entry["result"] for entry in world.entries()] == ["failed", "sent"]
    state = (world.dir / "brief_state.json").read_text(encoding="utf-8")
    assert SUMMARY not in state and json.loads(state)["done"]


async def test_an_old_unsent_brief_is_not_sent_the_next_day(world: World) -> None:
    world.say("hello")
    world.delivered = False
    await world.brief.tick(NOW)
    world.delivered = True
    await world.brief.tick(NOW + timedelta(days=1))
    assert world.sent == [] and world.entries()[-1]["result"] == "skipped"


async def test_a_failing_model_is_tried_a_few_times_and_then_left_out(world: World) -> None:
    world.say("hello")
    world.remind("dentist", NOW + timedelta(hours=1))
    world.model_error = GeminiRateLimitError("secret details")
    for minute in range(0, 120):
        await world.brief.tick(NOW + timedelta(minutes=minute))
    assert len(world.prompts) == MODEL_TRIES and len(world.sent) == 1
    assert "dentist" in world.sent[0][0] and "**Yesterday**" not in world.sent[0][0]
    assert [(e["result"], e["error"]) for e in world.entries()] == [
        ("failed", "GeminiRateLimitError"), ("failed", "GeminiRateLimitError"), ("sent", "GeminiRateLimitError")]


async def test_gives_up_for_the_day(world: World) -> None:
    world.say("hello")

    async def broken(*_args: str) -> bool:
        raise OSError("disk")

    world.ctx.announce = broken
    for minute in range(0, 600, 5):
        await world.brief.tick(NOW + timedelta(minutes=minute))
    assert len(world.entries()) == MAX_TRIES and len(world.prompts) == 1


@pytest.mark.parametrize("damage", ["{broken", "[]", '{"day": "2026-12-22", "done": true}', "null"])
async def test_a_damaged_state_means_nothing_sent(world: World, damage: str) -> None:
    world.say("hello")
    world.dir.mkdir(parents=True)
    (world.dir / "brief_state.json").write_text(damage, encoding="utf-8")
    await world.new().tick(NOW)
    assert len(world.sent) == 1


async def test_a_state_that_cannot_be_saved_does_not_send_twice(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world.say("hello")

    def locked(*_args: Any) -> None:
        raise PermissionError

    with monkeypatch.context() as patch:
        patch.setattr("core.features.daily_brief.os.replace", locked)
        for minute in range(3):
            await world.brief.tick(NOW + timedelta(minutes=minute))
    assert len(world.sent) == 1 and capsys.readouterr().err.count("not saved") == 1
    await world.brief.tick(NOW + timedelta(minutes=4))
    await world.new().tick(NOW + timedelta(minutes=5))
    assert len(world.sent) == 1


# --------------------------------------------------------------------- what


async def test_all_sections_in_order(world: World) -> None:
    chat = world.say("I broke it")
    world.say("Of course you did.", role="assistant", chat=chat)
    world.remind("dentist", NOW + timedelta(hours=5, minutes=30))
    world.remember().add_fact("Likes green tea.")
    (world.dir / "diary").mkdir()
    (world.dir / "diary" / "2026-12-21.md").write_text(
        "---\ndate: 2026-12-21\nchats: []\n---\n\nDear diary,\nwhat a day.\n", encoding="utf-8")
    await world.brief.tick(NOW)
    [(text, _source, _chat)] = world.sent
    assert text.split("\n\n") == [
        f"{TITLE} · Tuesday, 2026-12-22", f"**Yesterday**\n{SUMMARY}", "**Reminders today**\n- 14:30 dentist",
        "**Something I remembered**\nLikes green tea.", "**From my diary**\nDear diary, what a day."]
    assert world.kw["source"] == "brief" and "09:00 [Companion] Neuro: Of course you did." in world.prompts[0]
    [entry] = world.entries()
    assert entry == {"ts": NOW.isoformat(), "result": "sent", "chars": len(text),
                     "sections": ["yesterday", "reminders", "remembered", "diary"]}


async def test_nothing_to_say(world: World) -> None:
    await world.brief.tick(NOW)
    world.say("too late for today's")
    await world.brief.tick(NOW + timedelta(hours=1))
    assert world.sent == world.prompts == [] and [e["result"] for e in world.entries()] == ["skipped"]


async def test_yesterday_is_the_local_day_without_roleplays_and_briefs(world: World) -> None:
    midnight = NOW.replace(hour=4)  # when the diary's day ends
    chat = world.say("two days ago", midnight - timedelta(days=1, seconds=1))
    world.say("first", midnight - timedelta(days=1), chat=chat)
    world.say(f"{TITLE} · Monday, 2026-12-21\n\nold news", role="assistant", chat=chat)
    world.say("last", midnight - timedelta(seconds=1), chat=chat)
    world.say("today", midnight, chat=chat)
    world.say("arr", chat=world.history.create_roleplay_chat("Pirates", "a ship"))
    await world.brief.tick(NOW)
    [prompt] = world.prompts
    assert "User: first" in prompt and "User: last" in prompt and "Monday, 2026-12-21. Transcript" in prompt
    assert not any(word in prompt for word in ("two days ago", "today", "arr", "old news"))


async def test_only_a_brief_yesterday_needs_no_model_call(world: World) -> None:
    world.say(f"{TITLE} · Monday", role="assistant")
    await world.brief.tick(NOW)
    assert world.prompts == world.sent == []


async def test_without_quota_the_rest_is_sent(world: World) -> None:
    world.say("hello")
    world.remind("dentist", NOW + timedelta(hours=1))
    world.quota_ok = False
    await world.brief.tick(NOW)
    assert world.prompts == [] and "dentist" in world.sent[0][0] and "**Yesterday**" not in world.sent[0][0]


async def test_only_the_owners_public_reminders_of_today(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    midnight = NOW.replace(hour=0) + timedelta(days=1)
    world.remind("tonight", midnight - timedelta(minutes=1))
    world.remind("tomorrow", midnight)
    world.remind("a guest's", NOW + timedelta(hours=1), GUEST_ID)
    assert world.brief._reminders(NOW) == "**Reminders today**\n- 23:59 tonight"  # noqa: SLF001
    secret = SimpleNamespace(id=9, user_id=OWNER_ID, due=NOW, text="a present", private=True)
    monkeypatch.setattr("core.features.daily_brief.pending_for", lambda _dir, _user: [secret])
    assert world.brief._reminders(NOW) == ""  # noqa: SLF001


async def test_no_reminders_without_an_owner(tmp_path: Path) -> None:
    world = World(tmp_path, owner_id=0)
    world.remind("whose?", NOW + timedelta(hours=1), 0)
    assert world.brief._reminders(NOW) == ""  # noqa: SLF001


async def test_only_recent_important_facts_of_the_owner(world: World) -> None:
    memory = world.remember()
    memory.add_fact("good")
    memory.add_fact("a guest's", speaker_id=str(GUEST_ID))
    for text in ("old", "trivial", "replaced"):
        memory.add_fact(text)
    conn = memory.connection
    conn.execute("UPDATE memory_entries SET ts = '2026-10-01T00:00:00+00:00' WHERE content = 'old'")
    conn.execute("UPDATE memory_entries SET importance = 1 WHERE content = 'trivial'")
    conn.execute("UPDATE memory_entries SET superseded_by = '1' WHERE content = 'replaced'")
    conn.execute("INSERT INTO memory_entries (ts, role, kind, content) SELECT ts, 'user', 'turn', 'said' "
                 "FROM memory_entries WHERE content = 'good'")
    conn.commit()
    for _ in range(20):
        world.brief._state.fact_id = 0  # noqa: SLF001
        assert world.brief._remembered(NOW).endswith("\ngood")  # noqa: SLF001
    assert world.brief._remembered(NOW) == ""  # noqa: SLF001 - not the same one twice in a row


async def test_important_facts_come_more_often(world: World) -> None:
    memory = world.remember()
    memory.add_fact("minor")
    memory.add_fact("major")
    memory.connection.execute("UPDATE memory_entries SET importance = 5 WHERE content = 'major'")
    seen = []
    for _ in range(100):
        world.brief._state.fact_id = 0  # noqa: SLF001
        seen.append(world.brief._remembered(NOW).splitlines()[-1])  # noqa: SLF001
    assert 0 < seen.count("minor") < 30


async def test_the_fact_differs_from_yesterdays_after_a_restart(world: World) -> None:
    memory = world.remember()
    memory.add_fact("one")
    memory.add_fact("two")
    for day in range(6):
        await world.new().tick(NOW + timedelta(days=day))
    facts = [text.splitlines()[-1] for text, _source, _chat in world.sent]
    assert len(facts) == 6 and all(a != b for a, b in zip(facts, facts[1:], strict=False))


async def test_a_broken_section_does_not_cost_the_others(world: World) -> None:
    world.say("hello")
    world.memory = world.ctx.memory = SimpleNamespace(connection="not a database", close=lambda: None)
    await world.brief.tick(NOW)
    assert SUMMARY in world.sent[0][0] and world.entries()[0]["error"] == "AttributeError"


async def test_everything_at_its_longest_fits(world: World) -> None:
    world.say("hello")
    world.answer = "[laugh] " + "extraordinarily " * 500
    for i in range(20):
        world.remind(f"{i} " + "r" * 500, NOW + timedelta(minutes=i + 1))
    world.remember().add_fact("f" * 900)
    (world.dir / "diary").mkdir()
    (world.dir / "diary" / "2026-12-21.md").write_text("d" * 1800, encoding="utf-8")
    await world.brief.tick(NOW)
    text = world.sent[0][0]
    assert len(text) <= BRIEF_MAX_CHARS and "[laugh]" not in text and "- …and 14 more" in text
    assert "**From my diary**" in text
    world.answer = "a " * 500
    summary = await world.brief._yesterday(NOW)  # noqa: SLF001
    assert summary.count("a ") + 1 == YESTERDAY_MAX_WORDS and summary.endswith("a…")


def test_without_mentions() -> None:
    assert without_mentions("<@12> <@!12> <@&3> <#4> @everyone @Here a@b.c") == (
        "someone someone someone someone everyone Here a@b.c")


# -------------------------------------------------------------- to Discord


async def test_through_the_real_service_into_the_right_channel(world: World) -> None:
    pytest.importorskip("discord")
    from tests.test_discord_bot import FRIENDS_ID, _two_channels

    world.say("hello")
    service = CompanionService(world.config, FakeBrain(), FakeTTS(), history=world.history, features=[world.brief])
    world.ctx.listening, world.ctx.announce = service.discord_connected, service.announce
    port = await service.start(0, background=False)
    try:
        await world.brief.tick(NOW)  # no bot
        assert world.prompts == []
        async with aiohttp.ClientSession() as http:
            url = f"http://127.0.0.1:{port}/ws"
            async with http.ws_connect(url, params={"token": service.token, "client": "discord"}) as ws:
                service._set_voice_state(None, {"in_voice": True})  # noqa: SLF001
                await world.brief.tick(NOW)
                event = await ws.receive_json(timeout=5)
    finally:
        await service.stop()
    assert (event["type"], event["input_source"], event["display"], event["speak"]) == ("reply", "brief", "all", False)
    assert event["chat_id"] == "Companion" and SUMMARY in event["reply"]
    chat = world.history.find_titled("Companion")
    assert world.history.load_messages(chat)[-1] == {"role": "assistant", "content": event["reply"]}

    bridge, main, friends, _service = _two_channels()
    spoken: list[Any] = []

    async def play(audio: bytes) -> None:
        spoken.append(audio)

    async def report(**_kw: Any) -> None:
        pass

    bridge.report_voice = report
    bridge.voice = SimpleNamespace(is_connected=lambda: True, muted=False, play_stream=play)
    await bridge.on_event({**event, "chat_id": "Friends"})
    assert friends.id == FRIENDS_ID and friends.sent == [event["reply"]] and main.sent == []
    await bridge.on_event({**event, "chat_id": "Not mapped"})
    assert main.sent == [event["reply"]] and len(friends.sent) == 1
    assert spoken == [] and not bridge._speech_tasks  # noqa: SLF001


async def test_the_configured_chat_wins(tmp_path: Path) -> None:
    world = World(tmp_path, chat_id="Friends")
    world.say("hello")
    await world.brief.tick(NOW)
    assert world.sent[0][2] == "Friends"
