"""Defects that a read through the whole project found on 2026-12-25, one test each."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.config import load_config
from core.features.guest_summary import build_input
from core.learned import Learned
from core.text_search import _part, stem
from core.when import parse_due, parse_period, parse_repeat
from discord_bot.bridge import Bridge
from discord_bot.config import DiscordConfig

NOW = datetime(2026, 12, 23, 10, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize(("text", "due"), [
    ("4 in the afternoon", "23 16:00"), ("this afternoon at 4", "23 16:00"), ("today at 5", "23 17:00"), ("at 6", "23 18:00"),
    ("at 11", "23 11:00"), ("9:30", "24 09:30"), ("18:30", "23 18:30"), ("tomorrow at 9", "24 09:00"), ("tonight at 1", "24 01:00"),
    ("in the morning at 8", "24 08:00"),
])
def test_a_bare_hour_is_the_next_one(text: str, due: str) -> None:
    assert f"{parse_due(text, NOW, tz=timezone.utc):%d %H:%M}" == due


def test_every_day_at_nine_stays_in_the_morning() -> None:
    rhythm, first = parse_repeat("every day at 9", NOW, tz=timezone.utc) or (None, NOW)
    assert str(rhythm) == "every day at 09:00" and first.day == 24


def test_since_goes_on_until_now() -> None:
    assert parse_period("since monday", NOW, tz=timezone.utc) == (datetime(2026, 12, 21, tzinfo=timezone.utc), NOW)


def test_the_part_of_a_long_message_with_a_word_that_has_an_apostrophe() -> None:
    assert "won't go" in _part("x " * 1500 + "I won't go" + " y" * 1000, {stem("wont")}, 200)


def test_a_line_that_was_cut_off_costs_only_itself(tmp_path: Path) -> None:
    learned = Learned(tmp_path)
    learned.log_exchange("c", "one", "1", NOW.isoformat())
    waiting = next(tmp_path.glob("episodes_waiting*"))
    with waiting.open("ab") as f:
        f.write(b'{"ts": "2026-')
    learned.log_exchange("c", "two", "2", NOW.isoformat())
    assert [item["user"] for item in learned.waiting_exchanges() if item] == ["one", "two"]


def test_many_forgotten_facts_leave_room_for_the_conversation() -> None:
    _, used = build_input("", [{"user": "hi", "neuro": "hey"}], ["x" * 280] * 200)
    assert used == 1


def test_a_single_screenshot_phrase_is_not_a_list_of_letters(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('[discord]\nscreen_trigger_phrases = "look at my screen"\n', encoding="utf-8")
    assert load_config(path).discord.screen_trigger_phrases == ["look at my screen"]


async def test_a_second_answer_to_the_same_request_is_not_posted() -> None:
    bridge = Bridge(DiscordConfig(chat_channel_id=1), MagicMock(send_voice_state=AsyncMock(return_value=True)))
    channel: Any = SimpleNamespace(id=1, send=AsyncMock())
    bridge.channel = channel
    event = {"type": "reply", "id": "r", "request_id": "q", "reply": "hello", "display": "all", "input_source": "discord"}
    await bridge.on_event(event)
    await bridge.on_event({**event, "id": "s"})
    assert channel.send.await_count == 1


async def test_an_empty_reply_is_asked_for_once_more(tmp_path: Path) -> None:
    from core.brain import BrainValidationError, CompanionBrain
    from core.config import AppConfig
    from core.history import ChatHistory

    good = {"reply": "two", "mood_delta": {"energy": 0, "mischief": 0}, "new_memory": None, "react": None}
    model = SimpleNamespace(generate_json=AsyncMock(side_effect=[{**good, "reply": ""}, good, {**good, "reply": ""}, {**good, "reply": " "}]))
    history = ChatHistory(tmp_path / "history")
    brain = CompanionBrain(AppConfig(), model, history, None, mood_path=tmp_path / "mood.json", schema=object())  # type: ignore[arg-type]
    chat = history.create_chat("Companion")
    assert (await brain.companion_turn("how many?", chat)).reply == "two"
    assert [m["content"] for m in history.load_messages(chat)] == ["how many?", "two"]
    with pytest.raises(BrainValidationError):
        await brain.companion_turn("and now?", chat)
    assert model.generate_json.await_count == 4
