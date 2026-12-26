"""Neuro in the notification area: the companion service and the Discord bot, without a window.

Double-click it, or ``neuro-tray.cmd``. A service or bot that is already running is used as it is, and only
what the tray started is stopped by "Quit Neuro". There is no terminal chat; ``neuro.cmd`` can be
opened next to it and uses the same service. Log: ``logs/tray.log``.
"""

from __future__ import annotations

from collections.abc import Callable
from http.client import HTTPException
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
import threading
from typing import Any
import urllib.request
import webbrowser

from core.config import AppConfig, load_config
from core.process_control import BOT_LOCK_NAME, claim_single_instance, live_pid, send_ctrl_break
from core.service_link import read_service_file, service_file
from discord_bot.config import DiscordConfig, load_discord_config
from launcher import BOT_PYTHON, ROOT, Background, default_service_command, stop_all, wait_for_service

log = logging.getLogger("neuro_tray")

TITLE = "Neuro"
INSTANCE_NAME = "neuro-chat-tray"
HEALTH_TIMEOUT_S = 1.0
STATUS_TIMEOUT_S = 5.0
WATCH_INTERVAL_S = 2.0
ICON_SIZE = 64
LOCK_SLACK_S = 60.0  # the clock may be set while Windows starts
SERVICE, BOT = "service", "bot"
NAMES = {SERVICE: "The companion service", BOT: "The Discord bot"}
BOT_COMMAND = (str(BOT_PYTHON), "-m", "discord_bot.bot")
LOGS = {SERVICE: "service.log", BOT: "discord_bot.log"}

_http = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never through a proxy: it is this PC


class Hidden(Background):
    """A process with a hidden console of its own: the tray has none to share."""

    started_by = "neuro_tray.pyw"
    creationflags = Background.creationflags | getattr(subprocess, "CREATE_NO_WINDOW", 0)

    def _interrupt(self) -> None:
        send_ctrl_break(self.proc.pid)


def get_json(url: str, timeout_s: float, token: str | None = None) -> Any | None:
    """The answer to a GET, or None if there is no usable one."""
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"} if token else {})
    try:
        with _http.open(request, timeout=timeout_s) as response:
            return json.load(response)
    except (OSError, HTTPException, ValueError):  # refused, timed out, not a 200, not JSON
        return None


