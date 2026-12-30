"""Phase 7a: the terminal attaches to a running companion service, or stays local."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import threading
import time
from typing import Any
from unittest.mock import patch

import pytest
from textual.widgets import Static

from core import memory as memory_module
from core.companion_service import CompanionService
from core.config import AppConfig, PathsSection
from core.history import ChatHistory
from core.fakes import FakeBrain, FakeTTS
from core.memory import MemoryStore
from core.service_link import attach_terminal, service_file, write_service_file
from providers.fake import FakeProvider
from ui.chat import ChatApp, PasteInput, _reaction_line
from ui.history import HistoryScreen


async def _until(predicate: Any, timeout: float = 5.0) -> None:
    async def loop() -> None:
        while not predicate():
            await asyncio.sleep(0.02)

    await asyncio.wait_for(loop(), timeout)


class Rig:
    """A real in-process service (fake brain) and a terminal that looks for it."""

    def __init__(self, tmp_path: Path) -> None:
        self.config = AppConfig(
            paths=PathsSection(memory_dir=str(tmp_path / "memory"), requests_log=str(tmp_path / "requests.jsonl"))
        )
        self.brain = FakeBrain()
        self.server = CompanionService(self.config, self.brain, FakeTTS())
        self.provider = FakeProvider(chunk_delay_seconds=0.0)
        self.history = ChatHistory(tmp_path / "history")
        self.app = ChatApp(
            provider=self.provider, config=self.config, config_path=tmp_path / "config.toml", history=self.history,
            service_connector=lambda: attach_terminal(self.config),
        )

    async def start_service(self) -> None:
        port = await self.server.start(port=0, background=False)
        write_service_file(service_file(self.config), port, self.server.token)

    @property
    def attached(self) -> bool:
        return self.app._service is not None  # noqa: SLF001

    def last(self, n: int) -> list[tuple[str, str]]:
        return [(e.kind, e.text) for e in self.app.transcript[-n:]]

    def hint_shown(self) -> bool:
        return bool(self.app.query_one("#service-status", Static).display)


@pytest.fixture
async def rig(tmp_path: Path):  # type: ignore[no-untyped-def]
    rig = Rig(tmp_path)
    with patch("ui.chat.requests_today", return_value=0):
        yield rig
    await rig.server.stop()


async def test_reachable_service_gets_the_chat(rig: Rig) -> None:
    await rig.start_service()
    with patch.object(rig.provider, "stream_chat", side_effect=AssertionError("local model called")):
        async with rig.app.run_test(size=(120, 30)) as pilot:
            await _until(lambda: rig.attached)
            await pilot.pause()
            assert rig.hint_shown()
            assert str(rig.app.query_one("#service-status", Static).render()) == "Service: attached"

            await pilot.press("h", "i", "enter")
            await _until(lambda: rig.last(1) == [("assistant", "you said: hi")])
            assert rig.last(2)[0] == ("user", "hi") and not rig.app.is_streaming
            assert rig.brain.chat_kwargs == [{"chat_id": rig.app.chat_id, "input_source": "terminal"}]
            assert rig.history.load_messages(rig.app.chat_id) == []  # only the service writes history

            await pilot.press("ctrl+q")
            await pilot.pause()
    # Quitting only disconnects: the service is still up.
    await _until(lambda: not rig.server._sockets)  # noqa: SLF001
    again = await attach_terminal(rig.config)
    assert again is not None
    await again.link.close()


async def test_unreachable_service_means_local_mode(rig: Rig) -> None:
    write_service_file(service_file(rig.config), 9, "stale")  # left behind by a killed service
    async with rig.app.run_test(size=(120, 30)) as pilot:
        await rig.app.workers.wait_for_complete()
        assert not rig.attached and not rig.hint_shown()
        await pilot.press("h", "i", "enter")
        await _until(lambda: len(rig.history.load_messages(rig.app.chat_id)) == 2)
        assert rig.brain.calls == []


@pytest.fixture
def loads(rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Gives the terminal a memory, and records in which thread the (slow) embedding model is loaded."""
    threads: list[Any] = []

    def load(_name: str, _cache_dir: str) -> Any:
        threads.append(threading.current_thread())
        time.sleep(0.2)
        return (lambda _text: [1.0] + [0.0] * 383), 384

    monkeypatch.setattr(memory_module, "_default_load_embedder", load)
    rig.app.memory = MemoryStore(rig.config, base_dir=tmp_path)
    yield threads
    rig.app.memory.close()


async def test_the_model_is_not_loaded_while_attached(rig: Rig, loads: list[Any]) -> None:
    await rig.start_service()
    async with rig.app.run_test(size=(120, 30)) as pilot:
        await _until(lambda: rig.attached)
        await pilot.press("h", "i", "enter")
        await _until(lambda: rig.last(1) == [("assistant", "you said: hi")])
        rig.app._reload_memory(rig.config)  # noqa: SLF001 - settings saved
        await rig.server.stop()
        await _until(lambda: not rig.attached)
        await pilot.pause()
        assert loads == []

        rig.app.query_one("#chat-input", PasteInput).focus()
        await pilot.press("y", "o", "enter")  # now it is needed
        await _until(lambda: len(rig.history.load_messages(rig.app.chat_id)) == 2)
        await _until(lambda: rig.app.memory.turn_count() == 2)
    assert len(loads) == 1 and loads[0] is not threading.main_thread()


