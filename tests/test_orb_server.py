"""Offline tests for core.companion_service (127.0.0.1 ephemeral port, fake brain + fake TTS)."""

from __future__ import annotations

import asyncio
import base64

import aiohttp
import pytest

from core.config import AppConfig
from core.orb_fakes import FakeBrain, FakeTTS
from core.companion_service import CompanionService


async def _start(brain=None, tts=None) -> tuple[CompanionService, str]:
    server = CompanionService(AppConfig(), brain or FakeBrain(), tts or FakeTTS())
    port = await server.start(port=0)
    return server, f"http://127.0.0.1:{port}"


async def test_health_and_bad_token_401() -> None:
    server, base = await _start()
    try:
        async with aiohttp.ClientSession() as s:
            async with s.get(f"{base}/health") as r:
                assert r.status == 200 and await r.json() == {"ok": True}
            for params in ({"token": "nope"}, {}):
                async with s.get(f"{base}/ws", params=params) as r:
                    assert r.status == 401
            async with s.post(f"{base}/proactive/test", params={"token": "nope"}) as r:
                assert r.status == 401
            async with s.get(f"{base}/tts/abc", params={"token": "nope"}) as r:
                assert r.status == 401
            with pytest.raises(aiohttp.WSServerHandshakeError):
                await s.ws_connect(f"{base}/ws", params={"token": "nope"})
    finally:
        await server.stop()


async def test_binds_loopback_only() -> None:
    server, base = await _start()
    try:
        assert base.startswith("http://127.0.0.1:")
        assert len(server.token) >= 32
    finally:
        await server.stop()


async def test_chat_round_trip_and_tts() -> None:
    brain = FakeBrain()
    server, base = await _start(brain=brain)
    try:
        async with aiohttp.ClientSession() as s:
            async with s.ws_connect(f"{base}/ws", params={"token": server.token}) as ws:
                img = base64.b64encode(b"\x89PNGdata").decode()
                await ws.send_json({"type": "chat", "text": "hi orb", "image_b64": img, "image_mime": "image/png"})
                ev = await ws.receive_json(timeout=5)
            assert ev["type"] == "reply" and ev["reply"] == "you said: hi orb"
            assert set(ev) == {
                "type", "id", "reply", "emotion", "sfx", "mood", "source", "request_id", "chat_id", "user_text", "has_image",
                "input_source", "display", "speak", "speak_to",
            }
            assert (ev["input_source"], ev["display"], ev["speak"]) == ("screenshot", "all", True)
            assert ev["request_id"] is None and ev["user_text"] == "hi orb" and ev["has_image"] is True
            assert ev["source"] == "chat" and ev["emotion"] == "happy"
            assert brain.calls[0][2] == (b"\x89PNGdata", "image/png")
            async with s.get(f"{base}/tts/{ev['id']}", headers={"Authorization": f"Bearer {server.token}"}) as r:
                assert r.status == 200 and r.content_type == "audio/mpeg"
                assert await r.read() == FakeTTS.AUDIO
            async with s.get(f"{base}/tts/unknown", params={"token": server.token}) as r:
                assert r.status == 404
    finally:
        await server.stop()


async def test_second_concurrent_chat_rejected() -> None:
    server, base = await _start(brain=FakeBrain(delay_s=0.3))
    try:
        async with aiohttp.ClientSession() as s:
            async with s.ws_connect(f"{base}/ws", params={"token": server.token}) as ws:
                await ws.send_json({"type": "chat", "text": "one"})
                await ws.send_json({"type": "chat", "text": "two"})
                first = await ws.receive_json(timeout=5)
                second = await ws.receive_json(timeout=5)
        assert first == {"type": "error", "error": "busy"}
        assert second["type"] == "reply" and second["reply"] == "you said: one"
    finally:
        await server.stop()


async def test_bad_image_and_unknown_type() -> None:
    server, base = await _start()
    try:
        async with aiohttp.ClientSession() as s:
            async with s.ws_connect(f"{base}/ws", params={"token": server.token}) as ws:
                await ws.send_json({"type": "nope"})
                assert (await ws.receive_json(timeout=5))["error"] == "unknown_type"
                await ws.send_json({"type": "chat", "text": "x", "image_b64": "!!!", "image_mime": "image/png"})
                assert (await ws.receive_json(timeout=5))["error"] == "invalid_image"
                await ws.send_json({"type": "chat", "text": "x", "image_b64": "aGk=", "image_mime": "text/html"})
                assert (await ws.receive_json(timeout=5))["error"] == "unsupported_image_mime"
    finally:
        await server.stop()


