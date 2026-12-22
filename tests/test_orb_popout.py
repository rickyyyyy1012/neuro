"""F6 pop-out: the orb opens, the terminal stays usable and chats through the orb server
(Phase 5 unified chat), then the terminal reverts to its local path when the orb closes."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import patch

from textual.widgets import Static

from core.config import AppConfig, PathsSection
from core.orb_launcher import OrbLaunchError
from providers.fake import FakeProvider
from ui.chat import ChatApp, PasteInput


class FakeElectron:
    def __init__(self) -> None:
        self.closed = asyncio.Event()

    async def wait(self) -> int:
        await self.closed.wait()
        return 0


class FakeOrbSession:
    """Async context manager standing in for core.orb_launcher.OrbSession."""

    def __init__(self, fail: str | None = None, link: Any | None = None) -> None:
        self.fail = fail
        self.link = link
        self.link_error: str | None = None
        self.electron = FakeElectron()
        self.attempted = asyncio.Event()  # __aenter__ was called (the orb worker is running)
        self.entered = asyncio.Event()
        self.exited = False

    async def __aenter__(self) -> FakeElectron:
        self.attempted.set()
        if self.fail:
            raise OrbLaunchError(self.fail)
        self.entered.set()
        return self.electron

    async def __aexit__(self, *exc: object) -> None:
        self.exited = True


def _app(tmp_path: Path, session: FakeOrbSession) -> ChatApp:
    cfg = AppConfig(paths=PathsSection(requests_log=str(tmp_path / "requests.jsonl")))
    return ChatApp(provider=FakeProvider(chunk_delay_seconds=0.0), config=cfg, orb_session_factory=lambda: session)


async def test_f6_keeps_terminal_usable_and_resumes_on_orb_close(tmp_path: Path) -> None:
    session = FakeOrbSession()
    app = _app(tmp_path, session)
    counts = iter([3, 9])  # mount, then after the orb closes
    with patch("ui.chat.today_ok_count", side_effect=lambda *a, **k: next(counts)):
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            hints = str(app.query_one("#key-hints", Static).render())
            assert hints.startswith("F6 orb") and "F4 history" in hints

            await pilot.press("f6")
            await asyncio.wait_for(session.entered.wait(), 2)
            await pilot.pause()
            chat_input = app.query_one("#chat-input", PasteInput)
            banner = app.query_one("#orb-banner", Static)
            assert app.orb_open and not chat_input.disabled and banner.display
            assert "close the orb to return" in str(banner.render())
            assert "through the orb" in str(banner.render())

            await pilot.press("f6")  # a second F6 while open is ignored
            assert app.orb_open

            session.electron.closed.set()  # user pops back
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert session.exited and not app.orb_open
            assert not chat_input.disabled and not banner.display
            assert app.focused is chat_input
            assert "Requests today: 9" in str(app.query_one("#request-counter", Static).render())


async def test_f6_launch_error_shown_and_input_reenabled(tmp_path: Path) -> None:
    session = FakeOrbSession(fail="orb server did not report ORB_READY in time.")
    app = _app(tmp_path, session)
    with patch("ui.chat.today_ok_count", return_value=0):
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.press("f6")
            # pilot.press can return before the F6 binding has created the orb worker, in
            # which case wait_for_complete() would see no worker. Wait until the worker has
            # actually entered the session, then wait for it to finish.
            await asyncio.wait_for(session.attempted.wait(), 5)
            assert app._orb_worker is not None  # noqa: SLF001
            await app._orb_worker.wait()  # noqa: SLF001
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert not app.orb_open and not app.query_one("#chat-input", PasteInput).disabled
            assert app.transcript[-1].kind == "error"
            assert "ORB_READY" in app.transcript[-1].text


async def test_orb_settings_written_while_open_are_reloaded(tmp_path: Path) -> None:
    """The orb panel writes [orb] while the TUI is paused; a later F1 save must not revert it."""
    from core.config import save_config, save_section

    cfg_path = tmp_path / "config.toml"
    session = FakeOrbSession()
    cfg = AppConfig(paths=PathsSection(requests_log=str(tmp_path / "requests.jsonl")))
    save_config(cfg, cfg_path)
    app = ChatApp(
        provider=FakeProvider(chunk_delay_seconds=0.0), config=cfg, config_path=cfg_path,
        orb_session_factory=lambda: session,
    )
    with patch("ui.chat.today_ok_count", return_value=0):
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.press("f6")
            await asyncio.wait_for(session.entered.wait(), 5)
            save_section("orb", {"theme": "amber", "muted": True}, cfg_path)  # the orb panel
            session.electron.closed.set()
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert app.config.orb.theme == "amber" and app.config.orb.muted


async def test_ctrl_q_closes_orb_session_before_quitting(tmp_path: Path) -> None:
    session = FakeOrbSession()
    app = _app(tmp_path, session)
    with patch("ui.chat.today_ok_count", return_value=0):
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.press("f6")
            await asyncio.wait_for(session.entered.wait(), 2)
            await pilot.press("ctrl+q")
            await pilot.pause()
    assert session.exited  # __aexit__ ran (Electron + server stopped) before the app exited
    assert app.return_code == 0 or app.return_code is None


class FakeLink:
    """Stands in for core.orb_launcher.OrbLink; the test pushes server events into it."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self.closed = False

    async def send_chat(self, text: str, *, chat_id: str | None, request_id: str) -> bool:
        self.sent.append({"text": text, "chat_id": chat_id, "request_id": request_id})
        return True

    async def events(self):  # type: ignore[no-untyped-def]
        while True:
            event = await self.queue.get()
            if event is None:
                return
            yield event


