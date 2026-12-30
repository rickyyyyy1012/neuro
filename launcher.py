"""Everything at once: the terminal chat, with the companion service and the Discord bot behind it.

``neuro.cmd`` runs this. The two background processes have no window (their output goes to
``logs/service.log`` and ``logs/discord_bot.log``) and are stopped when the terminal chat ends. A
service or bot that was already running is used as it is, and left running.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from http.client import HTTPException
import json
import logging
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from typing import Any, BinaryIO
import urllib.request

from core.config import DEFAULT_CONFIG_PATH, AppConfig, load_config, not_toml
from core.process_control import console_python
from core.service_link import HEALTH_TIMEOUT_S, find_service, service_file

ROOT = Path(__file__).resolve().parent
SERVICE_PYTHON = ROOT / "service" / ".venv" / "Scripts" / "python.exe"  # 3.12, for fastembed: see service/setup.ps1
BOT_PYTHON = ROOT / "discord_bot" / ".venv" / "Scripts" / "python.exe"
SERVICE_START_TIMEOUT_S = 60.0
STOP_TIMEOUT_S = 10.0
CLOSING_TIMEOUT_S = 12.0  # a service that closes lets a turn end first, and its launcher ends it after STOP_TIMEOUT_S
POLL_S = 0.2
MAX_LOG_BYTES = 1024 * 1024  # a log larger than this is put aside, see open_log

log = logging.getLogger("launcher")
_http = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never through a proxy: it is this PC


def default_service_command() -> tuple[str, ...]:
    """How to start the companion service: in its own environment, or in ours if that is not set up."""
    python = str(SERVICE_PYTHON)
    if not SERVICE_PYTHON.exists():
        python = console_python()
        log.warning(
            "service venv missing — run service\\setup.ps1; falling back to %s (fastembed unavailable on 3.15)", python
        )
    return (python, "-m", "core.companion_service")


def open_log(path: Path) -> BinaryIO:
    """The file to append to. One that is too long becomes ``<name>.old.log`` first: the reason of a crash may be in it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    old = path.with_name(f"{path.stem}.old{path.suffix}")
    moved = False
    try:
        if path.exists() and path.stat().st_size > MAX_LOG_BYTES:
            path.replace(old)
            moved = True
    except OSError:  # another process still writes to it: go on in the same file
        pass
    file = path.open("ab")
    if moved:
        file.write(f"--- what was here before is in {old.name}\n".encode())
    return file


class Background:
    """One hidden process. It shares our console, so closing the window stops it too."""

    started_by = "launcher.py"
    creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

    def __init__(self, name: str, command: Sequence[str], log_path: Path) -> None:
        self.name, self.log_path = name, log_path
        with open_log(log_path) as log:
            log.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} started by {self.started_by}\n".encode())
            log.flush()
            # stdout is dropped: the service prints its access token there.
            self.proc = subprocess.Popen(
                command, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=log,
                creationflags=self.creationflags, env={**os.environ, "PYTHONIOENCODING": "utf-8"},  # else Windows' code page
            )

    @property
    def running(self) -> bool:
        return self.proc.poll() is None

    @property
    def problem(self) -> str | None:
        """What to tell the user if it ended by itself with an error."""
        code = self.proc.poll()
        return f"{self.name} stopped (exit code {code}). See {self.log_path}" if code else None

    def _interrupt(self) -> None:
        self.proc.send_signal(getattr(signal, "CTRL_BREAK_EVENT", signal.SIGTERM))

    def ask_to_stop(self) -> None:
        if self.running:
            try:
                self._interrupt()
            except OSError:  # no console to send it through
                self.proc.terminate()


