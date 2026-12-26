"""The launcher's logs, the bot's lock file, and the terminal: a reply, a broken config.toml and error texts."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import os
from pathlib import Path
import sys
import time
from typing import Any
from unittest.mock import patch

import pytest

import launcher
from core.config import AppConfig, MemorySection
from core.memory import MemoryStore
from core.process_control import pid_file
from providers.fake import FakeProvider
from tests.test_tray import neuro_tray
from ui.chat import ChatApp

windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")


# ------------------------------------------------------------------ launcher


def test_a_long_log_is_put_aside_not_emptied(tmp_path: Path) -> None:
    log, old = tmp_path / "logs" / "service.log", tmp_path / "logs" / "service.old.log"
    launcher.open_log(log).close()
    for crash in (b"first crash", b"second crash"):  # there is only ever one old file
        log.write_bytes(b"x" * launcher.MAX_LOG_BYTES + crash)
        launcher.open_log(log).close()
        assert old.read_bytes().endswith(crash)
        assert log.read_text(encoding="utf-8") == "--- what was here before is in service.old.log\n"
    launcher.open_log(log).close()
    assert log.stat().st_size < 100 and old.stat().st_size > launcher.MAX_LOG_BYTES


@windows
def test_a_long_log_that_is_in_use_is_continued(tmp_path: Path) -> None:
    log = tmp_path / "service.log"
    log.write_bytes(b"x" * (launcher.MAX_LOG_BYTES + 1))
    with log.open("ab"), launcher.open_log(log) as file:
        file.write(b"more")
    assert log.read_bytes().endswith(b"xmore") and not (tmp_path / "service.old.log").exists()


# ---------------------------------------------------------------------- tray


@windows
def test_a_lock_file_from_before_the_process_is_stale(tmp_path: Path) -> None:
    created = neuro_tray.created_at(os.getpid())
    assert created is not None and 0 <= time.time() - created < 24 * 3600
    lock = tmp_path / "bot.lock"
    assert not neuro_tray.bot_runs(lock)
    with pid_file(lock):
        assert neuro_tray.bot_runs(lock)
        hours_before = created - 7200  # Windows gave the pid of the killed bot to this process
        os.utime(lock, (hours_before, hours_before))
        assert not neuro_tray.bot_runs(lock)


# ------------------------------------------------------------------ terminal


class SlowSummary(FakeProvider):
    """The summary takes until ``go`` is set, and a reply until ``reply`` is."""

    def __init__(self) -> None:
        super().__init__(chunks=["Sure."], chunk_delay_seconds=0.0)
        self.go, self.summarizing, self.reply = asyncio.Event(), asyncio.Event(), asyncio.Event()
        self.reply.set()

    async def stream_chat(self, messages: Any, system: str) -> AsyncIterator[str]:
        if system.startswith("You summarize"):
            self.summarizing.set()
            await self.go.wait()
            yield "They talked about tea."
            return
        await self.reply.wait()
        async for chunk in super().stream_chat(messages, system):
            yield chunk


async def test_a_message_during_the_summary_gets_its_reply(tmp_path: Path) -> None:
    config = AppConfig(memory=MemorySection(enabled=True, summarize_every_n_turns=2))
    store = MemoryStore(config, embedder=lambda _t: [1.0, 0.0, 0.0, 0.0], embedding_dim=4, base_dir=tmp_path)
    provider = SlowSummary()
    app = ChatApp(provider=provider, system_prompt="Be concise.", memory=store, config=config,
                  config_path=tmp_path / "config.toml")
    try:
        with patch("ui.chat.requests_today", return_value=0):
            async with app.run_test() as pilot:
                await pilot.press("o", "n", "e", "enter")
                await asyncio.wait_for(provider.summarizing.wait(), 5)
                provider.reply.clear()
                await pilot.press("t", "w", "o", "enter")
                await pilot.pause(0.02)
                assert app.is_streaming  # the end of the first turn did not switch it off
                provider.reply.set()
                async with asyncio.timeout(5):
                    while app.is_streaming:
                        await pilot.pause(0.02)
                assert [m["content"] for m in app.messages] == ["one", "Sure.", "two", "Sure."]
                provider.go.set()
                await app.workers.wait_for_complete()
        assert "tea" in store.read_summary()
    finally:
        store.close()


async def test_f3_with_a_broken_config_keeps_the_file_and_the_app(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text("[ui\ntheme = 3", encoding="utf-8")
    app = ChatApp(provider=FakeProvider(), system_prompt="x", config=AppConfig(), config_path=path)
    with patch("ui.chat.requests_today", return_value=0):
        async with app.run_test() as pilot:
            before = app.theme
            await pilot.press("f3")
            await pilot.pause()
            assert app.theme != before and app.is_running
    assert path.read_text(encoding="utf-8") == "[ui\ntheme = 3"


@pytest.mark.parametrize(("event", "text"), [
    ({"error": "GeminiError", "detail": "invalid JSON"}, "Companion error: invalid JSON"),
    ({"error": "RuntimeError"}, "Companion error: RuntimeError"),
    ({"error": "GeminiRateLimitError", "detail": "429"}, "Rate limited by Gemini — try again in a bit."),
])
async def test_an_error_shows_what_the_service_says(tmp_path: Path, event: dict[str, Any], text: str) -> None:
    app = ChatApp(provider=FakeProvider(), system_prompt="x", config=AppConfig(), config_path=tmp_path / "config.toml")
    with patch("ui.chat.requests_today", return_value=0):
        async with app.run_test():
            app._pending_request = "1"  # noqa: SLF001
            app._on_service_event({"type": "error", "request_id": "1", **event})  # noqa: SLF001
            assert (app.transcript[-1].kind, app.transcript[-1].text) == ("error", text)
