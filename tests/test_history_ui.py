"""Offline UI tests for the F4 chat history popup and per-chat memory scoping."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from textual.widgets import Input, OptionList, Static

from core.config import AppConfig, MemorySection
from core.history import ChatHistory
from core.memory import MemoryStore
from providers.fake import FakeProvider
from ui.chat import ChatApp
from ui.history import HistoryScreen, human_time


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 20, 9, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        self.now += timedelta(minutes=1)  # every event is a minute later -> stable ordering
        return self.now


def _seed_history(base: Path) -> tuple[ChatHistory, str, str]:
    history = ChatHistory(base, clock=Clock())
    old = history.create_chat()
    history.append(old, "user", "Old question about rust")
    history.append(old, "assistant", "Old answer")
    new = history.create_chat()
    history.append(new, "user", "Newer question about python")
    history.append(new, "assistant", "Newer answer")
    return history, old, new


def _app(history: ChatHistory, *, memory: MemoryStore | None = None, delay: float = 0.0) -> ChatApp:
    return ChatApp(
        provider=FakeProvider(chunks=["Fresh ", "reply"], chunk_delay_seconds=delay),
        system_prompt="Be brief.",
        memory=memory,
        history=history,
    )


def _transcript_text(app: ChatApp) -> str:
    return "\n".join(entry.text for entry in app.transcript)


def test_human_time_formats() -> None:
    now = datetime(2026, 12, 20, 18, 0).astimezone()
    assert human_time(now.replace(hour=14, minute=30), now) == "Today 14:30"
    assert human_time(now - timedelta(days=1, hours=8, minutes=45), now) == "Yesterday 09:15"
    assert human_time(now.replace(day=18, hour=22, minute=0), now) == "Dec 18, 22:00"
    assert human_time(now.replace(year=2025, day=5), now) == "Dec 5, 2025"


async def test_startup_resumes_latest_chat_and_records_turns(tmp_path: Path) -> None:
    history, old, new = _seed_history(tmp_path / "history")
    app = _app(history)
    with patch("ui.chat.requests_today", return_value=0):
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            assert app.chat_id == new
            assert "Newer answer" in _transcript_text(app)
            assert app.last_response == "Newer answer"
            assert "Newer question" in str(app.query_one("#chat-title", Static).render())
            assert "F4 history" in str(app.query_one("#key-hints", Static).render())

            await pilot.press(*"follow up", "enter")
            await app.workers.wait_for_complete()
            await pilot.pause()

    contents = [m["content"] for m in history.load_messages(new)]
    assert contents[-2:] == ["follow up", "Fresh reply"]


async def test_startup_creates_chat_when_history_empty(tmp_path: Path) -> None:
    history = ChatHistory(tmp_path / "history")
    app = _app(history)
    with patch("ui.chat.requests_today", return_value=0):
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            assert app.chat_id is not None
            assert [c.id for c in history.list_chats()] == [app.chat_id]
            assert history.get_chat(app.chat_id).title == "New chat"

            await pilot.press(*"name me please", "enter")
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert history.get_chat(app.chat_id).title == "name me please"


async def test_f4_lists_newest_first_enter_opens_and_esc_cancels(tmp_path: Path) -> None:
    history, old, new = _seed_history(tmp_path / "history")
    app = _app(history)
    with patch("ui.chat.requests_today", return_value=0):
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.press("f4")
            await pilot.pause()
            screen = app.screen
            assert isinstance(screen, HistoryScreen)
            assert [c.id for c in screen.chats] == [new, old]
            assert screen.selected_chat_id == new  # active chat preselected

            # Esc closes without changing anything.
            await pilot.press("down", "escape")
            await pilot.pause()
            assert not isinstance(app.screen, HistoryScreen)
            assert app.chat_id == new

            # Down + Enter loads the older chat into the transcript.
            await pilot.press("f4")
            await pilot.pause()
            await pilot.press("down", "enter")
            await pilot.pause()
            assert not isinstance(app.screen, HistoryScreen)
            assert app.chat_id == old
            text = _transcript_text(app)
            assert "Old answer" in text and "Newer answer" not in text
            assert app.messages == history.load_messages(old)
            assert history.last_chat_id() == old


async def test_enter_refused_while_streaming(tmp_path: Path) -> None:
    history, old, new = _seed_history(tmp_path / "history")
    app = _app(history, delay=0.5)
    with patch("ui.chat.requests_today", return_value=0):
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.press(*"slow one", "enter")
            await pilot.pause(0.05)
            assert app.is_streaming
            await pilot.press("f4")
            await pilot.pause()
            assert isinstance(app.screen, HistoryScreen)
            with patch.object(app, "notify") as notify:
                await pilot.press("down", "enter")
                await pilot.pause()
            assert isinstance(app.screen, HistoryScreen)  # stays open
            assert any("Streaming in progress" in str(c.args[0]) for c in notify.call_args_list)
            assert app.chat_id == new
            await pilot.press("escape")
            await app.workers.wait_for_complete()


async def test_ctrl_n_and_popup_n_create_new_chat(tmp_path: Path) -> None:
    history, old, new = _seed_history(tmp_path / "history")
    app = _app(history)
    with patch("ui.chat.requests_today", return_value=0):
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            await pilot.press("ctrl+n")
            await pilot.pause()
            fresh = app.chat_id
            assert fresh not in (old, new)
            assert app.messages == []
            assert [e.kind for e in app.transcript] == ["banner"]
            assert app.last_response == ""

            # A second Ctrl+N on an untouched chat drops the empty one.
            await pilot.press("ctrl+n")
            await pilot.pause()
            ids = [c.id for c in history.list_chats()]
            assert fresh not in ids and app.chat_id in ids and len(ids) == 3

            await pilot.press("f4")
            await pilot.pause()
            await pilot.press("n")
            await pilot.pause()
            assert not isinstance(app.screen, HistoryScreen)
            assert len(history.list_chats()) == 3  # previous empty chat replaced again


async def test_a_title_that_looks_like_markup_is_plain_text(tmp_path: Path) -> None:
    title = "notes [/b] for [red]today"
    history = ChatHistory(tmp_path / "history", clock=Clock())
    app = _app(history)
    with patch("ui.chat.requests_today", return_value=0):
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            app.query_one("#chat-input", Input).value = title  # the first message becomes the title
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert title in str(app.query_one("#chat-title", Static).render())

            await pilot.press("f4")
            await pilot.pause()
            screen = app.screen
            assert isinstance(screen, HistoryScreen)
            assert title in str(screen.query_one("#history-list", OptionList).get_option_at_index(0).prompt)
            await pilot.press("d")
            await pilot.pause()
            assert f"Delete \u201c{title}\u201d?" in str(screen.query_one("#history-status", Static).render())


async def test_rename_and_delete_inline(tmp_path: Path) -> None:
    history, old, new = _seed_history(tmp_path / "history")
    app = _app(history)
    with patch("ui.chat.requests_today", return_value=0):
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.press("f4")
            await pilot.pause()
            screen = app.screen
            assert isinstance(screen, HistoryScreen)

            # Rename the older chat: R, type, Enter. Letters go to the box, not bindings.
            await pilot.press("down", "r")
            await pilot.pause()
            box = screen.query_one("#history-rename")
            assert box.display and screen.focused is box
            box.value = ""
            await pilot.press(*"Rust notes", "enter")
            await pilot.pause()
            assert history.get_chat(old).title == "Rust notes"
            assert isinstance(app.screen, HistoryScreen)
            assert screen.selected_chat_id == old

            # Esc while renaming cancels only the rename.
            await pilot.press("r")
            await pilot.press(*"xx", "escape")
            await pilot.pause()
            assert isinstance(app.screen, HistoryScreen)
            assert history.get_chat(old).title == "Rust notes"

            # D then another key cancels; D, D deletes.
            await pilot.press("d")
            await pilot.pause()
            assert "Delete" in str(screen.query_one("#history-status", Static).render())
            await pilot.press("x")
            await pilot.pause()
            assert history.exists(old)
            await pilot.press("d", "d")
            await pilot.pause()
            assert not history.exists(old)
            assert [c.id for c in screen.chats] == [new]
            assert screen.query_one("#history-list", OptionList).option_count == 1

            # Deleting the active chat, then closing, moves the app to another chat.
            await pilot.press("d", "y", "escape")
            await pilot.pause()
            assert not history.exists(new)
            assert not isinstance(app.screen, HistoryScreen)
            assert app.chat_id is not None and history.exists(app.chat_id)
            assert app.messages == []


async def test_switching_chats_scopes_memory_recent_buffer(tmp_path: Path) -> None:
    history, old, new = _seed_history(tmp_path / "history")
    config = AppConfig(memory=MemorySection(enabled=True, recent_buffer_size=20))
    store = MemoryStore(config, embedder=lambda _t: [1.0, 0.0, 0.0, 0.0], embedding_dim=4, base_dir=tmp_path)
    app = _app(history, memory=store)

    def recent_contents() -> list[str]:
        """Recent-buffer turns from get_context (query and global retrieval block excluded)."""
        ctx = store.get_context("probe", system_prompt="Be brief.")
        return [
            t["content"]
            for t in ctx.context_turns
            if t["content"] != "probe" and not t["content"].startswith("[Retrieved Memory]")
        ]

    try:
        with patch("ui.chat.requests_today", return_value=0):
            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                assert recent_contents() == ["Newer question about python", "Newer answer"]

                await pilot.press("f4")
                await pilot.pause()
                await pilot.press("down", "enter")
                await pilot.pause()
                assert app.chat_id == old
                assert recent_contents() == ["Old question about rust", "Old answer"]

                # New turns land in this chat's buffer (via MemoryStore.add_turn).
                await pilot.press(*"more rust, and a lot of it", "enter")
                await app.workers.wait_for_complete()
                await pilot.pause()
                assert recent_contents()[-2:] == ["more rust, and a lot of it", "Fresh reply"]
                assert "Newer answer" not in recent_contents()

                await pilot.press("ctrl+n")
                await pilot.pause()
                assert recent_contents() == []
                # Long-term memory (vectors.db) stays global across chats.
                ctx = store.get_context("probe", system_prompt="Be brief.")
                assert "more rust" in ctx.context_turns[0]["content"]
    finally:
        store.close()


async def test_legacy_recent_buffer_migrated_on_first_start(tmp_path: Path) -> None:
    config = AppConfig(memory=MemorySection(enabled=True))
    store = MemoryStore(config, embedder=lambda _t: [1.0, 0.0, 0.0, 0.0], embedding_dim=4, base_dir=tmp_path)
    store.add_turn("user", "pre-history question")
    store.add_turn("assistant", "pre-history answer")
    history = ChatHistory(tmp_path / "history")
    app = _app(history, memory=store)
    try:
        with patch("ui.chat.requests_today", return_value=0):
            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                chats = history.list_chats()
                assert [c.title for c in chats] == ["Legacy"]
                assert app.chat_id == chats[0].id
                assert "pre-history answer" in _transcript_text(app)
    finally:
        store.close()


async def test_selected_row_highlight_is_visible(tmp_path: Path) -> None:
    """Regression: modal fade-in must not leave the highlighted row blended to invisibility."""
    history, old, new = _seed_history(tmp_path / "history")
    app = _app(history)
    with patch("ui.chat.requests_today", return_value=0):
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.press("f4")
            await pilot.pause(0.4)
            option_list = app.screen.query_one("#history-list", OptionList)
            plain = option_list.get_visual_style("option-list--option")
            highlighted = option_list.get_visual_style(
                "option-list--option", "option-list--option-highlighted"
            )
            assert highlighted.background != plain.background


# --------------------------------------------------------------------------
# Ctrl+L semantics, failed replies, and old-chat continuation (end-to-end).


class RecordingProvider(FakeProvider):
    """FakeProvider that remembers every (messages, system) it was asked to stream."""

    def __init__(self, **kwargs: object) -> None:
        super().__init__(**kwargs)  # type: ignore[arg-type]
        self.calls: list[tuple[list[dict[str, str]], str]] = []

    def stream_chat(self, messages, system):  # type: ignore[override]
        self.calls.append(([dict(m) for m in messages], system))
        return super().stream_chat(messages, system)


class RaisingProvider(FakeProvider):
    name = "raising"

    async def stream_chat(self, messages, system):  # type: ignore[override]
        raise RuntimeError("boom: upstream unavailable")
        yield ""  # pragma: no cover - makes this an async generator


def _store(tmp_path: Path, recent_buffer_size: int = 20) -> MemoryStore:
    config = AppConfig(memory=MemorySection(enabled=True, recent_buffer_size=recent_buffer_size))
    return MemoryStore(config, embedder=lambda _t: [1.0, 0.0, 0.0, 0.0], embedding_dim=4, base_dir=tmp_path)


def _sent_contents(provider: RecordingProvider) -> list[str]:
    """Contents of the last request, minus the global [Retrieved Memory] block."""
    messages, _system = provider.calls[-1]
    return [m["content"] for m in messages if not m["content"].startswith("[Retrieved Memory]")]


async def test_ctrl_l_starts_a_new_chat_like_ctrl_n(tmp_path: Path) -> None:
    history, old, new = _seed_history(tmp_path / "history")
    store = _store(tmp_path)
    app = _app(history, memory=store)
    try:
        with patch("ui.chat.requests_today", return_value=0):
            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                assert app.chat_id == new
                assert "^N/^L new chat" in str(app.query_one("#key-hints", Static).render())

                await pilot.press("ctrl+l")
                await pilot.pause()
                fresh = app.chat_id
                assert fresh not in (old, new)
                assert app.messages == [] and [e.kind for e in app.transcript] == ["banner"]
                assert store.read_recent() == []  # memory buffer follows the new, empty chat
                # The cleared chat is untouched in history and can be reopened.
                assert [m["content"] for m in history.load_messages(new)] == [
                    "Newer question about python",
                    "Newer answer",
                ]
                assert history.last_chat_id() == fresh

                # Same path as Ctrl+N: an untouched chat is replaced, not accumulated.
                await pilot.press("ctrl+l")
                await pilot.pause()
                assert not history.exists(fresh)
                assert len(history.list_chats()) == 3
    finally:
        store.close()


async def test_failed_reply_leaves_history_live_list_and_memory_consistent(tmp_path: Path) -> None:
    history, old, new = _seed_history(tmp_path / "history")
    store = _store(tmp_path)
    before_history = history.load_messages(new)
    app = ChatApp(provider=RaisingProvider(), system_prompt="Be brief.", memory=store, history=history)
    try:
        with patch("ui.chat.requests_today", return_value=0):
            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                before_live = list(app.messages)
                before_recent = store.read_recent()

                await pilot.press(*"this will fail", "enter")
                await app.workers.wait_for_complete()
                await pilot.pause()

                assert not app.is_streaming
                assert app.transcript[-1].kind == "error"
                assert "boom" in app.transcript[-1].text
                # Nothing about the failed exchange persists anywhere the model would see it.
                assert app.messages == before_live
                assert history.load_messages(new) == before_history
                assert store.read_recent() == before_recent
                assert store.turn_count() == 0
                # The chat title is not changed by a failed first message either.
                assert history.get_chat(new).title == "Newer question about python"
    finally:
        store.close()


async def test_continuing_old_chat_sends_that_chats_recent_turns(tmp_path: Path) -> None:
    history, old, new = _seed_history(tmp_path / "history")
    store = _store(tmp_path)
    provider = RecordingProvider(chunks=["ok"], chunk_delay_seconds=0.0)
    app = ChatApp(provider=provider, system_prompt="Be brief.", memory=store, history=history)
    try:
        with patch("ui.chat.requests_today", return_value=0):
            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                await pilot.press("f4")
                await pilot.pause()
                await pilot.press("down", "enter")
                await pilot.pause()
                assert app.chat_id == old

                await pilot.press(*"continue rust", "enter")
                await app.workers.wait_for_complete()
                await pilot.pause()

        assert _sent_contents(provider) == ["Old question about rust", "Old answer", "continue rust"]
        assert [m["content"] for m in history.load_messages(old)][-2:] == ["continue rust", "ok"]
        assert [m["content"] for m in history.load_messages(new)] == [
            "Newer question about python",
            "Newer answer",
        ]
    finally:
        store.close()


async def test_restart_resumes_saved_chat_and_rebuilds_recent_buffer(tmp_path: Path) -> None:
    history, old, new = _seed_history(tmp_path / "history")
    for i in range(3):
        history.append(old, "user", f"rust q{i}")
        history.append(old, "assistant", f"rust a{i}")
    history.set_last_chat_id(old)  # saved by a previous session

    # The on-disk buffer belongs to the *other* chat (as if the last session ended there).
    store = _store(tmp_path, recent_buffer_size=4)
    from core.history import write_recent_buffer

    write_recent_buffer(store.recent_path, history.load_messages(new), size=4)
    store.close()

    # "Restart": brand-new store and app over the same directories.
    store = _store(tmp_path, recent_buffer_size=4)
    provider = RecordingProvider(chunks=["ok"], chunk_delay_seconds=0.0)
    app = ChatApp(
        provider=provider, system_prompt="Be brief.", memory=store, history=ChatHistory(tmp_path / "history")
    )
    try:
        with patch("ui.chat.requests_today", return_value=0):
            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                assert app.chat_id == old
                # Rebuilt from the resumed chat (last N=4 turns) before any message is sent.
                assert [t["content"] for t in store.read_recent()] == ["rust q1", "rust a1", "rust q2", "rust a2"]
                assert "rust a2" in _transcript_text(app)

                await pilot.press(*"next", "enter")
                await app.workers.wait_for_complete()
                await pilot.pause()

        assert _sent_contents(provider) == ["rust q1", "rust a1", "rust q2", "rust a2", "next"]
    finally:
        store.close()