async def test_tts_cancelled_on_client_disconnect() -> None:
    gate = asyncio.Event()  # never set: synthesis hangs until cancelled
    tts = FakeTTS(gate=gate)
    server, base = await _start(tts=tts)
    try:
        async with aiohttp.ClientSession() as s:
            async with s.ws_connect(f"{base}/ws", params={"token": server.token}) as ws:
                await ws.send_json({"type": "chat", "text": "speak"})
                ev = await ws.receive_json(timeout=5)
            req = asyncio.create_task(s.get(f"{base}/tts/{ev['id']}", params={"token": server.token}))
            await asyncio.wait_for(tts.started.wait(), 5)
            req.cancel()  # client goes away mid-synthesis
            with pytest.raises(asyncio.CancelledError):
                await req
        for _ in range(100):
            if tts.cancelled:
                break
            await asyncio.sleep(0.02)
        assert tts.cancelled
    finally:
        await server.stop()


async def test_proactive_test_broadcasts() -> None:
    brain = FakeBrain()
    server, base = await _start(brain=brain)
    try:
        async with aiohttp.ClientSession() as s:
            async with s.ws_connect(f"{base}/ws", params={"token": server.token}) as ws:
                async with s.post(f"{base}/proactive/test", params={"token": server.token}) as r:
                    body = await r.json()
                assert r.status == 200 and body["source"] == "proactive"
                pushed = await ws.receive_json(timeout=5)
                assert pushed == body
        assert brain.calls[0][0] == "proactive"
    finally:
        await server.stop()


# ------------------------------------------------------------- Phase 3 additions


async def test_ready_line_from_real_subprocess() -> None:
    """`python -m core.companion_service --fake --port 0` prints the exact ORB_READY line (no model calls)."""
    import re
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "core.companion_service", "--fake", "--port", "0",
        cwd=str(root), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    try:
        line = (await asyncio.wait_for(proc.stdout.readline(), 20)).decode().rstrip("\r\n")
        match = re.fullmatch(r"ORB_READY port=(\d+) token=([A-Za-z0-9_-]{32,})", line)
        assert match, line
        port, token = int(match.group(1)), match.group(2)
        async with aiohttp.ClientSession() as s:
            async with s.get(f"http://127.0.0.1:{port}/health") as r:
                assert r.status == 200
            async with s.ws_connect(f"http://127.0.0.1:{port}/ws", params={"token": token}) as ws:
                await ws.send_json({"type": "chat", "text": "ping"})
                ev = await ws.receive_json(timeout=10)
                assert ev["type"] == "reply" and ev["reply"] == "you said: ping"
    finally:
        proc.terminate()
        await proc.wait()


def test_ready_line_format() -> None:
    from core.companion_service import ready_line

    assert ready_line(8765, "abc") == "ORB_READY port=8765 token=abc"


async def test_status_endpoint_and_cors() -> None:
    server = CompanionService(
        AppConfig(), FakeBrain(), FakeTTS(),
        status_source=lambda: {"ok_count": 7, "daily_limit": 500, "remaining": 493, "mood": {"energy": 0.5}},
    )
    port = await server.start(port=0)
    base = f"http://127.0.0.1:{port}"
    try:
        async with aiohttp.ClientSession() as s:
            async with s.get(f"{base}/status", params={"token": "nope"}) as r:
                assert r.status == 401
            async with s.get(f"{base}/status", params={"token": server.token}) as r:
                assert r.status == 200 and (await r.json())["ok_count"] == 7
                assert r.headers["Access-Control-Allow-Origin"] == "*"
            async with s.get(f"{base}/tts/missing", params={"token": server.token}) as r:
                assert r.status == 404 and r.headers["Access-Control-Allow-Origin"] == "*"
            async with s.get(f"{base}/health") as r:
                assert "Access-Control-Allow-Origin" not in r.headers
    finally:
        await server.stop()


