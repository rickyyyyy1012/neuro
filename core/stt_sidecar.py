"""Orb-server side of the local STT sidecar (``stt/stt_service.py``).

The sidecar runs in its own Python 3.12 venv (``[stt] python``); this module only spawns it,
reads its JSON-lines stdout, and writes ``PAUSE`` / ``RESUME`` / ``QUIT`` to its stdin. Its
stderr (mic device, ``RMS=`` levels, model/VAD errors) goes to ``logs/stt.log``, rewritten each
orb session, so a silent mic is diagnosable without the orb server's own (in-memory) stderr. If the venv or the script is missing,
or the sidecar dies, voice is disabled with a warning and the orb keeps working.

The sidecar exits on its own when its stdin closes, so it never outlives the orb server.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import json
from pathlib import Path
import sys
from typing import Any

from core.config import AppConfig

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "stt" / "stt_service.py"
STOP_TIMEOUT_S = 4.0
LOG_NAME = "stt.log"
EVENT_TYPES = ("ready", "speech_start", "speech_end", "transcript", "error")

OnEvent = Callable[[dict[str, Any]], Awaitable[None]]
Spawn = Callable[..., Awaitable[Any]]


def _warn(message: str) -> None:
    print(f"orb server: {message}", file=sys.stderr, flush=True)


def resolve_python(config: AppConfig, root: Path = REPO_ROOT) -> Path:
    path = Path(config.stt.python)
    return path if path.is_absolute() else root / path


def sidecar_command(config: AppConfig, *, root: Path = REPO_ROOT, script: Path = SCRIPT) -> list[str]:
    stt = config.stt
    return [
        str(resolve_python(config, root)),
        "-u",
        str(script),
        "--model",
        stt.model,
        "--language",
        stt.language,
        "--silence",
        str(stt.silence_timeout_s),
        "--device",
        stt.device_name,
        "--silero-sensitivity",
        str(stt.silero_sensitivity),
    ]


def parse_event(line: bytes | str) -> dict[str, Any] | None:
    """One stdout line -> a known event dict, else None (stray output is ignored)."""
    text = line.decode("utf-8", "replace") if isinstance(line, bytes) else line
    text = text.strip()
    if not text:
        return None
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("type") not in EVENT_TYPES:
        return None
    if data["type"] == "transcript":
        data["text"] = str(data.get("text") or "")
    return data


class SttSidecar:
    """Spawn/stop the sidecar and relay its events to ``on_event`` (an async callable).

    After the process exits for any reason other than ``stop()``, ``on_event`` gets
    ``{"type": "exited", "code": <int | None>}`` once.
    """

    def __init__(
        self,
        config: AppConfig,
        *,
        root: Path = REPO_ROOT,
        script: Path = SCRIPT,
        spawn: Spawn | None = None,
        stop_timeout_s: float = STOP_TIMEOUT_S,
        log_path: Path | None = None,
    ) -> None:
        self.config = config
        if log_path is None:
            logs = Path(config.paths.logs_dir)
            log_path = (logs if logs.is_absolute() else root / logs) / LOG_NAME
        self.log_path = log_path
        self._log_file: Any | None = None
        self.root = root
        self.script = script
        self._spawn = spawn or asyncio.create_subprocess_exec
        self.stop_timeout_s = stop_timeout_s
        self.proc: Any | None = None
        self.paused = False
        self.disabled_reason: str | None = None
        self._reader: asyncio.Task[None] | None = None
        self._on_event: OnEvent | None = None
        self._stopping = False

    def _note(self, message: str) -> None:
        """Warn on the server's stderr and in logs/stt.log."""
        _warn(message)
        try:
            if self._log_file is not None and not self._log_file.closed:
                self._log_file.write(f"orb server: {message}\n")
                self._log_file.flush()
            else:
                self.log_path.parent.mkdir(parents=True, exist_ok=True)
                with self.log_path.open("a", encoding="utf-8") as f:
                    f.write(f"orb server: {message}\n")
        except OSError:
            pass

    def _open_log(self) -> Any | None:
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            return self.log_path.open("w", encoding="utf-8")
        except OSError:
            return None

    def _close_log(self) -> None:
        log_file, self._log_file = self._log_file, None
        if log_file is not None:
            try:
                log_file.close()
            except OSError:
                pass

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.returncode is None and not self._stopping

    def unavailable_reason(self) -> str | None:
        if not self.config.stt.enabled:
            return "disabled in config ([stt] enabled = false)"
        python = resolve_python(self.config, self.root)
        if not python.exists():
            return f"no STT venv at {python} (run stt/setup.ps1)"
        if not self.script.exists():
            return f"sidecar script missing: {self.script}"
        return None

    async def start(self, on_event: OnEvent) -> bool:
        """Spawn the sidecar. Returns False (voice disabled, logged) if it cannot run."""
        self._on_event = on_event
        reason = self.unavailable_reason()
        if reason is not None:
            self.disabled_reason = reason
            self._note(f"STT disabled: {reason}; the orb works without voice")
            return False
        self._log_file = self._open_log()
        try:
            self.proc = await self._spawn(
                *sidecar_command(self.config, root=self.root, script=self.script),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=self._log_file,  # logs/stt.log (None if it cannot be opened: inherited)
                cwd=str(self.root),
            )
        except (OSError, ValueError) as exc:
            self.disabled_reason = f"spawn failed ({type(exc).__name__})"
            self._note(f"STT disabled: {self.disabled_reason}; the orb works without voice")
            self._close_log()
            self.proc = None
            return False
        self._stopping = False
        self._reader = asyncio.create_task(self._read_loop(self.proc))
        return True

    async def _read_loop(self, proc: Any) -> None:
        try:
            while True:
                line = await proc.stdout.readline()
                if not line:
                    break
                event = parse_event(line)
                if event is not None and self._on_event is not None:
                    try:
                        await self._on_event(event)
                    except Exception as exc:  # noqa: BLE001 - a handler bug must not kill voice
                        self._note(f"STT event handler failed ({type(exc).__name__})")
        except (OSError, ValueError, asyncio.IncompleteReadError):
            pass
        code = await proc.wait()
        if self._stopping:
            return
        self.disabled_reason = f"sidecar exited (code {code})"
        self._note(f"STT sidecar exited unexpectedly (code {code}); continuing without voice (see {self.log_path})")
        self._close_log()
        if self._on_event is not None:
            try:
                await self._on_event({"type": "exited", "code": code})
            except Exception:  # noqa: BLE001
                pass

    async def _send(self, command: str) -> bool:
        proc = self.proc
        if proc is None or proc.returncode is not None or proc.stdin is None:
            return False
        try:
            proc.stdin.write(f"{command}\n".encode())
            await proc.stdin.drain()
        except (OSError, ConnectionError, RuntimeError):
            return False
        return True

    async def pause(self) -> bool:
        self.paused = True
        return await self._send("PAUSE")

    async def resume(self) -> bool:
        self.paused = False
        return await self._send("RESUME")

    async def stop(self) -> None:
        """QUIT + close stdin, wait, then kill if it does not exit in time."""
        proc, self._stopping = self.proc, True
        if proc is not None and proc.returncode is None:
            await self._send("QUIT")
            try:
                if proc.stdin is not None:
                    proc.stdin.close()
            except (OSError, RuntimeError):
                pass
            try:
                await asyncio.wait_for(proc.wait(), self.stop_timeout_s)
            except asyncio.TimeoutError:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.wait()
        reader, self._reader = self._reader, None
        if reader is not None:
            try:
                await asyncio.wait_for(reader, 1.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                reader.cancel()
        self.proc = None
        self._close_log()
