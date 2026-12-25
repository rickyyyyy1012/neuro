"""Offline tests for core.history (per-chat transcript storage)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import pytest

from core.history import (
    DEFAULT_TITLE,
    ChatHistory,
    default_title,
    migrate_legacy_recent,
    write_recent_buffer,
)


class FakeClock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: float) -> None:
        self.now += timedelta(**kwargs)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(datetime(2026, 12, 20, 14, 30, 5, tzinfo=timezone.utc))


def test_round_trip_create_append_load_rename_delete(tmp_path: Path, clock: FakeClock) -> None:
    history = ChatHistory(tmp_path / "history", clock=clock)
    chat_id = history.create_chat()
    assert chat_id == "2026-12-20-1430"
    info = history.get_chat(chat_id)
    assert info.title == DEFAULT_TITLE and info.message_count == 0

    history.append(chat_id, "user", "What is the capital of France?")
    clock.advance(seconds=3)
    history.append(chat_id, "assistant", "Paris.")
    assert history.load_messages(chat_id) == [
        {"role": "user", "content": "What is the capital of France?"},
        {"role": "assistant", "content": "Paris."},
    ]

    # File layout: meta line first, then one JSON object per message with ts.
    lines = [json.loads(l) for l in (tmp_path / "history" / f"{chat_id}.jsonl").read_text("utf-8").splitlines()]
    assert lines[0]["type"] == "meta" and lines[0]["id"] == chat_id
    assert set(lines[1]) == {"ts", "role", "content"}

    info = history.get_chat(chat_id)
    assert info.title == "What is the capital of France?"  # auto-title from first user msg
    assert info.message_count == 2
    assert info.updated_at == clock.now

    history.set_title(chat_id, "  Geography   quiz ")
    assert history.get_chat(chat_id).title == "Geography quiz"
    history.append(chat_id, "user", "And Spain?")  # does not overwrite a custom title
    assert history.get_chat(chat_id).title == "Geography quiz"
    assert len(history.load_messages(chat_id)) == 3

    history.delete_chat(chat_id)
    assert history.list_chats() == []
    assert not history.exists(chat_id)


def test_list_chats_newest_first_by_last_activity(tmp_path: Path, clock: FakeClock) -> None:
    history = ChatHistory(tmp_path, clock=clock)
    first = history.create_chat()
    clock.advance(minutes=5)
    second = history.create_chat()
    clock.advance(minutes=5)
    third = history.create_chat()
    assert [c.id for c in history.list_chats()] == [third, second, first]

    clock.advance(minutes=5)
    history.append(first, "user", "bump")
    assert [c.id for c in history.list_chats()] == [first, third, second]


def test_same_minute_ids_are_unique_and_sortable(tmp_path: Path, clock: FakeClock) -> None:
    history = ChatHistory(tmp_path, clock=clock)
    ids = [history.create_chat() for _ in range(3)]
    assert ids == ["2026-12-20-1430", "2026-12-20-1430-2", "2026-12-20-1430-3"]
    assert sorted(ids) == ids


def test_default_title_truncates_on_word_boundary() -> None:
    assert default_title("  short\n question ") == "short question"
    long = "Please explain how the borrow checker in Rust interacts with lifetimes in async code"
    title = default_title(long)
    assert len(title) <= 51
    assert title.endswith("…")
    assert long.startswith(title[:-1])
    assert title[:-1] == title[:-1].rstrip()
    assert not title[:-1].endswith("lifet")  # never cut mid-word
    assert default_title("   ") == DEFAULT_TITLE


def test_last_chat_id_prefers_remembered_then_most_recent(tmp_path: Path, clock: FakeClock) -> None:
    history = ChatHistory(tmp_path, clock=clock)
    assert history.last_chat_id() is None
    a = history.create_chat()
    clock.advance(minutes=1)
    b = history.create_chat()
    assert history.last_chat_id() == b
    history.set_last_chat_id(a)
    assert history.last_chat_id() == a
    history.delete_chat(a)
    assert history.last_chat_id() == b


def test_invalid_ids_rejected(tmp_path: Path) -> None:
    history = ChatHistory(tmp_path)
    with pytest.raises(ValueError):
        history.load_messages("../config")


def test_legacy_recent_buffer_migrates_once(tmp_path: Path, clock: FakeClock) -> None:
    recent = tmp_path / "memory" / "recent.jsonl"
    write_recent_buffer(
        recent,
        [{"role": "user", "content": "old q"}, {"role": "assistant", "content": "old a"}],
        size=20,
    )
    history = ChatHistory(tmp_path / "history", clock=clock)
    chat_id = migrate_legacy_recent(history, recent)
    assert chat_id is not None
    assert history.get_chat(chat_id).title == "Legacy"
    assert [m["content"] for m in history.load_messages(chat_id)] == ["old q", "old a"]
    assert migrate_legacy_recent(history, recent) is None  # only when history is empty


def _file(history: ChatHistory, chat_id: str) -> Path:
    return history.base_dir / f"{chat_id}.jsonl"


def test_a_message_after_a_line_that_a_crash_cut_off_is_not_lost(tmp_path: Path, clock: FakeClock) -> None:
    history = ChatHistory(tmp_path, clock=clock)
    chat = history.create_chat("Friends")
    history.append(chat, "user", "one")
    whole = _file(history, chat).read_bytes()
    history.append(chat, "assistant", "cut off \U0001f600")
    for cut in (whole + b'{"ts": "2026', _file(history, chat).read_bytes()[:-5]):  # the second one in the middle of the emoji
        _file(history, chat).write_bytes(cut)
        for reader in (history, ChatHistory(tmp_path, clock=clock)):
            assert [m["content"] for m in reader.load_messages(chat)] == ["one"]
            assert reader.find_titled("Friends") == chat
        history.append(chat, "user", "two")
        for reader in (history, ChatHistory(tmp_path, clock=clock)):
            assert [m["content"] for m in reader.load_messages(chat)] == ["one", "two"]
            assert reader.get_chat(chat).message_count == 2


def test_half_an_emoji_does_not_cost_the_message(tmp_path: Path, clock: FakeClock) -> None:
    history = ChatHistory(tmp_path, clock=clock)
    chat = history.create_chat("Friends")
    history.append(chat, "assistant", "bye \ud83d")
    assert [m["content"] for m in ChatHistory(tmp_path).load_messages(chat)] == ["bye ?"]


def test_a_chat_is_read_once_until_someone_else_changes_it(
    tmp_path: Path, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    read: list[str] = []
    read_bytes = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda path: read.append(path.stem) or read_bytes(path))
    history = ChatHistory(tmp_path, clock=clock)
    chat = history.create_chat("Friends")
    history.append(chat, "user", "one")
    for text in ("two", "three"):  # like a turn
        assert history.find_titled("Friends") == chat
        assert history.load_entries(chat)[-1]["content"] != text
        history.append(chat, "assistant", text)
        assert history.load_messages(chat)[-1]["content"] == text
        assert history.get_chat(chat).message_count == len(history.load_messages(chat))
    assert read == [chat]
    ChatHistory(tmp_path, clock=clock).append(chat, "user", "from another program")
    assert history.load_messages(chat)[-1]["content"] == "from another program"
    assert history.get_chat(chat).message_count == 4
    history.load_entries(chat)[0]["content"] = "changed by the caller"
    assert history.load_messages(chat)[0]["content"] == "one"


def test_a_missing_chat_cannot_be_written_to(tmp_path: Path) -> None:
    history = ChatHistory(tmp_path)
    with pytest.raises(FileNotFoundError):
        history.append("2026-12-20-1430", "user", "one")
    assert list(tmp_path.iterdir()) == []
