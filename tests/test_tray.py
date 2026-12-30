"""Phase 9: the tray launcher, offline. Processes, HTTP, pystray and the bot's lock file are fakes."""

from __future__ import annotations

from collections.abc import Callable
import os
from pathlib import Path
import subprocess
import sys
import time
import types
from typing import Any

import pytest

if sys.platform != "win32":  # elsewhere Python does not import .pyw files
    pytest.skip("Windows only", allow_module_level=True)

import launcher
import neuro_tray
from core.config import AppConfig, PathsSection
from core.process_control import BOT_LOCK_NAME, console_python, live_pid, pid_file
from core.service_link import write_service_file
from discord_bot.config import DiscordConfig
from neuro_tray import BOT, SERVICE, Hidden, Tray, discord_url

HEALTH = "http://127.0.0.1:8765/health"


class FakeProc:
    def __init__(self, command: Any, kwargs: dict[str, Any]) -> None:
        self.command, self.kwargs, self.pid = command, kwargs, 4242
        self.code: int | None = None

    def poll(self) -> int | None:
        return self.code

    def wait(self, timeout: float | None = None) -> int:
        assert self.code is not None, "nobody asked it to stop"
        return self.code


class FakeIcon:
    def __init__(self) -> None:
        self.notes: list[str] = []
        self.stopped = self.visible = False

    def notify(self, text: str, _title: str) -> None:
        self.notes.append(text)

    def stop(self) -> None:
        self.stopped = True


class World:
    """What runs on this pretend PC."""

    def __init__(self) -> None:
        self.answers: dict[str, Any] = {}  # url -> JSON
        self.bot_alive = False
        self.procs: list[FakeProc] = []
        self.asked: list[tuple[str, float, str | None]] = []

    @property
    def started(self) -> list[str]:
        return [proc.command[-1] for proc in self.procs]


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> World:
    world = World()

    def popen(command: Any, **kwargs: Any) -> FakeProc:
        world.procs.append(FakeProc(command, kwargs))
        return world.procs[-1]

    def get_json(url: str, timeout_s: float, token: str | None = None) -> Any:
        world.asked.append((url, timeout_s, token))
        return world.answers.get(url)

    def interrupt(self: Hidden) -> None:
        self.proc.code = 0  # type: ignore[attr-defined]

    bot_python = tmp_path / "python.exe"
    bot_python.touch()
    monkeypatch.setattr(launcher.subprocess, "Popen", popen)
    monkeypatch.setattr(neuro_tray, "get_json", get_json)
    monkeypatch.setattr(launcher, "CLOSING_TIMEOUT_S", 0.0)  # what answers here is there to stay, but has no file
    monkeypatch.setattr(neuro_tray, "live_pid", lambda _path: 77 if world.bot_alive else None)
    monkeypatch.setattr(neuro_tray, "wait_for_service", lambda _config, service: service.running)
    monkeypatch.setattr(neuro_tray, "BOT_COMMAND", (str(bot_python), "-m", "discord_bot.bot"))
    monkeypatch.setattr(Hidden, "_interrupt", interrupt)
    return world


def _tray(tmp_path: Path, **discord: Any) -> tuple[Tray, FakeIcon]:
    config = AppConfig(paths=PathsSection(memory_dir=str(tmp_path / "memory"), logs_dir=str(tmp_path / "logs")))
    tray = Tray(config, DiscordConfig(**{"guild_id": 11, "chat_channel_id": 22, **discord}))
    tray.icon = icon = FakeIcon()
    return tray, icon


# --------------------------------------------------------------- processes


def test_a_fresh_start_runs_both_hidden(world: World, tmp_path: Path) -> None:
    tray, icon = _tray(tmp_path)
    tray.start()
    assert world.asked[0] == (HEALTH, 1.0, None)
    assert world.started == ["core.companion_service", "discord_bot.bot"] and icon.notes == []
    assert set(tray.started_by_tray) == {SERVICE, BOT}
    for proc in world.procs:
        assert proc.kwargs["creationflags"] & subprocess.CREATE_NO_WINDOW
        assert proc.kwargs["stdout"] == subprocess.DEVNULL  # the service prints its token there
    assert Path(world.procs[0].command[0]).name.lower() == "python.exe"  # not pythonw