async def _until(predicate: Any, timeout: float = 3.0) -> None:
    async def loop() -> None:
        while not predicate():
            await asyncio.sleep(0.02)

    await asyncio.wait_for(loop(), timeout)


async def test_typing_routes_through_orb_server_while_open(tmp_path: Path) -> None:
    link = FakeLink()
    session = FakeOrbSession(link=link)
    provider = FakeProvider(chunk_delay_seconds=0.0)
    cfg = AppConfig(paths=PathsSection(requests_log=str(tmp_path / "requests.jsonl")))
    app = ChatApp(provider=provider, config=cfg, orb_session_factory=lambda: session)
    with patch("ui.chat.today_ok_count", return_value=0), \
            patch.object(provider, "stream_chat", side_effect=AssertionError("local model called")):
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.press("f6")
            await asyncio.wait_for(session.entered.wait(), 2)
            await pilot.pause()
            await pilot.press("h", "i", "enter")
            await _until(lambda: link.sent)
            assert app.query_one("#chat-input", PasteInput).value == ""
            assert link.sent[0]["text"] == "hi"
            assert [e.text for e in app.transcript if e.kind == "user"] == ["hi"]
            assert app.is_streaming  # thinking spinner until the reply arrives over the WS

            rid = link.sent[0]["request_id"]
            await link.queue.put({"type": "reply", "reply": "hey you", "request_id": rid, "user_text": "hi"})
            await _until(lambda: not app.is_streaming)
            assert app.transcript[-1].kind == "assistant" and app.transcript[-1].text == "hey you"
            assert app.last_response == "hey you"

            # proactive and orb-originated (screenshot) turns show up in the terminal too
            await link.queue.put({"type": "proactive", "reply": "psst"})
            await link.queue.put({"type": "reply", "reply": "nice screen", "request_id": None,
                                  "user_text": "Look at my screen.", "has_image": True})
            await _until(lambda: app.transcript[-1].text == "nice screen")
            texts = [(e.kind, e.text) for e in app.transcript[-3:]]
            await link.queue.put({"type": "reply", "reply": "still nice", "request_id": "w1", "input_source": "watch",
                                  "user_text": "Look at my screen.", "has_image": True})
            await _until(lambda: app.transcript[-1].text == "still nice")
            assert app.transcript[-2].text == "[watch] Look at my screen."
            assert texts == [("assistant", "psst"), ("user", "[screenshot] Look at my screen."),
                             ("assistant", "nice screen")]

            # an error for our request ends the spinner and is shown
            await pilot.press("y", "o", "enter")
            await _until(lambda: len(link.sent) == 2)
            await link.queue.put({"type": "error", "error": "busy", "request_id": link.sent[1]["request_id"]})
            await _until(lambda: not app.is_streaming)
            assert app.transcript[-1].kind == "error" and "still answering" in app.transcript[-1].text

            session.electron.closed.set()
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert not app.orb_open and app._orb_link is None  # noqa: SLF001


async def test_history_actions_blocked_while_orb_open(tmp_path: Path) -> None:
    session = FakeOrbSession(link=FakeLink())
    app = _app(tmp_path, session)
    with patch("ui.chat.today_ok_count", return_value=0):
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.press("f6")
            await asyncio.wait_for(session.entered.wait(), 2)
            chat_before = app.chat_id
            await pilot.press("ctrl+n", "f1", "f4")
            await pilot.pause()
            assert app.screen is app.screen_stack[0]  # no modal opened
            assert app.chat_id == chat_before
            session.electron.closed.set()
            await app.workers.wait_for_complete()


