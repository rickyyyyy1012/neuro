"""Neuro's diary: the service's entries and the bot's ``/diary``. Offline, with a scripted model."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
import types
from typing import Any

import aiohttp
import pytest
from yarl import URL

from core.companion_service import CompanionService
from core.config import AppConfig, DiarySection
from core.fakes import FakeBrain, FakeTTS
from core.features._registry import FeatureContext
from core.features.diary import ENTRY_MAX_CHARS, TRANSCRIPT_MAX_CHARS, Diary, fit, setup, valid_day
from core.history import ChatHistory
from providers.gemini import GeminiRateLimitError, TextAnswer

ZONE = timezone(timedelta(hours=2))
NOW = datetime(2026, 12, 22, 21, 0, tzinfo=ZONE)
DAY = "2026-12-22"
OWNER_ID = 7


class FakeModel:
    def __init__(self, text: str = "Dear diary, he fixed the bug he made.", error: Exception | None = None) -> None:
        self.text, self.error = text, error
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.started = asyncio.Event()
        self.go_on = asyncio.Event()
        self.go_on.set()

    async def generate_text(self, system: str, contents: list[dict[str, Any]], **kw: Any) -> TextAnswer:
        self.calls.append((system, contents[0]["parts"][0]["text"], kw))
        self.started.set()
        await self.go_on.wait()
        if self.error is not None:
            raise self.error
        return TextAnswer(self.text)


class World:
    """A diary in a temporary folder, with a clock that the test sets."""

    def __init__(self, tmp_path: Path, model: FakeModel | None = None, *, enabled: bool = True) -> None:
        self.now = NOW
        self.model = model or FakeModel()
        self.history = ChatHistory(tmp_path / "history", clock=lambda: self.now)
        self.dir = tmp_path / "memory" / "diary"
        self.diary: Diary = setup(FeatureContext(
            AppConfig(diary=DiarySection(enabled=enabled)), self.model, self.history,
            memory_dir=tmp_path / "memory", clock=lambda: self.now,
        ))

    def say(self, chat_id: str, role: str, text: str, at: datetime = NOW) -> None:
        self.now = at
        self.history.append(chat_id, role, text)
        self.now = NOW

    def chat(self, title: str = "Companion", text: str = "hello") -> str:
        chat_id = self.history.create_chat(title)
        self.say(chat_id, "user", text)
        return chat_id

    @asynccontextmanager
    async def client(self) -> AsyncIterator[Callable[..., Any]]:
        """``await call(method, path)`` -> the JSON of a 200, through a real service."""
        server = CompanionService(AppConfig(), FakeBrain(), FakeTTS(), features=[self.diary])
        base = f"http://127.0.0.1:{await server.start(port=0)}"
        try:
            async with aiohttp.ClientSession() as session:
                async def call(method: str, path: str) -> Any:
                    async with session.request(method, base + path, params={"token": server.token}) as r:
                        assert r.status == 200
                        return await r.json()

                call.session, call.base, call.token = session, base, server.token  # type: ignore[attr-defined]
                yield call
        finally:
            await server.stop()


async def test_writes_the_entry_with_front_matter_and_only_once(tmp_path: Path) -> None:
    world = World(tmp_path)
    first = world.chat("Companion", "I broke it")
    world.say(first, "assistant", "[laugh] Of course you did.")
    second = world.chat("Friends", "hi")
    async with world.client() as call:
        entry = await call("POST", "/diary/today")
        assert entry == {"day": DAY, "text": world.model.text}
        assert await call("POST", "/diary/today") == entry
        assert await call("GET", f"/diary/{DAY}") == entry
        assert await call("GET", "/diary/list") == {"days": [DAY]}
    assert [p.name for p in world.dir.iterdir()] == [f"{DAY}.md"]  # no temp file left
    assert (world.dir / f"{DAY}.md").read_text(encoding="utf-8") == (
        f"---\ndate: {DAY}\nchats: [{first}, {second}]\n---\n\n{world.model.text}\n")
    [(system, prompt, kw)] = world.model.calls
    assert "first person" in system.lower() and kw["source"] == "diary" and kw["max_output_tokens"] > 0
    assert "21:00 [Companion] User: I broke it\n21:00 [Companion] Neuro: Of course you did." in prompt


async def test_two_requests_at_once_make_one_call(tmp_path: Path) -> None:
    world = World(tmp_path)
    world.chat()
    world.model.go_on.clear()
    async with world.client() as call:
        both = [asyncio.create_task(call("POST", "/diary/today")) for _ in range(2)]
        await asyncio.wait_for(world.model.started.wait(), 5)
        world.model.go_on.set()
        one, two = await asyncio.wait_for(asyncio.gather(*both), 5)
    assert one == two == {"day": DAY, "text": world.model.text}
    assert len(world.model.calls) == 1


async def test_leaves_out_roleplays_and_other_days(tmp_path: Path) -> None:
    world = World(tmp_path)
    chat = world.history.create_chat("Companion")
    # A day begins at 4:00, which is 2:00 UTC: both of these are 22 December here, but the first belongs to the night before.
    world.say(chat, "user", "too early", datetime(2026, 12, 22, 1, 59, tzinfo=timezone.utc))
    world.say(chat, "user", "just in", datetime(2026, 12, 22, 2, 1, tzinfo=timezone.utc))
    play = world.history.create_roleplay_chat("Pirates", "a ship")
    world.say(play, "user", "arr")
    old = world.history.create_chat("Old")
    world.say(old, "user", "ancient", NOW - timedelta(days=3))
    await world.diary._write_today()  # noqa: SLF001
    [(_system, prompt, _kw)] = world.model.calls
    assert "04:01 [Companion] User: just in" in prompt
    assert not any(word in prompt for word in ("too early", "arr", "Pirates", "ancient"))
    assert f"chats: [{chat}]\n" in (world.dir / f"{DAY}.md").read_text(encoding="utf-8")


async def test_after_midnight_it_is_still_the_same_evening(tmp_path: Path) -> None:
    world = World(tmp_path)
    world.say(world.history.create_chat("Companion"), "user", "good film", NOW)
    world.now = NOW + timedelta(hours=3, minutes=30)
    assert (await world.diary._write_today())["day"] == DAY  # noqa: SLF001
    [(_system, prompt, _kw)] = world.model.calls
    assert f"Today is Tuesday, {DAY}." in prompt and "good film" in prompt


async def test_nothing_today(tmp_path: Path) -> None:
    world = World(tmp_path)
    async with world.client() as call:
        assert await call("GET", "/diary/list") == {"days": []}
        assert await call("POST", "/diary/today") == {"error": "nothing_today"}
        chat = world.history.create_chat("Companion")
        world.say(chat, "user", "hi", NOW - timedelta(days=1))
        world.say(chat, "assistant", "[sigh]")  # nothing is left of it
        assert await call("POST", "/diary/today") == {"error": "nothing_today"}
    assert not world.model.calls and not world.dir.exists()


async def test_a_failed_call_leaves_no_file_and_can_be_repeated(tmp_path: Path) -> None:
    world = World(tmp_path, FakeModel(error=GeminiRateLimitError("429")))
    world.chat()
    async with world.client() as call:
        assert await call("POST", "/diary/today") == {"error": "GeminiRateLimitError"}
        assert not world.dir.exists()
        world.model.error = None
        assert (await call("POST", "/diary/today"))["day"] == DAY


@pytest.mark.parametrize("day", [
    "", "today", "2026-02-30", "2026-1-05", "20261222", "2026-12-22\n", "../2026-12-22", "2026-W01-1",
    "٢٠٢٦-12-22"])
def test_invalid_days(day: str) -> None:
    assert not valid_day(day)


async def test_invalid_and_missing_days_through_the_route(tmp_path: Path) -> None:
    world = World(tmp_path)
    world.dir.mkdir(parents=True)
    (world.dir.parent / "summary.md").write_text("secret", encoding="utf-8")
    (world.dir / "notes.md").write_text("not an entry", encoding="utf-8")
    (world.dir / "2026-12-01.md").write_text("no front matter", encoding="utf-8")
    async with world.client() as call:
        for path in ("..%2Fsummary", "..%5Csummary", "notes", "2026-02-30"):
            # encoded: aiohttp would otherwise tidy the path up before it is sent
            url = URL(f"{call.base}/diary/{path}?token={call.token}", encoded=True)  # type: ignore[attr-defined]
            async with call.session.get(url) as r:  # type: ignore[attr-defined]
                assert (r.status, await r.json()) == (200, {"error": "invalid_day"})
        assert await call("GET", "/diary/2026-12-02") == {"error": "not_found"}
        assert await call("GET", "/diary/2026-12-01") == {"day": "2026-12-01", "text": "no front matter"}
        assert await call("GET", "/diary/list") == {"days": ["2026-12-01"]}


async def test_disabled_writes_nothing_but_still_reads(tmp_path: Path) -> None:
    world = World(tmp_path, enabled=False)
    world.chat()
    world.dir.mkdir(parents=True)
    (world.dir / "2026-12-01.md").write_text("---\ndate: 2026-12-01\nchats: []\n---\n\nold\n", encoding="utf-8")
    async with world.client() as call:
        assert await call("POST", "/diary/today") == {"error": "disabled"}
        assert await call("GET", "/diary/2026-12-01") == {"day": "2026-12-01", "text": "old"}
    assert not world.model.calls


async def test_routes_need_the_token(tmp_path: Path) -> None:
    world = World(tmp_path)
    world.chat()
    async with world.client() as call:
        for method, path in (("POST", "/diary/today"), ("GET", "/diary/list"), ("GET", f"/diary/{DAY}")):
            async with call.session.request(method, call.base + path) as r:  # type: ignore[attr-defined]
                assert r.status == 401
    assert not world.model.calls


async def test_the_prompt_is_capped_and_keeps_the_newest(tmp_path: Path) -> None:
    world = World(tmp_path)
    chat = world.history.create_chat("Companion")
    for i in range(50):
        world.say(chat, "user", f"message-{i} " + "x" * 1000, NOW - timedelta(minutes=50 - i))
    await world.diary._write_today()  # noqa: SLF001
    prompt = world.model.calls[0][1]
    assert len(prompt) < TRANSCRIPT_MAX_CHARS + 200
    assert "message-49 " in prompt and "message-0 " not in prompt


async def test_one_enormous_message_is_cut(tmp_path: Path) -> None:
    world = World(tmp_path)
    world.chat(text="start " + "x" * 50_000)
    await world.diary._write_today()  # noqa: SLF001
    prompt = world.model.calls[0][1]
    assert "User: start" in prompt and len(prompt) < TRANSCRIPT_MAX_CHARS + 200


async def test_a_long_entry_is_cut_to_one_message(tmp_path: Path) -> None:
    world = World(tmp_path, FakeModel("[sigh] " + "word " * 1000))
    world.chat()
    text = (await world.diary._write_today())["text"]  # noqa: SLF001
    assert len(text) <= ENTRY_MAX_CHARS and text.startswith("word") and text.endswith("word…")
    assert fit("x" * 5000) == "x" * (ENTRY_MAX_CHARS - 1) + "…"


# ------------------------------------------------------------------- the bot


class FakeService:
    def __init__(self, answers: dict[str, Any]) -> None:
        self.answers = answers
        self.asked: list[tuple[str, str, float | None]] = []

    async def get_json(self, path: str) -> Any:
        self.asked.append(("GET", path, None))
        return self.answers.get(path)

    async def post_json(self, path: str, body: dict[str, Any], timeout_s: float | None = None) -> Any:
        self.asked.append(("POST", path, timeout_s))
        return self.answers.get(path)


class FakeInteraction:
    def __init__(self, user_id: int) -> None:
        self.channel_id = 42
        self.user = types.SimpleNamespace(id=user_id, display_name="Ric")
        self.sent: list[str] = []
        self.response = types.SimpleNamespace(defer=self._defer)
        self.followup = types.SimpleNamespace(send=self._send)
        self.extras: dict[str, Any] = {}

    async def _defer(self, *, thinking: bool = False) -> None:
        pass

    async def _send(self, text: str, *, suppress_embeds: bool = False) -> None:
        self.sent.append(text)


def _bot(answers: dict[str, Any], owner_id: int = OWNER_ID) -> tuple[Callable[..., Any], FakeService]:
    """``await say(command, *args, user=...)`` -> what the bot answers."""
    pytest.importorskip("discord")
    from discord_bot.client import NeuroBot
    from discord_bot.config import DiscordConfig
    from discord_bot.features.diary import setup as setup_bot

    service = FakeService(answers)
    config = DiscordConfig(guild_id=1, chat_channel_id=42, owner_user_id=owner_id)
    bot = NeuroBot(config, service)  # type: ignore[arg-type]
    setup_bot(bot, AppConfig)
    commands = {c.name: c for c in bot.tree.get_command("diary").commands}  # type: ignore[union-attr]
    assert set(commands) == {"today", "list", "show"}

    async def say(name: str, *args: str, user: int = OWNER_ID) -> str:
        interaction = FakeInteraction(user)
        await commands[name].callback(interaction, *args)
        [text] = interaction.sent
        return text

    return say, service


async def test_bot_shows_entries_and_the_list() -> None:
    entry = {"day": DAY, "text": "x" * ENTRY_MAX_CHARS}
    say, service = _bot({"/diary/today": entry, f"/diary/{DAY}": entry, "/diary/list": {"days": [DAY, "2026-12-01"]}})
    text = await say("today")
    assert DAY in text and text.endswith(entry["text"]) and len(text) <= 2000
    assert await say("show", f" {DAY} ") == text
    assert (await say("list")).splitlines()[1:] == [f"- {DAY}", "- 2026-12-01"]
    assert service.asked == [
        ("POST", "/diary/today", 90.0), ("GET", f"/diary/{DAY}", None), ("GET", "/diary/list", None)]


async def test_bot_is_owner_only() -> None:
    for owner_id, user in ((OWNER_ID, 8), (0, OWNER_ID), (0, 0)):
        say, service = _bot({"/diary/list": {"days": [DAY]}}, owner_id)
        for command in (("today",), ("list",), ("show", DAY)):
            assert DAY not in await say(*command, user=user)
        assert service.asked == []


async def test_bot_explains_errors() -> None:
    codes = ("disabled", "nothing_today", "not_found", "GeminiRateLimitError", "MissingAPIKeyError", "SomethingElse")
    texts = set()
    for code in codes:
        say, _service = _bot({"/diary/today": {"error": code}})
        texts.add(await say("today"))
    assert len(texts) == len(codes) and any("Rate limited" in text for text in texts)

    say, service = _bot({})
    assert "Restart" in await say("today") and "Restart" in await say("list")
    service.asked.clear()
    assert "not a date" in await say("show", "../status") and service.asked == []
    say, _service = _bot({"/diary/list": {"days": []}})
    assert "empty" in await say("list")


async def test_bot_shortens_a_long_list_to_the_newest() -> None:
    days = [(NOW.date() - timedelta(days=i)).isoformat() for i in range(400)]
    say, _service = _bot({"/diary/list": {"days": days}})
    text = await say("list")
    lines = text.splitlines()
    assert len(text) <= 2000 and lines[1] == f"- {DAY}"
    assert lines[-1] == f"…and {400 - (len(lines) - 2)} older."