@pytest.mark.parametrize("connector", [True, False])
async def test_local_mode_loads_the_model_at_the_start(rig: Rig, loads: list[Any], connector: bool) -> None:
    if not connector:
        rig.app._service_connector = None  # noqa: SLF001
    async with rig.app.run_test(size=(120, 30)) as pilot:
        await _until(lambda: loads)
        await pilot.press("h", "i", "enter")  # while it is loading: waits for it, does not load it again
        await _until(lambda: rig.app.memory.turn_count() == 2)
        assert rig.last(1)[0][0] == "assistant"
    assert len(loads) == 1 and loads[0] is not threading.main_thread()


def test_starting_the_app_does_not_load_the_model(
    rig: Rig, loads: list[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app

    started: list[dict[str, Any]] = []

    class FakeApp:
        def __init__(self, **options: Any) -> None:
            started.append(options)

        def run(self) -> None: ...

    monkeypatch.setattr(app, "load_config", lambda: rig.config)
    monkeypatch.setattr(app, "ChatApp", FakeApp)
    monkeypatch.setattr(app, "REPO_ROOT", tmp_path)
    app.main()
    assert loads == [] and started[0]["memory"].enabled


async def test_discord_messages_show_in_the_terminal(rig: Rig) -> None:
    import aiohttp

    await rig.start_service()
    async with rig.app.run_test(size=(120, 30)) as pilot:
        await _until(lambda: rig.attached)
        await pilot.press("f4")  # events must also land while a popup covers the chat
        await _until(lambda: isinstance(rig.app.screen, HistoryScreen))
        url = f"http://127.0.0.1:{rig.server.port}/ws"
        async with aiohttp.ClientSession() as s, \
                s.ws_connect(url, params={"token": rig.server.token, "client": "discord"}) as disc:
            await disc.send_json({"type": "chat", "text": "yo", "request_id": "d1"})
            await _until(lambda: rig.last(1) == [("assistant", "you said: yo")])
            assert rig.last(2)[0] == ("user", "[discord] yo")
            await disc.send_json({"type": "chat", "text": "", "request_id": "d2",
                                  "image_b64": "aGk=", "image_mime": "image/png"})
            await _until(lambda: ("user", "[discord] [image]") in rig.last(2))
            for n, (content, quote) in enumerate((("y" * 70, "y" * 60 + "..."), ("short\none", "short one"))):
                await disc.send_json({"type": "chat", "text": f"why {n}", "reply_to": {
                    "message_id": "5", "author_name": "Neuro", "is_from_bot": True, "content": content}})
                shown = f'[discord] (replying to Neuro: "{quote}") why {n}'
                await _until(lambda shown=shown: rig.last(2)[0] == ("user", shown))
                await _until(lambda n=n: rig.last(1) == [("assistant", f"you said: why {n}")])


async def test_discord_messages_show_who_wrote_them(rig: Rig) -> None:
    import aiohttp

    await rig.start_service()
    async with rig.app.run_test(size=(120, 30)):
        await _until(lambda: rig.attached)
        url = f"http://127.0.0.1:{rig.server.port}/ws"
        async with aiohttp.ClientSession() as s, \
                s.ws_connect(url, params={"token": rig.server.token, "client": "discord"}) as disc:
            alice = {"id": "8", "name": "Alice", "is_owner": False}
            quoted = {"message_id": "5", "author_name": "Neuro", "is_from_bot": True, "content": "hm"}
            for n, (extra, shown) in enumerate((
                ({"text": "hello"}, "[discord] Alice: hello"),
                ({"text": "why", "reply_to": quoted}, '[discord] (replying to Neuro: "hm") Alice: why'),
                ({"text": "", "image_b64": "aGk=", "image_mime": "image/png"}, "[discord] [image] Alice"),
                ({"text": "hi", "source": "discord-voice"}, "[discord voice] Alice: hi"),
            ), start=1):
                await disc.send_json({"type": "chat", "speaker": alice, **extra})
                await _until(lambda n=n: sum(kind == "assistant" for kind, _ in rig.last(99)) == n)
                assert rig.last(2)[0] == ("user", shown)


def test_reaction_line() -> None:
    line = '[ricky reacted \U0001f44d to your message: "{}"]'
    assert _reaction_line(line.format("a\nb")) == '[discord reaction] ricky reacted \U0001f44d to "a b"'
    assert _reaction_line(line.format("x" * 90)).endswith(f' to "{"x" * 60}..."')
    assert _reaction_line("something else") == "[discord reaction] something else"


async def test_reactions_show_in_the_terminal(rig: Rig) -> None:
    import aiohttp

    await rig.start_service()
    async with rig.app.run_test(size=(120, 30)):
        await _until(lambda: rig.attached)
        url = f"http://127.0.0.1:{rig.server.port}/ws"
        async with aiohttp.ClientSession() as s, \
                s.ws_connect(url, params={"token": rig.server.token, "client": "discord"}) as disc:
            text = '[ricky reacted \U0001f44d to your message: "hm"]'
            await disc.send_json({"type": "chat", "text": text, "source": "discord-reaction"})
            await _until(lambda: rig.last(1) == [("user", '[discord reaction] ricky reacted \U0001f44d to "hm"')])


async def test_switching_chats_while_attached(rig: Rig) -> None:
    await rig.start_service()
    async with rig.app.run_test(size=(120, 30)) as pilot:
        await _until(lambda: rig.attached)
        rig.history.append(rig.app.chat_id, "user", "keep me")
        before = rig.app.chat_id
        await pilot.press("ctrl+n")
        await _until(lambda: rig.app.chat_id != before)
        await pilot.press("h", "i", "enter")
        await _until(lambda: rig.last(1) == [("assistant", "you said: hi")])
        assert rig.brain.chat_kwargs[-1]["chat_id"] == rig.app.chat_id


async def test_proactive_watch_and_screenshot_turns_show_in_the_terminal(rig: Rig) -> None:
    import aiohttp

    await rig.start_service()
    async with rig.app.run_test(size=(120, 30)):
        await _until(lambda: rig.attached)
        base, token = f"http://127.0.0.1:{rig.server.port}", rig.server.token
        picture = {"type": "chat", "text": "Look at my screen.", "image_b64": "aGk=", "image_mime": "image/png"}
        async with aiohttp.ClientSession() as s:
            async with s.post(f"{base}/proactive/test", params={"token": token}) as r:
                assert r.status == 200
            await _until(lambda: rig.last(1) == [("assistant", "psst, still there?")])
            for client, source, label in (("discord", "watch", "watch"), ("other", "screenshot", "screenshot")):
                async with s.ws_connect(f"{base}/ws", params={"token": token, "client": client}) as ws:
                    await ws.send_json({**picture, "source": source})
                    await _until(lambda label=label: rig.last(2) == [
                        ("user", f"[{label}] Look at my screen."), ("assistant", "you said: Look at my screen.")])


async def test_an_error_for_our_message_ends_the_spinner(rig: Rig) -> None:
    async def fail(*a: Any, **k: Any) -> Any:
        raise RuntimeError("secret detail")

    rig.brain.companion_turn = fail  # type: ignore[method-assign]
    await rig.start_service()
    async with rig.app.run_test(size=(120, 30)) as pilot:
        await _until(lambda: rig.attached)
        await pilot.press("h", "i", "enter")
        await _until(lambda: rig.last(1) == [("error", "Companion error: RuntimeError")])
        assert not rig.app.is_streaming and rig.app.messages == []  # the unanswered message is dropped


async def test_f6_does_nothing(rig: Rig) -> None:
    async with rig.app.run_test(size=(120, 30)) as pilot:
        before = list(rig.app.transcript)
        await pilot.press("f6")
        await pilot.pause()
        assert rig.app.transcript == before and "F6" not in str(rig.app.query_one("#key-hints", Static).render())


async def test_losing_the_service_falls_back_to_local_mode(rig: Rig) -> None:
    gate = asyncio.Event()

    async def never(*a: Any, **k: Any) -> Any:
        await gate.wait()

    rig.brain.companion_turn = never  # type: ignore[method-assign]
    await rig.start_service()
    async with rig.app.run_test(size=(120, 30)) as pilot:
        await _until(lambda: rig.attached)
        await pilot.press("h", "i", "enter")
        await _until(lambda: rig.server._busy.locked())  # noqa: SLF001
        stopping = asyncio.create_task(rig.server.stop())
        await _until(lambda: not rig.attached)
        await pilot.pause()
        assert not rig.app.is_streaming and not rig.hint_shown()
        gate.set()
        await stopping
        rig.app.query_one("#chat-input", PasteInput).focus()
        await pilot.press("y", "o", "enter")
        await _until(lambda: len(rig.history.load_messages(rig.app.chat_id)) == 2)  # answered locally


def test_the_file_of_a_new_service_replaces_one_that_is_in_use(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path, real, tries = tmp_path / "service.json", os.replace, []
    write_service_file(path, 1, "old")

    def replace(source: Any, target: Any) -> None:
        tries.append(target)
        if len(tries) < 3:  # a client reads it at this moment
            raise PermissionError(13, "in use")
        real(source, target)

    monkeypatch.setattr(os, "replace", replace)
    write_service_file(path, 2, "new")
    assert json.loads(path.read_text(encoding="utf-8")) == {"port": 2, "token": "new", "pid": os.getpid()}
