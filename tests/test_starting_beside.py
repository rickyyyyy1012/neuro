"""Launcher and tray are started while an earlier Neuro is just closing, or on a PC that does not let them start or write something."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.machinery
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from types import ModuleType
from typing import Any

import pytest

from core import process_control
from core.config import AppConfig, PathsSection, ServiceSection
from core.service_link import service_file, write_service_file
from discord_bot.config import DiscordConfig
import launcher

SLEEPER = (sys.executable, "-c", "import time; time.sleep(60)")


class Earlier:
    """A service of an earlier start: ``/health`` answers until ``end``."""

    def __init__(self) -> None:
        class Health(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"ok": true}')

            def log_message(self, *_args: Any) -> None: ...

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Health)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self._thread.start()

    def end(self) -> None:
        if self._thread.is_alive():
            self._server.shutdown()
            self._server.server_close()
            self._thread.join()


@pytest.fixture
def earlier() -> Iterator[Earlier]:
    found = Earlier()
    yield found
    found.end()


@pytest.fixture
def config(earlier: Earlier, tmp_path: Path) -> AppConfig:
    return AppConfig(paths=PathsSection(memory_dir=str(tmp_path / "memory"), logs_dir=str(tmp_path / "logs")),
                     service=ServiceSection(port=earlier.port))


def _later(action: Callable[[], None], seconds: float = 0.7) -> None:
    timer = threading.Timer(seconds, action)
    timer.daemon = True
    timer.start()


def _service(config: AppConfig) -> tuple[str, ...]:
    return (sys.executable, "-m", "core.companion_service", "--fake", "--port", str(config.service.port),
            "--service-file", str(service_file(config)))


# ----------------------------------------------------------------- launcher


def test_the_launcher_waits_for_a_service_that_is_closing(earlier: Earlier, config: AppConfig) -> None:
    _later(earlier.end)
    seen: list[bool] = []
    problems = launcher.run(config, lambda: seen.append(service_file(config).exists()), service_command=_service(config), bot_command=SLEEPER)
    assert problems == [] and seen == [True]


def test_the_launcher_uses_a_service_that_has_just_started(earlier: Earlier, config: AppConfig) -> None:
    _later(lambda: write_service_file(service_file(config), earlier.port, "token"))
    assert launcher.run(config, lambda: None, service_command=("must", "not", "start"), bot_command=SLEEPER) == []


def test_the_launcher_starts_nothing_beside_a_service_that_stays(
    earlier: Earlier, config: AppConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(launcher, "CLOSING_TIMEOUT_S", 0.3)
    seen: list[int] = []
    [problem] = launcher.run(config, lambda: seen.append(1), service_command=("must", "not", "start"), bot_command=SLEEPER)
    assert seen == [1] and str(earlier.port) in problem and not (Path(config.paths.logs_dir) / "service.log").exists()


@pytest.mark.parametrize("name", ["service.log", "discord_bot.log"])
def test_the_chat_opens_even_if_a_log_cannot_be_written(earlier: Earlier, config: AppConfig, name: str) -> None:
    earlier.end()
    (Path(config.paths.logs_dir) / name).mkdir(parents=True)
    seen: list[int] = []
    [problem] = launcher.run(config, lambda: seen.append(1), service_command=_service(config), bot_command=SLEEPER)
    assert seen == [1] and "could not be started" in problem
    assert ("service" in problem) == (name == "service.log")


def test_the_chat_opens_even_if_a_program_is_missing(earlier: Earlier, config: AppConfig) -> None:
    earlier.end()
    seen: list[int] = []
    [problem] = launcher.run(config, lambda: seen.append(1), service_command=("no-such-program",), bot_command=SLEEPER)
    assert seen == [1] and "The companion service could not be started" in problem


@pytest.mark.parametrize("inherited", [None, "cp1252"])
def test_what_a_background_process_logs_is_utf_8(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, inherited: str | None) -> None:
    monkeypatch.delenv("PYTHONUTF8", raising=False)
    if inherited is None:
        monkeypatch.delenv("PYTHONIOENCODING", raising=False)
        monkeypatch.setenv("LC_ALL", "en_US.ISO-8859-1")
    else:
        monkeypatch.setenv("PYTHONIOENCODING", inherited)
    log = tmp_path / "a.log"
    process = launcher.Background("A process", (sys.executable, "-c", "import sys; print('caf\\u00e9 \\u2600', file=sys.stderr)"), log)
    process.proc.wait(30)
    assert "café ☀" in log.read_text(encoding="utf-8")
    assert os.environ.get("PYTHONIOENCODING") == inherited


# --------------------------------------------------------------------- tray


@pytest.fixture
def neuro_tray() -> ModuleType:
    """Only Windows imports a .pyw file by its name."""
    loader = importlib.machinery.SourceFileLoader("neuro_tray_here", str(launcher.ROOT / "neuro_tray.pyw"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


def _tray(neuro_tray: ModuleType, config: AppConfig, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, list[str]]:
    tray, spawned = neuro_tray.Tray(config, DiscordConfig()), []

    class Started:
        running = True

    monkeypatch.setattr(tray, "_spawn", lambda name: (spawned.append(name), Started())[1])
    monkeypatch.setattr(neuro_tray, "wait_for_service", lambda *_args: True)
    return tray, spawned


def test_the_tray_waits_for_a_service_that_is_closing(
    earlier: Earlier, config: AppConfig, neuro_tray: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    tray, spawned = _tray(neuro_tray, config, monkeypatch)
    _later(earlier.end)
    tray.start()
    assert spawned == ["service", "bot"]


def test_the_tray_uses_a_service_that_stays(
    earlier: Earlier, config: AppConfig, neuro_tray: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    tray, spawned = _tray(neuro_tray, config, monkeypatch)
    monkeypatch.setattr(launcher, "CLOSING_TIMEOUT_S", 0.3)
    tray.start()  # without a file, for example one that was started by hand with another --service-file
    write_service_file(service_file(config), earlier.port, "token")
    monkeypatch.setattr(launcher, "CLOSING_TIMEOUT_S", 60.0)
    begun = time.monotonic()
    tray.start()
    assert spawned == ["bot", "bot"] and time.monotonic() - begun < 5


def test_quitting_the_tray_ends_the_wait(
    earlier: Earlier, config: AppConfig, neuro_tray: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    tray, _spawned = _tray(neuro_tray, config, monkeypatch)
    monkeypatch.setattr(launcher, "CLOSING_TIMEOUT_S", 60.0)
    _later(tray._quitting.set, 0.3)
    begun = time.monotonic()
    tray.start()
    assert time.monotonic() - begun < 5


# --------------------------------------------------------------- Ctrl+Break


def test_a_helper_that_hangs_does_not_hold_up_the_end(monkeypatch: pytest.MonkeyPatch) -> None:
    run = subprocess.run
    monkeypatch.setattr(process_control, "HELPER_TIMEOUT_S", 0.3, raising=False)
    monkeypatch.setattr(process_control.subprocess, "run", lambda _command, **options: run(SLEEPER, **{**{"timeout": 3}, **options}))
    with pytest.raises(OSError):  # then the launcher ends the process another way
        process_control.send_ctrl_break(1)