def stop_all(processes: Sequence[Background], timeout_s: float = STOP_TIMEOUT_S) -> None:
    """Ask every process to stop, then end those that have not done so in time."""
    for process in processes:
        process.ask_to_stop()
    deadline = time.monotonic() + timeout_s
    for process in processes:
        try:
            process.proc.wait(max(0.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            process.proc.kill()
            process.proc.wait()


def get_json(url: str, timeout_s: float, token: str | None = None) -> Any | None:
    """The answer to a GET, or None if there is no usable one."""
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"} if token else {})
    try:
        with _http.open(request, timeout=timeout_s) as response:
            return json.load(response)
    except (OSError, HTTPException, ValueError):  # refused, timed out, not a 200, not JSON
        return None


def service_answers(config: AppConfig) -> bool:
    """Whether something answers on the service's port as the service does. It may be closing."""
    health = get_json(f"http://{config.service.host}:{config.service.port}/health", HEALTH_TIMEOUT_S)
    return isinstance(health, dict) and health.get("ok") is True


def answers_and_stays(config: AppConfig, answers: Callable[[], bool], given_up: Callable[[], bool] = lambda: False) -> bool:
    """Whether a service runs that is not just closing.

    One that closes takes its file away first, and still answers for some seconds. One that starts answers just before it writes the
    file. So with an answer but no file, wait until one of the two changes. If neither does, it runs, only with its file elsewhere.
    """
    deadline = time.monotonic() + CLOSING_TIMEOUT_S
    while running := answers():
        if service_file(config).exists() or time.monotonic() >= deadline or given_up():
            break
        time.sleep(POLL_S)
    return running


def wait_for_service(config: AppConfig, service: Background, timeout_s: float = SERVICE_START_TIMEOUT_S) -> bool:
    deadline = time.monotonic() + timeout_s
    while service.running and time.monotonic() < deadline:
        if asyncio.run(find_service(config)) is not None:
            return True
        time.sleep(POLL_S)
    return asyncio.run(find_service(config)) is not None  # another copy may have won the port


def run(
    config: AppConfig,
    chat: Callable[[], Any],
    *,
    service_command: Sequence[str] | None = None,  # None = default_service_command()
    bot_command: Sequence[str] = (str(BOT_PYTHON), "-m", "discord_bot.bot"),
) -> list[str]:
    """Start what is not running, run ``chat`` until it returns, stop what we started. Returns problems."""
    logs = ROOT / config.paths.logs_dir
    started: list[Background] = []
    problems: list[str] = []

    def start(name: str, command: Sequence[str], log_name: str) -> Background | None:
        try:
            started.append(Background(name, command, logs / log_name))
        except OSError as exc:  # the program or its log cannot be opened: the chat works without it
            problems.append(f"{name} could not be started ({type(exc).__name__}). Its log would be {logs / log_name}")
            return None
        return started[-1]

    try:
        ready = asyncio.run(find_service(config)) is not None
        if not ready:
            print("Starting Neuro...", flush=True)
            if answers_and_stays(config, lambda: service_answers(config)):
                ready = asyncio.run(find_service(config)) is not None  # it was just starting
                if not ready:
                    problems.append(f"Something answers on port {config.service.port} already, but Neuro cannot use it. Close it first.")
            elif service := start("The companion service", service_command or default_service_command(), "service.log"):
                ready = wait_for_service(config, service)
                if not ready and service.running:
                    problems.append(f"The companion service did not get ready in time. See {service.log_path}")
        if ready and Path(bot_command[0]).exists():
            # A second copy of the bot, or one that is disabled in config.toml, exits by itself.
            start("The Discord bot", bot_command, "discord_bot.log")
        elif ready:
            problems.append("The Discord bot is not set up. See discord_bot/README.md")
        try:
            chat()
        except SystemExit as exc:  # it did not open: ``app.main`` says why
            if not isinstance(exc.code, str):
                raise
            problems.append(exc.code)
    finally:
        problems += [process.problem for process in started if process.problem]
        if any(process.running for process in started):
            print("Closing Neuro...", flush=True)
        stop_all(started)
    return problems


def _chat() -> None:
    from app import main

    main()


def main() -> int:
    os.chdir(ROOT)  # config, memory and history paths are relative to it
    try:
        config = load_config()
    except ValueError as exc:
        sys.exit(not_toml(DEFAULT_CONFIG_PATH, exc))
    problems = run(config, _chat)
    if problems:
        print("\n".join(problems))
        input("Press Enter to close.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
