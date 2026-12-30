"""The terminal and a chat that is gone, or whose file another program has open: it says so and goes on. Offline."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from textual.widgets import Input, Static

from core.config import AppConfig, MemorySection
from core.history import ChatHistory
from core.memory import MemoryStore
from tests.test_history_ui import _app, _seed_history, _transcript_text
from ui.history import CHAT_GONE, CHAT_IN_USE, HistoryScreen


class InUse:
    """Makes some files impossible to open, replace or delete, as Windows does while another program has them open."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.files: set[Path] = set()
        for name in ("open", "unlink", "read_bytes", "read_text", "write_text"):
            monkeypatch.setattr(Path, name, self._guarded(getattr(Path, name)))
        import core.history

        real = core.history.os.replace
        monkeypatch.setattr(core.history.os, "replace", lambda old, new: self._check(Path(new)) or real(old, new))

    def _check(self, path: Path) -> None:
        if path in self.files:
            raise PermissionError(13, "in use", str(path))

    def _guarded(self, real: Callable[..., Any]) -> Callable[..., Any]:
        def call(path: Path, *args: Any, **options: Any) -> Any:
            if args[:1] != ("x",):  # to make a file that is there already is another error
                self._check(path)
            return real(path, *args, **options)

        return call


@pytest.fixture
def in_use(monkeypatch: pytest.MonkeyPatch) -> InUse:
    monkeypatch.setattr("core.files.IN_USE_WAITS_S", ())
    return InUse(monkeypatch)


@pytest.fixture(autouse=True)
def _no_requests() -> Any:
    with patch("ui.chat.requests_today", return_value=0):
        yield


def _status(screen: Any) -> str:
    return str(screen.query_one("#history-status", Static).render())


def _notes(app: Any) -> list[str]:
    return [note.message for note in app._notifications]  # noqa: SLF001


@pytest.mark.parametrize(("keys", "gone"), [
    (("enter",), True), (("enter",), False), (("r", "x", "enter"), True), (("r", "x", "enter"), False), (("d", "d"), False),
], ids=["open-gone", "open-in-use", "rename-gone", "rename-in-use", "delete-in-use"])
async def test_f4_says_what_is_wrong_and_stays_open(tmp_path: Path, in_use: InUse, keys: tuple[str, ...], gone: bool) -> None:
    history, old, new = _seed_history(tmp_path / "history")
    app, file = _app(history), history.base_dir / f"{old}.jsonl"
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.press("f4")
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, HistoryScreen)
        await pilot.press("down")
        if gone:
            file.unlink()
        else:
            history._forget_lines(old)  # noqa: SLF001 - so that it has to be read
            in_use.files.add(file)
        await pilot.press(*keys)
        await pilot.pause()
        assert app.screen is screen and app.chat_id == new
        assert _status(screen) == (CHAT_GONE if gone else CHAT_IN_USE)
        assert [chat.id for chat in screen.chats] == ([new] if gone else [new, old])
        assert screen.selected_chat_id == (new if gone else old)
        if gone or keys[0] != "r":
            return
        # The new name is still there, and Enter tries it again.
        in_use.files.clear()
        await pilot.press("enter")
        await pilot.pause()
        assert history.get_chat(old).title == "x" and _status(screen) == ""


async def test_one_chat_in_use_does_not_hide_the_others(tmp_path: Path, in_use: InUse) -> None:
    history, old, new = _seed_history(tmp_path / "history")
    app = _app(history)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        history._forget_lines(old)  # noqa: SLF001
        in_use.files.add(history.base_dir / f"{old}.jsonl")
        await pilot.press("f4")
        await pilot.pause()
        assert isinstance(app.screen, HistoryScreen) and {chat.id for chat in app.screen.chats} == {old, new}


async def test_the_chat_is_deleted_although_last_json_is_in_use(tmp_path: Path, in_use: InUse) -> None:
    history, old, new = _seed_history(tmp_path / "history")
    app = _app(history)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.press("f4")
        await pilot.pause()
        in_use.files.add(history.base_dir / "last.json")
        await pilot.press("d", "d")
        await pilot.pause()
        assert _status(app.screen) == "Chat deleted." and not history.exists(new)
        await pilot.press("escape")
        await pilot.pause()
        assert app.chat_id == old


async def test_the_start_makes_a_new_chat_if_the_last_one_is_in_use(tmp_path: Path, in_use: InUse) -> None:
    history, old, new = _seed_history(tmp_path / "history")
    history.set_last_chat_id(new)
    app = _app(ChatHistory(history.base_dir))
    in_use.files |= {history.base_dir / f"{new}.jsonl", history.base_dir / "last.json"}
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        assert app.chat_id not in (None, old, new) and CHAT_IN_USE in _notes(app)
        await pilot.press("h", "i", "enter")
        await app.workers.wait_for_complete()
        assert [m["content"] for m in history.load_messages(app.chat_id)] == ["hi", "Fresh reply"]
        assert history.exists(new)


async def test_the_terminal_starts_without_any_place_for_chats(tmp_path: Path) -> None:
    history = ChatHistory(tmp_path / "history")
    app = _app(history)
    with patch.object(history, "create_chat", side_effect=PermissionError(13, "no")):
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            assert "Welcome" in _transcript_text(app) and any(note.startswith("No new chat") for note in _notes(app))
            await pilot.press("h", "i", "enter")
            await app.workers.wait_for_complete()
            assert "Fresh reply" in _transcript_text(app)


async def test_the_recent_buffer_may_be_in_use(tmp_path: Path, in_use: InUse) -> None:
    history, old, _new = _seed_history(tmp_path / "history")
    store = MemoryStore(AppConfig(memory=MemorySection(enabled=True)), embedder=lambda _t: [1.0, 0.0, 0.0, 0.0], embedding_dim=4, base_dir=tmp_path)
    app = _app(history, memory=store)
    try:
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            in_use.files.add(store.recent_path)
            await pilot.press("f4")
            await pilot.pause()
            await pilot.press("down", "enter")
            await pilot.pause()
            assert app.chat_id == old and "Old answer" in _transcript_text(app)
            assert any(note.startswith("Recent messages not saved") for note in _notes(app))
    finally:
        store.close()


async def test_an_empty_chat_in_use_does_not_stop_a_new_one(tmp_path: Path, in_use: InUse) -> None:
    history = ChatHistory(tmp_path / "history")
    app = _app(history)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        empty = app.chat_id
        in_use.files.add(history.base_dir / f"{empty}.jsonl")
        await pilot.press("ctrl+n")
        await pilot.pause()
        assert app.chat_id != empty and app.query_one("#chat-input", Input).display
