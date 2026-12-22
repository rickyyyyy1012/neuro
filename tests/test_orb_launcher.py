"""Offline tests for core.orb_launcher.OrbSession (subprocess spawning is mocked)."""

from __future__ import annotations

import asyncio
from pathlib import Path
import subprocess
import sys
from typing import Any

import pytest

from core.orb_launcher import OrbLaunchError, OrbSession, electron_binary, parse_ready_line

TOKEN = "tok_ABC-123"


class FakeProc:
    def __init__(self, stdout_lines: list[bytes] | None = None, stderr_lines: list[bytes] | None = None,
                 *, eof: bool = True, terminate_raises: bool = False, ignores_terminate: bool = False) -> None:
        self.stdout = asyncio.StreamReader()
        self.stderr = asyncio.StreamReader()
        for line in stdout_lines or []:
            self.stdout.feed_data(line)
        for line in stderr_lines or []:
            self.stderr.feed_data(line)
        if eof:
            self.stdout.feed_eof()
        self.stderr.feed_eof()
        self.returncode: int | None = None
        self.terminate_calls = 0
        self.kill_calls = 0
        self.terminate_raises = terminate_raises
        self.ignores_terminate = ignores_terminate
        self._done = asyncio.Event()

    def terminate(self) -> None:
        self.terminate_calls += 1
        if self.terminate_raises:
            raise ProcessLookupError
        if not self.ignores_terminate:
            self._finish(1)

    def kill(self) -> None:
        self.kill_calls += 1
        self._finish(-9)

    def _finish(self, code: int) -> None:
        if self.returncode is None:
            self.returncode = code
        self._done.set()
        if not self.stdout.at_eof():
            self.stdout.feed_eof()

    async def wait(self) -> int:
        await self._done.wait()
        return self.returncode  # type: ignore[return-value]


class Spawner:
    def __init__(self, *procs: FakeProc) -> None:
        self.procs = list(procs)
        self.calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    async def __call__(self, *args: Any, **kwargs: Any) -> FakeProc:
        self.calls.append((args, kwargs))
        return self.procs.pop(0)


def _session(tmp_path: Path, spawner: Spawner, **kw: Any) -> OrbSession:
    kw.setdefault("link_factory", None)  # no terminal WS link unless a test asks for one
    return OrbSession(project_root=tmp_path, spawn=spawner, electron_path=tmp_path / "electron.exe", **kw)


class FakeLink:
    def __init__(self, log: list[str]) -> None:
        self.log = log
        self.closed = False

    async def close(self) -> None:
        self.log.append("link closed")
        self.closed = True


def test_parse_ready_line() -> None:
    assert parse_ready_line(f"ORB_READY port=8765 token={TOKEN}\n") == (8765, TOKEN)
    assert parse_ready_line("orb server listening on ...") is None
    assert parse_ready_line("ORB_READY port=abc token=x") is None
    assert parse_ready_line("") is None


async def test_spawns_server_then_electron_and_stops_both(tmp_path: Path) -> None:
    server = FakeProc([b"orb server starting\n", f"ORB_READY port=8765 token={TOKEN}\n".encode()], eof=False)
    electron = FakeProc()
    spawner = Spawner(server, electron)

    async with _session(tmp_path, spawner) as handle:
        assert handle is electron
        session_port = spawner.calls  # inspected below

    (s_args, s_kw), (e_args, e_kw) = session_port
    assert s_args == (sys.executable, "-m", "core.companion_service", "--shutdown-on-last-client")
    assert s_kw["stdin"] == subprocess.DEVNULL  # never the terminal's own console input
    assert s_kw["stdout"] == subprocess.PIPE and s_kw["stderr"] == subprocess.PIPE
    assert s_kw["cwd"] == str(tmp_path)

    assert e_args == (str(tmp_path / "electron.exe"), ".")
    assert e_kw["cwd"] == str(tmp_path / "orb")
    assert e_kw["env"]["ORB_PORT"] == "8765" and e_kw["env"]["ORB_TOKEN"] == TOKEN
    assert e_kw["stdout"] == subprocess.DEVNULL and e_kw["stderr"] == subprocess.DEVNULL

    assert electron.terminate_calls == 1 and server.terminate_calls == 1


