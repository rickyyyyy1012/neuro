"""Regression: orb chat replies stopped arriving after Phase 4 (no bubble, no speech).

Root cause: the --parent-pipe watchdog thread sat in a blocking stdin read. On Windows that
also blocks every CreateProcess that inherits the std handles, so the first subprocess the
live server started (the embedding model's import spawns one) hung forever and the chat
never reached the model. These tests run the server the way core.orb_launcher does.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys

import aiohttp
import pytest

from core.orb_launcher import electron_binary, parse_ready_line

ROOT = Path(__file__).resolve().parents[1]

CHILD = r"""
import subprocess, sys, threading
sys.path.insert(0, sys.argv[1])
from core.orb_server import watch_parent_pipe
gone = threading.Event()
watch_parent_pipe(sys.stdin.buffer, gone.set, poll_s=0.05)
subprocess.run([sys.executable, "-c", "pass"], check=True)   # hung with the old blocking read
print("subprocess ok", flush=True)
print("eof" if gone.wait(10) else "no eof", flush=True)
"""


async def _spawn(*args: str, **kwargs):
    return await asyncio.create_subprocess_exec(
        *args, cwd=str(ROOT), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kwargs
    )


async def test_parent_pipe_watch_does_not_block_subprocesses() -> None:
    proc = await _spawn(sys.executable, "-c", CHILD, str(ROOT))
    try:
        line = await asyncio.wait_for(proc.stdout.readline(), 20)
        assert line.decode().strip() == "subprocess ok"
        proc.stdin.close()  # the terminal goes away
        line = await asyncio.wait_for(proc.stdout.readline(), 15)
        assert line.decode().strip() == "eof"
        assert await asyncio.wait_for(proc.wait(), 10) == 0
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


def test_parent_pipe_closed_on_a_real_pipe() -> None:
    from core.orb_server import parent_pipe_closed

    r, w = os.pipe()
    with os.fdopen(r, "rb", buffering=0) as reader:
        assert parent_pipe_closed(reader) is False
        os.write(w, b"stray")  # data is drained without blocking
        assert parent_pipe_closed(reader) is False
        os.close(w)
        assert parent_pipe_closed(reader) is True


async def _launcher_style_server():
    """`python -m core.orb_server --parent-pipe --fake --port 0` with a stdin pipe, like the launcher."""
    proc = await _spawn(sys.executable, "-m", "core.orb_server", "--parent-pipe", "--fake", "--port", "0")
    raw = await asyncio.wait_for(proc.stdout.readline(), 30)
    parsed = parse_ready_line(raw.decode())
    assert parsed, raw
    return proc, parsed


async def _stop(proc) -> None:
    if proc.returncode is None:
        proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(), 10)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()


async def test_ws_chat_gets_reply_and_tts_from_launcher_style_server() -> None:
    proc, (port, token) = await _launcher_style_server()
    try:
        base = f"http://127.0.0.1:{port}"
        async with aiohttp.ClientSession() as s:
            async with s.ws_connect(f"{base}/ws", params={"token": token}) as ws:
                # the Phase 4 renderer also sends these; they must not swallow the reply
                await ws.send_json({"type": "settings_get"})
                await ws.send_json({"type": "activity", "last_interaction_ms": 0, "cursor_speed": 0})
                await ws.send_json({"type": "chat", "text": "hello orb"})
                reply = None
                while reply is None:
                    msg = await ws.receive_json(timeout=10)
                    if msg["type"] in ("reply", "error"):
                        reply = msg
            assert reply["type"] == "reply" and reply["source"] == "chat"
            assert reply["reply"] == "you said: hello orb"
            async with s.get(f"{base}/tts/{reply['id']}", params={"token": token}) as r:
                assert r.status == 200 and r.content_type == "audio/mpeg"
    finally:
        await _stop(proc)


def _electron() -> Path | None:
    try:
        return electron_binary(ROOT / "orb")
    except Exception:  # noqa: BLE001
        return None


@pytest.mark.skipif(_electron() is None, reason="Electron is not installed (cd orb && npm install)")
async def test_renderer_shows_reply_bubble_and_requests_tts() -> None:
    """Real renderer (hidden window) -> screenshot chat over WS -> reply bubble + GET /tts, offline.

    The orb has no text box (Phase 4.5): the screenshot button is its only chat sender.
    """
    proc, (port, token) = await _launcher_style_server()
    try:
        env = dict(os.environ, ORB_PORT=str(port), ORB_TOKEN=token)
        electron = await asyncio.create_subprocess_exec(
            str(_electron()), "e2e/reply_smoke.js", cwd=str(ROOT / "orb"), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        out, _ = await asyncio.wait_for(electron.communicate(), 60)
        lines = [ln for ln in out.decode(errors="replace").splitlines() if ln.startswith("{")]
        assert lines, out
        result = json.loads(lines[-1])
        assert "crash" not in result, result
        assert result["ui"] == {
            "textBox": False,
            "buttons": ["btn-mute", "btn-shot", "btn-popback", "btn-settings"],
        }, result
        assert {"type": "reply", "source": "chat"} in result["events"], result
        assert result["bubble"] == "you said: Look at my screen.", result
        assert "show" in result["bubbleClass"].split() and "error" not in result["bubbleClass"].split()
        assert result["ttsRequests"] and result["ttsRequests"][0] == 200, result
        assert result["errors"] == [], result
    finally:
        await _stop(proc)