async def test_missing_link_is_reported_and_nothing_sent_locally(tmp_path: Path) -> None:
    session = FakeOrbSession(link=None)
    session.link_error = "ConnectionRefusedError"
    provider = FakeProvider(chunk_delay_seconds=0.0)
    cfg = AppConfig(paths=PathsSection(requests_log=str(tmp_path / "requests.jsonl")))
    app = ChatApp(provider=provider, config=cfg, orb_session_factory=lambda: session)
    with patch("ui.chat.today_ok_count", return_value=0), \
            patch.object(provider, "stream_chat", side_effect=AssertionError("local model called")):
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.press("f6")
            await asyncio.wait_for(session.entered.wait(), 2)
            await _until(lambda: any(e.kind == "error" for e in app.transcript))
            assert "ConnectionRefusedError" in app.transcript[-1].text
            await pilot.press("h", "i", "enter")
            await pilot.pause()
            assert app.query_one("#chat-input", PasteInput).value == "hi"  # kept, not sent
            assert not any(e.kind == "user" for e in app.transcript)
            session.electron.closed.set()
            await app.workers.wait_for_complete()


async def test_pending_request_cleared_when_orb_closes(tmp_path: Path) -> None:
    link = FakeLink()
    session = FakeOrbSession(link=link)
    app = _app(tmp_path, session)
    with patch("ui.chat.today_ok_count", return_value=0):
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.press("f6")
            await asyncio.wait_for(session.entered.wait(), 2)
            await pilot.pause()
            await pilot.press("h", "i", "enter")
            await _until(lambda: link.sent)
            session.electron.closed.set()  # orb closed before it answered
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert not app.is_streaming and app._orb_pending is None  # noqa: SLF001
            assert app.transcript[-1].kind == "error" and "closed before replying" in app.transcript[-1].text
            assert app.messages == []  # the unanswered user turn is dropped


# ---------------------------------------------- end-to-end over a real WebSocket


class ServerOrbSession:
    """OrbSession stand-in that runs a real in-process CompanionService (FakeBrain, no model/TTS
    calls, no Electron) and opens the terminal link with the real open_orb_link."""

    def __init__(self, brain: Any) -> None:
        from core.orb_fakes import FakeTTS
        from core.companion_service import CompanionService

        self.server = CompanionService(AppConfig(), brain, FakeTTS())
        self.electron = FakeElectron()
        self.entered = asyncio.Event()
        self.link: Any | None = None
        self.link_error: str | None = None
        self.port = 0

    async def __aenter__(self) -> FakeElectron:
        from core.orb_launcher import open_orb_link

        self.port = await self.server.start(port=0, background=False)
        self.link = await open_orb_link(self.port, self.server.token)
        self.entered.set()
        return self.electron

    async def __aexit__(self, *exc: object) -> None:
        if self.link is not None:
            await self.link.close()
        self.link = None
        await self.server.stop()


async def test_terminal_send_round_trip_through_real_orb_server(tmp_path: Path) -> None:
    import aiohttp

    from core.history import ChatHistory
    from core.orb_fakes import FakeBrain

    history = ChatHistory(tmp_path / "history")
    brain = FakeBrain()
    session = ServerOrbSession(brain)
    provider = FakeProvider(chunk_delay_seconds=0.0)
    cfg = AppConfig(paths=PathsSection(requests_log=str(tmp_path / "requests.jsonl")))
    app = ChatApp(provider=provider, config=cfg, history=history, orb_session_factory=lambda: session)
    with patch("ui.chat.today_ok_count", return_value=0), \
            patch.object(provider, "stream_chat", side_effect=AssertionError("local model called")):
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.press("f6")
            await asyncio.wait_for(session.entered.wait(), 5)
            chat_id = app.chat_id
            async with aiohttp.ClientSession() as http:
                # the "orb renderer": a second client that must also receive the reply
                async with http.ws_connect(f"http://127.0.0.1:{session.port}/ws",
                                           params={"token": session.server.token}) as orb:
                    await pilot.press("h", "e", "y", "enter")
                    to_orb = await orb.receive_json(timeout=5)
                    assert to_orb["type"] == "reply" and to_orb["reply"] == "you said: hey"
                    await _until(lambda: app.transcript[-1].text == "you said: hey")
                    assert not app.is_streaming
                    assert brain.calls == [("chat", "hey", None)]

                    # the orb server (single writer) stores the turn in the terminal's chat
                    history.append(chat_id, "user", "hey")
                    history.append(chat_id, "assistant", "you said: hey (from disk)")

                    async with http.post(f"http://127.0.0.1:{session.port}/proactive/test",
                                         params={"token": session.server.token}) as r:
                        assert r.status == 200
                    await _until(lambda: app.transcript[-1].text == "psst, still there?")

            session.electron.closed.set()
            await app.workers.wait_for_complete()
            await pilot.pause()
            # back on the local path: the chat is reloaded from disk (server's writes)
            assert not app.orb_open
            assert [m["content"] for m in app.messages] == ["hey", "you said: hey (from disk)"]
            assert app.transcript[-1].text == "you said: hey (from disk)"
