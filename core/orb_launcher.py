"""Terminal -> orb launcher: start the orb server, wait for ORB_READY, start Electron.

Usage::

    async with OrbSession() as electron:
        await electron.wait()          # returns when the orb pops back / quits
    # leaving the block stops Electron (if still up) and the server

Electron binary: on Windows ``orb/node_modules/.bin/electron.cmd`` can be run with
``create_subprocess_exec`` (no shell), but it is a ``cmd.exe -> node cli.js -> electron.exe``
chain, so terminating it would orphan the real window. The launcher therefore runs the
binary that ``node_modules/electron/path.txt`` names (``dist/electron.exe``) directly; its
PID is the app itself, so ``terminate()`` really closes the orb.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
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
    ) -> None:
        self.project_root = Path(project_root)
        self.orb_dir = Path(orb_dir) if orb_dir is not None else self.project_root / "orb"
        self.ready_timeout = ready_timeout
        self.stop_grace = stop_grace
        self._spawn = spawn
        self._electron_path = electron_path
        self.electron_args = electron_args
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
        spawn = self._spawn_fn()
        # Watchdog: the server gets a stdin pipe we never write to. If this terminal dies hard,
        # the OS closes our end, the server sees EOF and exits (--parent-pipe); Electron then
        # loses its WebSocket and quits on its own (ws_client.js give-up timer).
        self.server = await spawn(
            sys.executable,
            "-m",
            "core.orb_server",
            "--parent-pipe",
            stdin=subprocess.PIPE,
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
            raise OrbLaunchError(f"orb server {reason}.\n{self.stderr_text()}".rstrip()) from None
        # Keep reading stdout so the server never blocks on a full pipe.
        self._drains.append(asyncio.create_task(self._drain(self.server.stdout, None)))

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
        return self.electron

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

    async def _stop_all(self) -> None:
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