async def test_electron_already_exited_is_not_terminated(tmp_path: Path) -> None:
    server = FakeProc([f"ORB_READY port=1 token={TOKEN}\n".encode()], eof=False)
    electron = FakeProc()
    async with _session(tmp_path, Spawner(server, electron)) as handle:
        handle._finish(0)  # user popped back
        await handle.wait()
    assert electron.terminate_calls == 0 and server.terminate_calls == 1


async def test_ready_timeout_terminates_server_and_reports_stderr(tmp_path: Path) -> None:
    server = FakeProc([b"still booting\n"], [b"Traceback: port in use\n"], eof=False)
    spawner = Spawner(server)
    with pytest.raises(OrbLaunchError) as info:
        async with _session(tmp_path, spawner, ready_timeout=0.2):
            pytest.fail("should not enter")
    assert "ORB_READY" in str(info.value) and "port in use" in str(info.value)
    assert server.terminate_calls == 1
    assert len(spawner.calls) == 1  # electron never spawned


async def test_server_exits_before_ready(tmp_path: Path) -> None:
    server = FakeProc([b"boom\n"], [b"ImportError: aiohttp\n"])
    server.returncode = 1
    with pytest.raises(OrbLaunchError) as info:
        async with _session(tmp_path, Spawner(server)):
            pass
    assert "exited before ORB_READY" in str(info.value) and "ImportError" in str(info.value)


async def test_double_terminate_is_swallowed(tmp_path: Path) -> None:
    server = FakeProc([f"ORB_READY port=1 token={TOKEN}\n".encode()], eof=False, terminate_raises=True)
    electron = FakeProc(terminate_raises=True)
    session = _session(tmp_path, Spawner(server, electron))
    async with session:
        pass  # both terminate() calls raise ProcessLookupError
    await session.__aexit__(None, None, None)  # exiting twice is harmless
    assert electron.terminate_calls == 1 and server.terminate_calls == 1


async def test_kill_after_grace_period(tmp_path: Path) -> None:
    server = FakeProc([f"ORB_READY port=1 token={TOKEN}\n".encode()], eof=False)
    electron = FakeProc(ignores_terminate=True)
    async with _session(tmp_path, Spawner(server, electron), stop_grace=0.1):
        pass
    assert electron.terminate_calls == 1 and electron.kill_calls == 1


async def test_electron_spawn_failure_stops_server(tmp_path: Path) -> None:
    server = FakeProc([f"ORB_READY port=1 token={TOKEN}\n".encode()], eof=False)

    async def spawner(*args: Any, **kwargs: Any) -> FakeProc:
        if args[1] == "-m":
            return server
        raise FileNotFoundError("electron.exe")

    with pytest.raises(OrbLaunchError, match="could not start Electron"):
        async with OrbSession(project_root=tmp_path, spawn=spawner, electron_path=tmp_path / "x.exe", link_factory=None):
            pass
    assert server.terminate_calls == 1


async def test_cancellation_still_cleans_up(tmp_path: Path) -> None:
    """Ctrl+Q cancels the task awaiting the orb; __aexit__ must still stop both processes."""
    server = FakeProc([f"ORB_READY port=1 token={TOKEN}\n".encode()], eof=False)
    electron = FakeProc()

    async def run() -> None:
        async with _session(tmp_path, Spawner(server, electron)) as handle:
            await handle.wait()

    task = asyncio.create_task(run())
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert electron.terminate_calls == 1 and server.terminate_calls == 1


def test_electron_binary_resolution(tmp_path: Path) -> None:
    with pytest.raises(OrbLaunchError, match="npm install"):
        electron_binary(tmp_path)
    dist = tmp_path / "node_modules" / "electron" / "dist"
    dist.mkdir(parents=True)
    (dist / "electron.exe").write_bytes(b"")
    (tmp_path / "node_modules" / "electron" / "path.txt").write_text("electron.exe")
    assert electron_binary(tmp_path) == dist / "electron.exe"


