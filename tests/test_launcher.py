"""The one-click launcher: offline, with the ``--fake`` service and a stand-in for the Discord bot."""

from __future__ import annotations

import asyncio
from pathlib import Path
import re
import sys
from typing import Any
import uuid

import pytest

import launcher
from core.config import AppConfig, PathsSection, ServiceSection
from core.process_control import claim_single_instance, console_python
from core.service_link import find_service, read_service_file, service_file

SLEEPER = (sys.executable, "-c", "import time; time.sleep(60)")


@pytest.fixture
def config(tmp_path: Path) -> AppConfig:
    return AppConfig(paths=PathsSection(memory_dir=str(tmp_path / "memory"), logs_dir=str(tmp_path / "logs")),
                     service=ServiceSection(port=0))  # not the port of the real Neuro, which may run on this PC


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Every process the launcher starts; whatever a failing test leaves behind is killed."""
    processes: list[launcher.Background] = []
    init = launcher.Background.__init__

    def record(self: launcher.Background, *args: Any) -> None:
        init(self, *args)
        processes.append(self)

    monkeypatch.setattr(launcher.Background, "__init__", record)
    yield processes
    for process in processes:
        if process.running:
            process.proc.kill()


def _service(config: AppConfig) -> tuple[str, ...]:
    return (sys.executable, "-m", "core.companion_service", "--fake", "--port", "0",
            "--service-file", str(service_file(config)))


def test_the_service_runs_in_its_own_environment_if_that_is_set_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    python = tmp_path / "python.exe"
    monkeypatch.setattr(launcher, "SERVICE_PYTHON", python)
    assert launcher.default_service_command() == (console_python(), "-m", "core.companion_service")
    warning, = caplog.messages
    assert "service venv missing" in warning and "service\\setup.ps1" in warning and console_python() in warning
    caplog.clear()
    python.touch()
    assert launcher.default_service_command() == (str(python), "-m", "core.companion_service")
    assert caplog.messages == []


def test_the_service_environment_has_its_own_requirements() -> None:
    lines = (launcher.ROOT / "service" / "requirements.txt").read_text(encoding="utf-8").splitlines()
    names = {re.split(r"[>=\[ ]", line)[0].lower() for line in lines if line and not line.startswith("#")}
    assert {"aiohttp", "google-genai", "fastembed", "sqlite-vec", "keyring", "tomli-w", "tzdata"} <= names
    assert not names & {"textual", "pyperclip", "mss", "pillow", "faster-whisper", "discord.py", "davey",
                        "discord-ext-voice-recv", "sentence-transformers", "torch"}


def test_everything_runs_behind_the_chat_and_stops_with_it(config: AppConfig, started: Any) -> None:
    seen: list[Any] = []

    def chat() -> None:
        info = asyncio.run(find_service(config))
        assert info is not None
        seen.extend([info.token, *(p.running for p in started)])

    assert launcher.run(config, chat, service_command=_service(config), bot_command=SLEEPER) == []
    token, *running = seen
    assert running == [True, True] and [p.running for p in started] == [False, False]
    log = (Path(config.paths.logs_dir) / "service.log").read_text(encoding="utf-8")
    assert "companion service on" in log and token not in log


def test_a_service_that_was_already_running_is_left_running(config: AppConfig, started: Any) -> None:
    service = launcher.Background("service", _service(config), Path(config.paths.logs_dir) / "mine.log")
    assert launcher.wait_for_service(config, service)
    before = read_service_file(service_file(config))
    launcher.run(config, lambda: None, service_command=("must", "not", "start"), bot_command=SLEEPER)
    assert service.running and read_service_file(service_file(config)) == before
    assert len(started) == 2 and not started[1].running  # only the bot was ours
    launcher.stop_all([service])


def test_the_chat_opens_even_if_the_service_cannot_start(config: AppConfig, started: Any) -> None:
    chats: list[int] = []
    broken = (sys.executable, "-c", "raise SystemExit(3)")
    problems = launcher.run(config, lambda: chats.append(1), service_command=broken, bot_command=SLEEPER)
    assert chats == [1] and len(started) == 1  # no service, no bot
    assert len(problems) == 1 and "exit code 3" in problems[0] and "service.log" in problems[0]


def test_everything_stops_if_the_chat_crashes(config: AppConfig, started: Any) -> None:
    def crash() -> None:
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        launcher.run(config, crash, service_command=_service(config), bot_command=SLEEPER)
    assert [p.running for p in started] == [False, False]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_only_one_copy_can_claim_a_name() -> None:
    name = f"neuro-test-{uuid.uuid4().hex}"
    assert claim_single_instance(name) is not None  # held until this process ends
    assert claim_single_instance(name) is None
    assert claim_single_instance(name + "-other") is not None
