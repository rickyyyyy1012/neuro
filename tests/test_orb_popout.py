"""F6 pop-out: the terminal pauses while a (mocked) OrbSession runs, then resumes."""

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

    def __init__(self, fail: str | None = None) -> None:
        self.fail = fail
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


async def test_f6_pauses_terminal_and_resumes_on_orb_close(tmp_path: Path) -> None:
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
            assert app.orb_open and chat_input.disabled and banner.display
            assert "close the orb to return" in str(banner.render())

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


async def test_typing_blocked_while_orb_open(tmp_path: Path) -> None:
    session = FakeOrbSession()
    app = _app(tmp_path, session)
    with patch("ui.chat.today_ok_count", return_value=0):
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.press("f6")
            await asyncio.wait_for(session.entered.wait(), 2)
            await pilot.press("h", "i", "enter")
            await pilot.pause()
            assert app.query_one("#chat-input", PasteInput).value == ""
            assert not any(e.kind == "user" for e in app.transcript)
            session.electron.closed.set()
            await app.workers.wait_for_complete()