def created_at(pid: int) -> float | None:
    """When the process was created, in seconds like ``time.time()``. None if Windows does not say."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.GetProcessTimes.argtypes = (wintypes.HANDLE, *[ctypes.POINTER(wintypes.FILETIME)] * 4)
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        created, *others = (wintypes.FILETIME() for _ in range(4))
        if not kernel32.GetProcessTimes(handle, ctypes.byref(created), *map(ctypes.byref, others)):
            return None
    finally:
        kernel32.CloseHandle(handle)
    ticks = created.dwHighDateTime << 32 | created.dwLowDateTime  # 100 ns each, since 1601
    return ticks / 10_000_000 - 11_644_473_600


def bot_runs(lock: Path) -> bool:
    """Whether the bot that wrote ``lock`` still runs. A process that is younger than the file only got the same pid."""
    pid = live_pid(lock)
    if pid is None:
        return False
    created = created_at(pid)
    try:
        return created is None or created <= lock.stat().st_mtime + LOCK_SLACK_S
    except OSError:  # it has just ended
        return False


def discord_url(discord: DiscordConfig) -> str | None:
    """The main channel, or None if its ids are not in config.toml."""
    if discord.guild_id <= 0 or discord.chat_channel_id <= 0:
        return None
    return f"https://discord.com/channels/{discord.guild_id}/{discord.chat_channel_id}"


def popup(text: str) -> None:
    """A small message box. Blocks until it is closed."""
    import ctypes

    ctypes.windll.user32.MessageBoxW(None, text, TITLE, 0x40 | 0x10000)  # information, in the foreground


class Tray:
    def __init__(self, config: AppConfig, discord: DiscordConfig) -> None:
        self.config, self.discord = config, discord
        self.icon: Any | None = None
        self.started_by_tray: dict[str, Background] = {}
        self._lock = threading.Lock()  # held while processes are started or stopped
        self._quitting = threading.Event()

    # ------------------------------------------------------------ processes

    def service_is_up(self) -> bool:
        service = self.config.service
        health = get_json(f"http://{service.host}:{service.port}/health", HEALTH_TIMEOUT_S)
        return isinstance(health, dict) and health.get("ok") is True

    def bot_is_up(self) -> bool:
        return bot_runs(Path(self.config.paths.memory_dir) / BOT_LOCK_NAME)

    def _spawn(self, name: str) -> Background | None:
        """Call with the lock held. None (and the user is told) if it cannot be started."""
        if self._quitting.is_set():
            return None
        if name == BOT and not Path(BOT_COMMAND[0]).exists():
            self.problem("The Discord bot is not set up. See discord_bot/README.md")
            return None
        command = default_service_command() if name == SERVICE else BOT_COMMAND
        try:
            process = Hidden(NAMES[name], command, ROOT / self.config.paths.logs_dir / LOGS[name])
        except OSError as exc:
            self.problem(f"{NAMES[name]} could not be started ({type(exc).__name__}).")
            return None
        log.info("started the %s", name)
        self.started_by_tray[name] = process
        return process

    def start(self) -> None:
        """Start what is not running yet."""
        if self.service_is_up():
            log.info("using the service that is already running")
        else:
            with self._lock:
                service = self._spawn(SERVICE)
            if service is None:
                return
            if not wait_for_service(self.config, service):  # the bot cannot start without it
                if not self._quitting.is_set():
                    self.problem(f"{NAMES[SERVICE]} did not start. See {service.log_path}")
                return
        with self._lock:
            if self.bot_is_up():
                log.info("using the bot that is already running")
            else:
                self._spawn(BOT)

    def check(self) -> None:
        """Say so, once, if something the tray started has ended with an error."""
        with self._lock:
            for name, process in list(self.started_by_tray.items()):
                if not process.running:
                    del self.started_by_tray[name]
                    log.info("the %s has ended", name)
                    if process.problem:
                        self.problem(process.problem)

    def restart_bot(self) -> None:
        with self._lock:
            ours = self.started_by_tray.pop(BOT, None)
            if ours is not None:
                stop_all([ours])
            if self.bot_is_up():  # stopping it could end somebody's neuro.cmd session
                self.problem("The bot was not started by the tray. Restart it where it was started.")
            else:
                self._spawn(BOT)

    def quit(self) -> None:
        """Stop what the tray started, and nothing else."""
        self._quitting.set()
        with self._lock:
            stop_all(list(self.started_by_tray.values()))
            self.started_by_tray.clear()
        log.info("quit")
        if self.icon is not None:
            self.icon.stop()

    # ----------------------------------------------------------------- menu

    def problem(self, text: str) -> None:
        """A notification, and a line in the log."""
        log.error("%s", text)
        if self.icon is not None:
            self.icon.notify(text[:255], TITLE)  # Windows cuts a notification off there

    def open_discord(self) -> None:
        url = discord_url(self.discord)
        if url is None:
            self.problem("Set guild_id and chat_channel_id under [discord] in config.toml.")
        else:
            webbrowser.open(url)

    def open_brain(self) -> None:
        """The memory dashboard, in the browser. Its token changes with every start of the service."""
        if not self.config.brain_ui.enabled:
            self.problem("The dashboard is off: set enabled = true under [brain_ui] in config.toml.")
            return
        info = read_service_file(service_file(self.config), self.config.service.host) if self.service_is_up() else None
        if info is None:
            self.problem("The companion service is not running.")
        else:
            webbrowser.open(f"{info.base_url}/brain?token={info.token}")

    def status_text(self) -> str:
        service_up = self.service_is_up()
        lines = [
            f"Service: {'running' if service_up else 'not running'}",
            f"Discord bot: {'running' if self.bot_is_up() else 'not running'}",
        ]
        info = read_service_file(service_file(self.config), self.config.service.host) if service_up else None
        status = get_json(f"{info.base_url}/status", STATUS_TIMEOUT_S, info.token) if info is not None else None
        if isinstance(status, dict):
            lines.append(f"Requests today: {status.get('ok_count', '?')} / {status.get('daily_limit', '?')}")
        return "\n".join(lines)

    def _in_background(self, action: Callable[[], None]) -> Callable[[Any, Any], None]:
        """A menu callback that does not freeze the menu."""

        def run() -> None:
            try:
                action()
            except Exception as exc:  # noqa: BLE001 - there is no console to print it to
                log.exception("a menu command failed")
                self.problem(f"That didn't work ({type(exc).__name__}). See logs/tray.log")

        return lambda _icon, _item: threading.Thread(target=run, daemon=True).start()

    def _setup(self, icon: Any) -> None:
        """Runs in a thread of its own once the icon is there."""
        icon.visible = True
        try:
            self.start()
            while not self._quitting.wait(WATCH_INTERVAL_S):
                self.check()
        except Exception as exc:  # noqa: BLE001 - pystray would drop it
            log.exception("the tray failed")
            self.problem(f"Neuro failed ({type(exc).__name__}). See logs/tray.log")

    def run(self) -> None:
        """Show the icon until "Quit Neuro"."""
        import pystray

        entries = (
            ("Open Discord", self.open_discord),
            ("Open Brain", self.open_brain),
            ("Status", lambda: popup(self.status_text())),
            ("Restart Bot", self.restart_bot),
            ("Quit Neuro", self.quit),
        )
        menu = pystray.Menu(*(pystray.MenuItem(label, self._in_background(action)) for label, action in entries))
        self.icon = pystray.Icon("neuro", icon_image(), TITLE, menu)
        self.icon.run(setup=self._setup)


def icon_image() -> Any:
    """Neuro: a matte black ball with two white eyes."""
    from PIL import Image, ImageDraw

    image = Image.new("RGBA", (ICON_SIZE, ICON_SIZE), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.ellipse((1, 1, 62, 62), fill=(18, 18, 20, 255), outline=(90, 90, 96, 255), width=2)  # seen on a dark taskbar
    for left in (17, 37):
        draw.ellipse((left, 22, left + 10, 42), fill=(255, 255, 255, 255))
    return image


def main() -> int:
    os.chdir(ROOT)  # config, memory and log paths are relative to it
    claim = claim_single_instance(INSTANCE_NAME)  # held until the process ends
    if claim is None:
        return 0  # its icon is already there
    try:
        config = load_config()
        logs = ROOT / config.paths.logs_dir
        logs.mkdir(parents=True, exist_ok=True)
        logging.basicConfig(
            filename=logs / "tray.log", encoding="utf-8", level=logging.INFO,
            format="[%(asctime)s] [%(levelname)s] %(message)s",
        )
        Tray(config, load_discord_config()).run()
    except Exception as exc:  # noqa: BLE001 - nobody would ever see a traceback
        log.exception("the tray could not start")
        popup(f"Neuro could not start: {type(exc).__name__}: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