def test_real_orb_install_resolves_to_exe_on_windows() -> None:
    root = Path(__file__).resolve().parents[1] / "orb"
    if sys.platform != "win32" or not (root / "node_modules").exists():
        pytest.skip("needs orb/node_modules on Windows")
    assert electron_binary(root).name == "electron.exe"


async def test_attach_starts_only_electron_and_leaves_the_service_alone(tmp_path: Path) -> None:
    """F6 while the always-on service runs: no second server, no second terminal link."""
    electron = FakeProc()
    spawner = Spawner(electron)

    async def factory(port: int, token: str) -> Any:
        raise AssertionError("the terminal is already linked")

    session = _session(tmp_path, spawner, attach=(9001, TOKEN), link_factory=factory)
    async with session as handle:
        assert handle is electron and session.server is None and session.link is None
    (args, kw), = spawner.calls
    assert args == (str(tmp_path / "electron.exe"), ".")
    assert kw["env"]["ORB_PORT"] == "9001" and kw["env"]["ORB_TOKEN"] == TOKEN
    assert electron.terminate_calls == 1


# ------------------------------------------------- Phase 5: terminal WS link


async def test_link_opened_on_enter_and_closed_first_on_exit(tmp_path: Path) -> None:
    server = FakeProc([f"ORB_READY port=8765 token={TOKEN}\n".encode()], eof=False)
    electron = FakeProc()
    log: list[str] = []
    opened: list[tuple[int, str]] = []

    async def factory(port: int, token: str) -> FakeLink:
        opened.append((port, token))
        return FakeLink(log)

    session = _session(tmp_path, Spawner(server, electron), link_factory=factory)
    orig_stop = session._stop  # noqa: SLF001

    async def stop(proc: Any) -> None:
        if proc is not None:
            log.append("stop electron" if proc is electron else "stop server")
        await orig_stop(proc)

    session._stop = stop  # type: ignore[method-assign]  # noqa: SLF001
    async with session:
        link = session.link
        assert isinstance(link, FakeLink) and not link.closed
        assert opened == [(8765, TOKEN)]  # opened after Electron, with the server's token
        assert session.link_error is None
    assert link.closed and session.link is None
    assert log == ["link closed", "stop electron", "stop server"]


async def test_link_failure_is_soft(tmp_path: Path) -> None:
    server = FakeProc([f"ORB_READY port=1 token={TOKEN}\n".encode()], eof=False)
    electron = FakeProc()

    async def factory(port: int, token: str) -> Any:
        raise ConnectionRefusedError("nope")

    session = _session(tmp_path, Spawner(server, electron), link_factory=factory)
    async with session as handle:
        assert handle is electron  # the orb still runs
        assert session.link is None and session.link_error == "ConnectionRefusedError"
    assert electron.terminate_calls == 1 and server.terminate_calls == 1


async def test_real_link_against_orb_server() -> None:
    """open_orb_link talks to a real (in-process, fake-brain) orb server over 127.0.0.1."""
    from core.config import AppConfig
    from core.orb_fakes import FakeBrain, FakeTTS
    from core.orb_launcher import open_orb_link
    from core.companion_service import CompanionService

    srv = CompanionService(AppConfig(), FakeBrain(), FakeTTS())
    port = await srv.start(port=0, background=False)
    try:
        link = await open_orb_link(port, srv.token)
        try:
            assert await link.send_chat("hello", chat_id=None, request_id="r1")
            events = link.events()
            ev = await asyncio.wait_for(events.__anext__(), 5)
            assert ev["type"] == "reply" and ev["reply"] == "you said: hello"
            assert ev["request_id"] == "r1" and ev["user_text"] == "hello"
        finally:
            await link.close()
        assert link.closed
        assert not await link.send_chat("late", chat_id=None, request_id="r2")
    finally:
        await srv.stop()
