"""The process of the service ends when it is told to, also while a thread waits for Gemini. The launcher kills it after 10 s.

A real process with a fake brain, in a temporary folder.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from typing import Any

import aiohttp
import pytest

from core.service_link import ServiceInfo, read_service_file

ROOT = Path(__file__).resolve().parents[1]
SOON_S = 8.0  # the launcher kills it 2 s later

# The service itself, with a brain whose turns ask a Gemini that does not answer.
SERVICE = """
import runpy, sys, time
from types import SimpleNamespace
from core import fakes
from core.config import AppConfig
from providers.gemini import GeminiProvider

def hangs(**_):
    print("asked")  # not flushed
    open("asked", "x").close()
    time.sleep(60)

client = SimpleNamespace(models=SimpleNamespace(generate_content=hangs))
gemini = GeminiProvider(AppConfig(), client=client, log_path="requests.jsonl")

async def turn(self, *_a, **_kw):
    await gemini.generate_json("", [{"role": "user", "parts": [{"text": "hi"}]}], None)

fakes.FakeBrain.companion_turn = fakes.FakeBrain.proactive_turn = turn
if "--broken" in sys.argv:
    sys.argv.remove("--broken")
    del fakes.FakeBrain
runpy.run_module("core.companion_service", run_name="__main__")
"""


def _start(folder: Path, *extra: str) -> subprocess.Popen[bytes]:
    (folder / "run.py").write_text(SERVICE, encoding="utf-8")
    with (folder / "out.txt").open("wb") as out, (folder / "err.txt").open("wb") as err:
        return subprocess.Popen(
            [sys.executable, "run.py", "--fake", "--port", "0", "--service-file", "service.json", *extra],
            cwd=folder, env={**os.environ, "PYTHONPATH": str(ROOT)}, stdin=subprocess.DEVNULL, stdout=out, stderr=err)


async def _until(found: Callable[[], Any]) -> Any:
    async with asyncio.timeout(30):
        while not (result := found()):
            await asyncio.sleep(0.05)
    return result


async def _chat(http: aiohttp.ClientSession, info: ServiceInfo) -> None:
    async with http.ws_connect(f"{info.base_url}/ws", headers=info.auth) as ws:
        await ws.send_json({"type": "chat", "text": "hi"})
        await ws.receive()


async def _request(http: aiohttp.ClientSession, info: ServiceInfo) -> None:
    async with http.post(f"{info.base_url}/proactive/test", headers=info.auth):
        pass


@pytest.mark.skipif(sys.platform == "win32", reason="needs a signal for one process")
@pytest.mark.parametrize("ask", [_chat, _request])
async def test_it_does_not_wait_for_gemini(tmp_path: Path, ask: Any) -> None:
    process = _start(tmp_path)
    try:
        info = await _until(lambda: read_service_file(tmp_path / "service.json"))
        async with aiohttp.ClientSession() as http:
            asking = asyncio.create_task(ask(http, info))
            await _until((tmp_path / "asked").exists)
            assert not asking.done()
            began = time.monotonic()
            process.send_signal(signal.SIGINT)
            code = await asyncio.to_thread(process.wait, 30)
            took = time.monotonic() - began
            await asyncio.gather(asking, return_exceptions=True)
        errors = (tmp_path / "err.txt").read_text(encoding="utf-8")
        assert took < SOON_S and code == 0, errors
        assert not (tmp_path / "service.json").exists() and "Traceback" not in errors
        assert "asked" in (tmp_path / "out.txt").read_text(encoding="utf-8")
        logged = [json.loads(line) for line in (tmp_path / "requests.jsonl").read_text(encoding="utf-8").splitlines()]
        assert [(entry["error"], entry.get("unused")) for entry in logged] == [("CancelledError", True)]
    finally:
        process.kill()
        process.wait()


async def test_a_service_that_breaks_says_why_and_has_its_exit_code(tmp_path: Path) -> None:
    process = _start(tmp_path, "--broken")
    try:
        assert await asyncio.to_thread(process.wait, 30) == 1
        assert "ImportError: cannot import name 'FakeBrain'" in (tmp_path / "err.txt").read_text(encoding="utf-8")
    finally:
        process.kill()
        process.wait()