@pytest.mark.parametrize("ready", [True, False])
def test_the_service_gets_its_own_python_if_there_is_one(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ready: bool
) -> None:
    python = tmp_path / "service" / "python.exe"
    if ready:
        python.parent.mkdir()
        python.touch()
    monkeypatch.setattr(launcher, "SERVICE_PYTHON", python)
    _tray(tmp_path)[0].start()
    assert world.procs[0].command[0] == str(python if ready else console_python())


def test_what_is_already_running_is_not_started_or_stopped(world: World, tmp_path: Path) -> None:
    world.answers[HEALTH], world.bot_alive = {"ok": True}, True
    tray, icon = _tray(tmp_path)
    tray.start()
    tray.quit()
    assert world.procs == [] and tray.started_by_tray == {} and icon.stopped


def test_quit_stops_only_what_the_tray_started(world: World, tmp_path: Path) -> None:
    world.answers[HEALTH] = {"ok": True}
    tray, icon = _tray(tmp_path)
    tray.start()
    assert world.started == ["discord_bot.bot"]
    tray.quit()
    assert world.procs[0].code == 0 and icon.stopped
    tray.restart_bot()  # clicked just before: nothing may start any more
    assert len(world.procs) == 1


def test_no_bot_without_a_service(world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(neuro_tray, "wait_for_service", lambda *_args: False)
    tray, icon = _tray(tmp_path)
    tray.start()
    assert world.started == ["core.companion_service"] and "service.log" in icon.notes[0]


def test_a_bot_that_cannot_be_started_is_reported(world: World, tmp_path: Path,
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    world.answers[HEALTH] = {"ok": True}
    tray, icon = _tray(tmp_path)
    monkeypatch.setattr(neuro_tray, "BOT_COMMAND", (str(tmp_path / "missing.exe"),))
    tray.start()
    assert world.procs == [] and "not set up" in icon.notes[0]


def test_a_process_that_fails_later_is_reported_once(world: World, tmp_path: Path) -> None:
    tray, icon = _tray(tmp_path)
    tray.start()
    tray.check()
    assert icon.notes == []
    world.procs[1].code = 1  # e.g. a bad bot token
    tray.check()
    tray.check()
    assert len(icon.notes) == 1 and "exit code 1" in icon.notes[0] and set(tray.started_by_tray) == {SERVICE}


def test_restart_bot(world: World, tmp_path: Path) -> None:
    tray, icon = _tray(tmp_path)
    tray.start()
    service, old = world.procs
    tray.restart_bot()
    new = world.procs[2]
    assert old.code == 0 and new.command[-1] == "discord_bot.bot" and new.code is None and service.code is None
    assert tray.started_by_tray[BOT].proc is new and icon.notes == []


def test_a_bot_from_somewhere_else_is_not_restarted(world: World, tmp_path: Path) -> None:
    world.answers[HEALTH], world.bot_alive = {"ok": True}, True
    tray, icon = _tray(tmp_path)
    tray.start()
    tray.restart_bot()
    assert world.procs == [] and "not started by the tray" in icon.notes[0]


# -------------------------------------------------------------------- menu


def test_open_discord(world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(neuro_tray.webbrowser, "open", opened.append)
    tray, icon = _tray(tmp_path)
    tray.open_discord()
    assert opened == ["https://discord.com/channels/11/22"] and icon.notes == []
    for missing in ({"guild_id": 0}, {"chat_channel_id": 0}):
        tray, icon = _tray(tmp_path, **missing)
        tray.open_discord()
        assert len(opened) == 1 and "guild_id" in icon.notes[0]
    assert discord_url(DiscordConfig()) is None


def test_open_brain(world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(neuro_tray.webbrowser, "open", opened.append)
    tray, icon = _tray(tmp_path)
    write_service_file(tmp_path / "memory" / "service.json", 8765, "secret")
    tray.open_brain()  # the file was left behind by a service that was killed
    assert opened == [] and "not running" in icon.notes[0]
    world.answers = {HEALTH: {"ok": True}}
    tray.open_brain()
    assert opened == ["http://127.0.0.1:8765/brain?token=secret"] and len(icon.notes) == 1
    tray.config.brain_ui.enabled = False
    tray.open_brain()
    assert len(opened) == 1 and "[brain_ui]" in icon.notes[1]


def test_status(world: World, tmp_path: Path) -> None:
    tray, _icon = _tray(tmp_path)
    assert tray.status_text() == "Service: not running\nDiscord bot: not running"
    write_service_file(tmp_path / "memory" / "service.json", 8765, "secret")
    world.answers = {HEALTH: {"ok": True}, "http://127.0.0.1:8765/status": {"ok_count": 7, "daily_limit": 500}}
    world.bot_alive = True
    assert tray.status_text() == "Service: running\nDiscord bot: running\nRequests today: 7 / 500"
    assert world.asked[-1][2] == "secret"


def test_the_icon_and_its_menu(world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    built: list[Any] = []

    class Icon(FakeIcon):
        def __init__(self, _name: str, image: Any, _title: str, menu: Any) -> None:
            super().__init__()
            self.image, self.menu = image, menu
            built.append(self)

        def run(self, setup: Callable[[Any], None]) -> None:
            assert tray.icon is self
            tray._quitting.set()  # noqa: SLF001 - no monitoring in this test
            setup(self)

    fake = types.SimpleNamespace(Icon=Icon, Menu=lambda *items: dict(items), MenuItem=lambda label, call: (label, call))
    monkeypatch.setitem(sys.modules, "pystray", fake)
    tray, _ = _tray(tmp_path)
    tray.run()
    icon, = built
    assert list(icon.menu) == ["Open Discord", "Open Brain", "Status", "Restart Bot", "Quit Neuro"]
    assert icon.image.size == (32, 32) and icon.image.mode == "RGBA" and icon.visible
    icon.menu["Quit Neuro"](icon, None)
    deadline = time.monotonic() + 5
    while not icon.stopped and time.monotonic() < deadline:
        time.sleep(0.01)
    assert icon.stopped


# ----------------------------------------------------------- the real thing


def test_the_lock_file_says_whether_its_process_runs(tmp_path: Path) -> None:
    path = tmp_path / "memory" / BOT_LOCK_NAME
    assert live_pid(path) is None
    with pid_file(path):
        assert live_pid(path) == os.getpid()
    assert not path.exists()
    ended = subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"], capture_output=True, text=True)
    path.write_text(ended.stdout, encoding="utf-8")  # it was killed, so nobody removed the file
    assert live_pid(path) is None
    path.write_text("4", encoding="utf-8")  # the System process: runs, but is no Python
    assert live_pid(path) is None


def test_a_hidden_process_gets_to_clean_up(tmp_path: Path) -> None:
    done = tmp_path / "done"
    code = (
        "import asyncio, pathlib, sys\n"
        "from core.process_control import stop_on_ctrl_break\n"
        "stop_on_ctrl_break()\n"
        "print('ready', file=sys.stderr, flush=True)\n"
        "try:\n    asyncio.run(asyncio.sleep(60))\n"
        f"except KeyboardInterrupt:\n    pathlib.Path({str(done)!r}).touch()\n"
    )
    log = tmp_path / "log.txt"
    process = Hidden("A process", (sys.executable, "-c", code), log)
    try:
        deadline = time.monotonic() + 20
        while "ready" not in log.read_text(encoding="utf-8") and time.monotonic() < deadline:
            time.sleep(0.02)
        launcher.stop_all([process])
        assert done.exists() and process.proc.returncode == 0
    finally:
        if process.running:
            process.proc.kill()
