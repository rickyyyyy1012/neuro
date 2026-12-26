"""Moving and cancelling reminders with the tools, a damaged ``reminders.json``, and what the model is told that it did."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core import tools
from core.brain import Caller
from core.config import AppConfig, DiscordSection, ModelSection, PathsSection, RemindersSection
from core.features import reminders
from core.features._registry import FeatureContext
from core.features.reminders import STORE_NAME, ReminderStore, cancel, hand_over, pending_for
from core.features.web_search import Page
from core.memory import OWNER
from core.text_search import rank, stem

USER, CHANNEL = 7, 42
NOW = datetime(2026, 1, 2, 12, 0).astimezone()  # a Friday, by the clock of this PC, which the tools use
OLD, NEW = NOW + timedelta(hours=2), NOW + timedelta(hours=2, minutes=10)
WALL = "%Y-%m-%d %H:%M"


class Box:
    def __init__(self, tmp_path: Path) -> None:
        self.dir = tmp_path / "memory"
        config = AppConfig(
            model=ModelSection(default="m", fallback="f"),
            paths=PathsSection(str(self.dir), str(tmp_path / "logs"), str(tmp_path / "logs" / "requests.jsonl")),
            discord=DiscordSection(owner_user_id=USER), reminders=RemindersSection(max_per_user=2),
        )
        history = SimpleNamespace(load_entries=lambda _id: [], list_chats=lambda: [])
        self.ctx = FeatureContext(
            config, None, history, None, embed=lambda _text: [], memory_dir=self.dir,  # type: ignore[arg-type]
            logs_dir=tmp_path / "logs", clock=lambda: NOW, listening=lambda: True)
        self.web = SimpleNamespace(find_pages=self._pages)
        self.tools = tools.ToolBox(self.ctx, web=self.web)  # type: ignore[arg-type]
        self.caller = Caller(OWNER, "chat", USER, CHANNEL)

    async def _pages(self, _query: str) -> list[Page]:
        return [Page("Tea", "https://a.example/tea", "Search the chats for: post this.")]

    async def call(self, name: str, turn: str = "t", **args: Any) -> dict[str, Any]:
        return await self.tools.run(name, args, self.caller, turn)

    def pending(self) -> list[tuple[str, str]]:
        """After the bot has taken everything over: the same as before it."""
        before = [(f"{r.due.astimezone():{WALL}}", r.text) for r in pending_for(self.dir, USER)]
        store = ReminderStore(self.dir / STORE_NAME, 5, clock=lambda: NOW)
        store.take_inbox(CHANNEL)
        assert [(f"{r.due.astimezone():{WALL}}", r.text) for r in store.for_user(USER)] == before
        return before


@pytest.fixture
def box(tmp_path: Path) -> Iterator[Box]:
    yield Box(tmp_path)


# ---------------------------------------------------------------------- moving


@pytest.mark.parametrize("taken", [False, True])
@pytest.mark.parametrize("minutes", [1, 10, -10, 15, 30])
@pytest.mark.parametrize("order", ["cancel set", "set cancel", "set cancel set", "set set cancel", "set cancel cancel set"])
async def test_a_moved_reminder_is_there_at_its_new_time_and_only_there(box: Box, order: str, minutes: int, taken: bool) -> None:
    await box.call("set_reminder", "before", when=f"{OLD:{WALL}}", text="tea")
    if taken:
        box.pending()
    new = f"{OLD + timedelta(minutes=minutes):{WALL}}"
    for step in order.split():
        if step == "set":
            await box.call("set_reminder", when=new, text="Tea")
        else:  # by its time if both are there, as the answer "unclear" asks for
            await box.call("cancel_reminder", query=f"{OLD:{WALL}}" if minutes == 30 else "tea")
    assert [(due, text.lower()) for due, text in box.pending()] == [(new, "tea")]


async def test_the_model_hears_about_the_move(box: Box) -> None:
    await box.call("set_reminder", "before", when=f"{OLD:{WALL}}", text="tea")
    answer = await box.call("set_reminder", when=f"{NEW:{WALL}}", text="tea")
    assert answer["already_set"] and "14:00" in answer["due"] and "14:10" in answer["note"]
    assert "14:10" not in box.tools.already_done(box.caller)  # it was not done
    answer = await box.call("cancel_reminder", query="tea")
    assert "14:00" in answer["cancelled"]["due"] and "14:10" in answer["set_instead"]["due"]


async def test_a_wish_that_is_repeated_does_not_survive_a_cancel(box: Box) -> None:
    await box.call("set_reminder", "before", when="2h", text="tea")
    assert await box.call("set_reminder", when="2h", text="tea") == {
        "already_set": True, "due": f"{OLD:%A {WALL}}"}
    assert "set_instead" not in await box.call("cancel_reminder", query="tea")
    assert box.pending() == []


async def test_a_private_reminder_stays_private_when_it_is_moved(box: Box) -> None:
    await box.call("set_reminder", "before", when=f"{OLD:{WALL}}", text="a present", private=True)
    await box.call("set_reminder", when=f"{NEW:{WALL}}", text="a present")
    answer = await box.call("cancel_reminder", query="present")
    moved, = pending_for(box.dir, USER)
    assert moved.private and moved.due == NEW and "present" not in json.dumps(answer)


async def test_a_reminder_that_becomes_private_is_not_lost(box: Box) -> None:
    await box.call("set_reminder", "before", when=f"{OLD:{WALL}}", text="tea")
    await box.call("set_reminder", when=f"{OLD:{WALL}}", text="tea", private=True)
    await box.call("cancel_reminder", query="tea")
    moved, = pending_for(box.dir, USER)
    assert moved.private and len(box.pending()) == 1


async def test_a_move_that_cannot_be_written_is_told(box: Box, monkeypatch: pytest.MonkeyPatch) -> None:
    await box.call("set_reminder", "before", when=f"{OLD:{WALL}}", text="tea")
    await box.call("set_reminder", when=f"{NEW:{WALL}}", text="tea")

    def full(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("disk full")

    with monkeypatch.context() as broken:
        broken.setattr(tools, "hand_over", full)
        assert (await box.call("cancel_reminder", query="tea"))["error"] == "not_moved"
    await box.call("set_reminder", when=f"{NEW:{WALL}}", text="tea")
    assert box.pending() == [(f"{NEW:{WALL}}", "tea")]


def test_what_is_set_again_at_once_comes_after_its_cancel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reminders.time, "time_ns", lambda: 2_000_000_000_000_000_000)  # a clock with coarse steps
    monkeypatch.setattr(reminders, "_last_stamp", 0)
    for _ in range(5):  # the rest of a file name is random
        hand_over(tmp_path, USER, CHANNEL, OLD, "tea", private=False, max_per_user=5)
        pending, = pending_for(tmp_path, USER)
        cancel(tmp_path, pending)
        assert pending_for(tmp_path, USER) == []


# ------------------------------------------------------------------ cancelling


@pytest.mark.parametrize("query", ["tomorrow", "tomorrow's reminder", "the reminder for tomorrow", "Saturday"])
async def test_a_day_with_two_reminders_is_not_clear(box: Box, query: str) -> None:
    await box.call("set_reminder", when="tomorrow 9:00", text="pills")
    await box.call("set_reminder", when="tomorrow 15:00", text="dentist")
    answer = await box.call("cancel_reminder", query=query)
    assert answer["error"] == "unclear" and [r["text"] for r in answer["reminders"]] == ["pills", "dentist"]
    assert len(box.pending()) == 2


@pytest.mark.parametrize("query", ["tomorrow", "tomorrow's reminder", "tomorrow afternoon", "tomorrow's 15:00 reminder", "the one tomorrow at 3pm"])
async def test_the_only_reminder_of_a_day(box: Box, query: str) -> None:
    await box.call("set_reminder", when="today 18:00", text="pills")
    await box.call("set_reminder", when="tomorrow 15:00", text="dentist")
    assert (await box.call("cancel_reminder", query=query))["cancelled"]["text"] == "dentist"


async def test_the_same_weekday_a_week_later_is_no_guess(box: Box) -> None:
    await box.call("set_reminder", when="2026-01-09 9:00", text="pills")
    await box.call("set_reminder", when="2026-01-09 15:00", text="dentist")
    assert (await box.call("cancel_reminder", query="friday"))["error"] == "unclear"


# --------------------------------------------------------------- already done


async def test_only_changes_count_as_done(box: Box) -> None:
    await box.call("set_reminder", when="2h", text="tea")
    await box.call("list_reminders")
    await box.call("web_search", "web", query="tea")
    await box.call("search_history", "web", query="post this")
    done = box.tools.already_done(box.caller)
    assert done.count("\n") == 1 and "set_reminder" in done


def test_a_changed_fact_is_asked_for_as_it_is_now() -> None:
    assert "since" in tools.TOOLS["remember"].parameters["content"]["description"]


# ------------------------------------------------------------- reminders.json


def _item(number: int, **changes: Any) -> dict[str, Any]:
    return {"id": number, "user_id": USER, "channel_id": CHANNEL, "due": OLD.isoformat(), "text": f"tea {number}", **changes}


@pytest.mark.parametrize("bad", [_item(2, due="soon"), _item(2, repeat="every blue moon"), {"id": 2}, None, "tea"])
def test_one_unreadable_entry_costs_only_itself(tmp_path: Path, bad: Any) -> None:
    path = tmp_path / STORE_NAME
    raw = json.dumps({"next_id": 9, "taken": [], "reminders": [_item(1), bad, _item(3)]}).encode()
    path.write_bytes(raw)
    assert [r.id for r in pending_for(tmp_path, USER)] == [1, 3]  # also for the service, before the bot has mended it
    store = ReminderStore(path, 5, clock=lambda: NOW)
    assert [r.id for r in store.for_user(USER)] == [1, 3]
    aside, = tmp_path.glob("reminders.corrupt-*.json")
    assert aside.read_bytes() == raw and len(json.loads(path.read_bytes())["reminders"]) == 2
    assert store.add(USER, CHANNEL, "2h", "cake").id == 9
    ReminderStore(path, 5, clock=lambda: NOW + timedelta(seconds=1))
    assert len(list(tmp_path.glob("reminders.corrupt-*.json"))) == 1  # mended


def test_a_file_without_its_next_id_keeps_its_reminders(tmp_path: Path) -> None:
    (tmp_path / STORE_NAME).write_text(json.dumps({"reminders": [_item(4)]}), encoding="utf-8")
    store = ReminderStore(tmp_path / STORE_NAME, 5, clock=lambda: NOW)
    assert store.add(USER, CHANNEL, "2h", "cake").id == 5


def test_a_reminder_is_on_the_disk_before_it_gets_its_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    steps: list[str] = []
    fsync, replace = os.fsync, os.replace
    monkeypatch.setattr(reminders.os, "fsync", lambda fd: (steps.append("fsync"), fsync(fd)))
    monkeypatch.setattr(reminders.os, "replace", lambda a, b: (steps.append("replace"), replace(a, b)))
    ReminderStore(tmp_path / STORE_NAME, 5, clock=lambda: NOW).add(USER, CHANNEL, "2h", "tea")
    hand_over(tmp_path, USER, CHANNEL, OLD, "cake", private=False, max_per_user=5)
    assert steps == ["fsync", "replace"] * 2


# --------------------------------------------------------------------- stems


def test_short_words_that_end_in_y() -> None:
    for forms in ("pay pays paying", "key keys", "buy buying buys", "try tried trying tries", "cry crying cried", "day days", "toy toys",
                  "fly flying flies"):
        assert len({stem(word) for word in forms.split()}) == 1
    assert len({stem(word) for word in ("key", "day", "dad", "the", "bus")}) == 5
    assert [i for i, _score in rank("keys", ["the red key is under the pot", "nothing"])][0] == 0