async def test_default_status_reads_telemetry_and_mood(tmp_path) -> None:
    import json
    from datetime import datetime, timezone

    from core.config import PathsSection
    from core.telemetry import log_request

    log = tmp_path / "logs" / "requests.jsonl"
    log_request(provider="g", model="m", est_input_tokens=1, latency_ms=1, ok=True, path=log,
                ts=datetime.now(timezone.utc))
    (tmp_path / "memory").mkdir()
    (tmp_path / "memory" / "mood.json").write_text(
        json.dumps({"energy": 0.9, "mischief": 0.1, "updated_at": "2026-12-20T00:00:00+00:00"})
    )
    cfg = AppConfig(paths=PathsSection(memory_dir=str(tmp_path / "memory"), requests_log=str(log)))
    status = CompanionService(cfg, FakeBrain(), FakeTTS())._default_status()
    assert status["ok_count"] == 1 and status["daily_limit"] == 500 and status["remaining"] == 499
    assert status["mood"]["energy"] == 0.9


# ------------------------------------------------------- Phase 5: unified chat


async def _recv_reply(ws):
    """Next reply/proactive event, skipping orb_state updates (the orb speaks every reply)."""
    while True:
        ev = await ws.receive_json(timeout=5)
        if ev.get("type") != "orb_state":
            return ev


async def test_chat_reply_broadcast_to_terminal_and_renderer() -> None:
    brain = FakeBrain()
    server, base = await _start(brain=brain)
    try:
        async with aiohttp.ClientSession() as s:
            async with s.ws_connect(f"{base}/ws", params={"token": server.token}) as orb, \
                    s.ws_connect(f"{base}/ws", params={"token": server.token, "client": "terminal"}) as term:
                await term.send_json({"type": "chat", "text": "from terminal", "chat_id": "c1", "request_id": "abc"})
                to_term = await term.receive_json(timeout=5)
                to_orb = await orb.receive_json(timeout=5)
                assert to_term == to_orb
                assert to_term["type"] == "reply" and to_term["reply"] == "you said: from terminal"
                assert to_term["request_id"] == "abc" and to_term["user_text"] == "from terminal"
                assert to_term["has_image"] is False
                assert (to_term["input_source"], to_term["display"], to_term["speak"]) == ("terminal", "terminal", True)

                # the orb's screenshot button: the terminal sees that turn too
                img = base64.b64encode(b"\x89PNGdata").decode()
                await orb.send_json({"type": "chat", "text": "Look at my screen.", "image_b64": img})
                seen = await _recv_reply(term)
                assert seen["request_id"] is None and seen["has_image"] is True
                assert seen["user_text"] == "Look at my screen."
                assert seen["display"] == "all"
                assert (await _recv_reply(orb))["id"] == seen["id"]
        assert brain.calls[0][:2] == ("chat", "from terminal")
    finally:
        await server.stop()


async def test_chat_errors_go_to_sender_with_request_id() -> None:
    server, base = await _start(brain=FakeBrain(delay_s=0.3))
    try:
        async with aiohttp.ClientSession() as s:
            async with s.ws_connect(f"{base}/ws", params={"token": server.token}) as orb, \
                    s.ws_connect(f"{base}/ws", params={"token": server.token, "client": "terminal"}) as term:
                await orb.send_json({"type": "chat", "text": "first"})
                await asyncio.sleep(0.05)
                await term.send_json({"type": "chat", "text": "second", "request_id": "r2"})
                assert await term.receive_json(timeout=5) == {"type": "error", "error": "busy", "request_id": "r2"}
                # the orb gets only its own reply, never the terminal's error
                assert (await orb.receive_json(timeout=5))["reply"] == "you said: first"
                assert (await term.receive_json(timeout=5))["reply"] == "you said: first"
    finally:
        await server.stop()


async def test_screenshot_never_requested_from_terminal_link() -> None:
    from core.config import IdleSection

    cfg = AppConfig(idle=IdleSection(screen_checkin=True))
    server = CompanionService(cfg, FakeBrain(), FakeTTS(), screenshot_timeout_s=0.3)
    port = await server.start(port=0, background=False)
    base = f"http://127.0.0.1:{port}"
    try:
        async with aiohttp.ClientSession() as s:
            async with s.ws_connect(f"{base}/ws", params={"token": server.token, "client": "terminal"}) as term:
                await asyncio.sleep(0.05)
                assert await server.request_screenshot() is None  # only the terminal is connected
                with pytest.raises(asyncio.TimeoutError):
                    await term.receive_json(timeout=0.2)
    finally:
        await server.stop()
