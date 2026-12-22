"""Terminal -> orb launcher: start the companion service if needed, then Electron.

If the always-on service is already running, ``OrbSession(attach=(port, token))`` only starts
Electron against it: no second server, no second link, and closing the orb leaves the service
alone. Otherwise the session spawns its own server, waits for ORB_READY, and stops it on exit.

Usage::

    async with OrbSession() as electron:
        await electron.wait()          # returns when the orb pops back / quits
    # leaving the block stops Electron (if still up) and the server

Electron binary: on Windows ``orb/node_modules/.bin/electron.cmd`` can be run with
``create_subprocess_exec`` (no shell), but it is a ``cmd.exe -> node cli.js -> electron.exe``
chain, so terminating it would orphan the real window. The launcher therefore runs the
binary that ``node_modules/electron/path.txt`` names (``dist/electron.exe``) directly; its
PID is the app itself, so ``terminate()`` really closes the orb.

Phase 5 (unified chat): once Electron is up, the session also opens a second WebSocket to
the orb server (``/ws?client=terminal``), exposed as ``session.link`` (an ``OrbLink``). While
the orb is open the terminal sends its chats over that link instead of calling the model
itself, so the server stays the only writer of brain/history/memory. The link is closed
first on exit, before Electron and the server are stopped. If it cannot be opened the orb
still runs; ``session.link`` is None and ``session.link_error`` says why.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ORB_DIR = PROJECT_ROOT / "orb"
READY_RE = re.compile(r"^ORB_READY port=(\d+) token=(\S+)\s*$")
READY_TIMEOUT_S = 10.0
STOP_GRACE_S = 3.0
STDERR_TAIL_LINES = 40
LINK_CONNECT_TIMEOUT_S = 5.0
LINK_MAX_MSG_BYTES = 16 * 1024 * 1024

Spawn = Callable[..., Awaitable[Any]]


class OrbLaunchError(RuntimeError):
    """The orb server or Electron could not be started."""


def parse_ready_line(line: str) -> tuple[int, str] | None:
    """``"ORB_READY port=8765 token=abc"`` -> ``(8765, "abc")``; anything else -> None."""
    match = READY_RE.match(line.strip())
    if not match:
        return None
    return int(match.group(1)), match.group(2)


def electron_binary(orb_dir: Path = ORB_DIR) -> Path:
    """The real Electron executable installed in ``orb/node_modules``."""
    pkg = orb_dir / "node_modules" / "electron"
    try:
        rel = (pkg / "path.txt").read_text(encoding="utf-8").strip()
    except OSError:
        rel = ""
    if rel:
        candidate = pkg / "dist" / rel
        if candidate.exists():
            return candidate
    shim = orb_dir / "node_modules" / ".bin" / ("electron.cmd" if sys.platform == "win32" else "electron")
    if shim.exists():
        return shim
    raise OrbLaunchError(f"Electron is not installed. Run:  cd {orb_dir}  then  npm install")


class OrbLink:
    """The terminal's WebSocket to the orb server (aiohttp client).

    ``send_chat`` posts ``{"type": "chat", "text", "chat_id", "request_id"}``;
    ``set_active_chat`` posts ``{"type": "active_chat", "chat_id"}`` (voice turns go there); ``events()``
    yields every JSON object the server sends (replies to any client, proactive turns, ...)
    and ends when the socket closes.
    """

    def __init__(self, http: Any, ws: Any) -> None:
        self._http = http
        self._ws = ws

    @property
    def closed(self) -> bool:
        return bool(self._ws.closed)

    async def send_chat(self, text: str, *, chat_id: str | None, request_id: str) -> bool:
        if self._ws.closed:
            return False
        payload: dict[str, Any] = {"type": "chat", "text": text, "request_id": request_id}
        if chat_id:
            payload["chat_id"] = chat_id
        try:
            await self._ws.send_json(payload)
        except (ConnectionError, RuntimeError):
            return False
        return True

    async def set_active_chat(self, chat_id: str | None) -> bool:
        """Tell the server which chat spoken (STT) turns go to."""
        if self._ws.closed:
            return False
        try:
            await self._ws.send_json({"type": "active_chat", "chat_id": chat_id})
        except (ConnectionError, RuntimeError):
            return False
        return True

    async def events(self) -> AsyncIterator[dict[str, Any]]:
        from aiohttp import WSMsgType

        async for msg in self._ws:
            if msg.type != WSMsgType.TEXT:
                continue
            try:
                data = msg.json()
            except ValueError:
                continue
            if isinstance(data, dict):
                yield data

    async def close(self) -> None:
        try:
            await self._ws.close()
        finally:
            await self._http.close()


def link_url(port: int, token: str) -> str:
    return f"ws://127.0.0.1:{port}/ws?client=terminal&token={token}"


async def open_orb_link(port: int, token: str) -> OrbLink:
    """Connect the terminal's WebSocket to a running orb server."""
    import aiohttp

    http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, connect=LINK_CONNECT_TIMEOUT_S))
    try:
        ws = await http.ws_connect(link_url(port, token), max_msg_size=LINK_MAX_MSG_BYTES, heartbeat=None)
    except BaseException:
        await http.close()
        raise
    return OrbLink(http, ws)


LinkFactory = Callable[[int, str], Awaitable[Any]]


