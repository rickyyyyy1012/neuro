"""Offline tests for core.orb_server (127.0.0.1 ephemeral port, fake brain + fake TTS)."""

from __future__ import annotations

import asyncio
import base64

import aiohttp
import pytest

from core.config import AppConfig
from core.orb_fakes import FakeBrain, FakeTTS
from core.orb_server import OrbServer


async def _start(brain=None, tts=None) -> tuple[OrbServer, str]:
    server = OrbServer(AppConfig(), brain or FakeBrain(), tts or FakeTTS())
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
            assert set(ev) == {"type", "id", "reply", "emotion", "sfx", "mood", "source"}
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