class OrbSession:
    """Async context manager owning the orb server and Electron subprocesses."""

    def __init__(
        self,
        *,
        project_root: Path = PROJECT_ROOT,
        orb_dir: Path | None = None,
        ready_timeout: float = READY_TIMEOUT_S,
        stop_grace: float = STOP_GRACE_S,
        spawn: Spawn | None = None,
        electron_path: Path | None = None,
        electron_args: tuple[str, ...] = (),
        attach: tuple[int, str] | None = None,
        link_factory: LinkFactory | None = open_orb_link,
    ) -> None:
        self.project_root = Path(project_root)
        self.orb_dir = Path(orb_dir) if orb_dir is not None else self.project_root / "orb"
        self.ready_timeout = ready_timeout
        self.stop_grace = stop_grace
        self._spawn = spawn
        self._electron_path = electron_path
        self.electron_args = electron_args
        self._attach = attach  # (port, token) of a service that is already running
        self._link_factory = link_factory
        self.link: Any | None = None
        self.link_error: str | None = None
        self.server: Any | None = None
        self.electron: Any | None = None
        self.port: int | None = None
        self.token: str | None = None
        self._stderr_tail: deque[str] = deque(maxlen=STDERR_TAIL_LINES)
        self._drains: list[asyncio.Task[None]] = []

    def _spawn_fn(self) -> Spawn:
        return self._spawn or asyncio.create_subprocess_exec

    # ------------------------------------------------------------- startup

    async def __aenter__(self) -> Any:
        if self._attach is not None:
            self.port, self.token = self._attach
        else:
            await self._start_server()
        spawn = self._spawn_fn()
        env = dict(os.environ, ORB_PORT=str(self.port), ORB_TOKEN=self.token)
        try:
            binary = self._electron_path or electron_binary(self.orb_dir)
            # Electron output is discarded: it would scribble over the Textual screen.
            self.electron = await spawn(
                str(binary),
                ".",
                *self.electron_args,
                cwd=str(self.orb_dir),
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except (OSError, OrbLaunchError) as exc:
            await self._stop_all()
            raise OrbLaunchError(f"could not start Electron: {exc}") from None
        if self._attach is None:
            await self._open_link()
        return self.electron

    async def _start_server(self) -> None:
        # No parent watchdog: if this terminal dies hard, the server lives on until the orb is
        # closed too, then exits by itself (--shutdown-on-last-client).
        self.server = await self._spawn_fn()(
            sys.executable,
            "-m",
            "core.companion_service",
            "--shutdown-on-last-client",
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(self.project_root),
        )
        self._drains.append(asyncio.create_task(self._drain(self.server.stderr, self._stderr_tail)))
        try:
            self.port, self.token = await asyncio.wait_for(self._read_ready(), self.ready_timeout)
        except (asyncio.TimeoutError, OrbLaunchError) as exc:
            await self._stop_all()
            reason = "did not report ORB_READY in time" if isinstance(exc, asyncio.TimeoutError) else str(exc)
            raise OrbLaunchError(f"companion service {reason}.\n{self.stderr_text()}".rstrip()) from None
        # Keep reading stdout so the server never blocks on a full pipe.
        self._drains.append(asyncio.create_task(self._drain(self.server.stdout, None)))

    async def _open_link(self) -> None:
        """Unified chat: the terminal's own WebSocket to the server (fail-soft)."""
        if self._link_factory is None or self.port is None or self.token is None:
            return
        try:
            self.link = await asyncio.wait_for(
                self._link_factory(self.port, self.token), LINK_CONNECT_TIMEOUT_S
            )
        except Exception as exc:  # noqa: BLE001 - the orb itself still works without it
            self.link = None
            self.link_error = type(exc).__name__

    async def _read_ready(self) -> tuple[int, str]:
        assert self.server is not None
        while True:
            raw = await self.server.stdout.readline()
            if not raw:
                raise OrbLaunchError(f"exited before ORB_READY (code {self.server.returncode})")
            parsed = parse_ready_line(raw.decode("utf-8", "replace"))
            if parsed:
                return parsed

    @staticmethod
    async def _drain(stream: Any, sink: deque[str] | None) -> None:
        if stream is None:
            return
        try:
            while True:
                raw = await stream.readline()
                if not raw:
                    return
                if sink is not None:
                    sink.append(raw.decode("utf-8", "replace").rstrip())
        except (asyncio.CancelledError, OSError, ValueError):
            return

    def stderr_text(self) -> str:
        return "\n".join(self._stderr_tail)

    # ------------------------------------------------------------- cleanup

    async def __aexit__(self, *exc_info: object) -> None:
        await self._stop_all()

    async def _stop(self, proc: Any | None) -> None:
        if proc is None or proc.returncode is not None:
            return
        try:
            proc.terminate()
        except ProcessLookupError:
            return
        try:
            await asyncio.wait_for(proc.wait(), self.stop_grace)
        except asyncio.TimeoutError:
            try:
                proc.kill()
            except ProcessLookupError:
                return
            await proc.wait()

    async def _close_link(self) -> None:
        link, self.link = self.link, None
        if link is None:
            return
        try:
            await link.close()
        except Exception:  # noqa: BLE001 - never let a dead socket block shutdown
            pass

    async def _stop_all(self) -> None:
        await self._close_link()
        # Electron first (it is the user-facing window), then the server.
        electron, self.electron = self.electron, None
        server, self.server = self.server, None
        await self._stop(electron)
        await self._stop(server)
        drains, self._drains = self._drains, []
        if not drains:
            return
        # The pipes hit EOF once the server is gone; give the readers a moment to
        # collect the last stderr lines (they end up in OrbLaunchError), then cancel.
        _done, pending = await asyncio.wait(drains, timeout=0.5)
        for task in pending:
            task.cancel()
        await asyncio.gather(*drains, return_exceptions=True)
