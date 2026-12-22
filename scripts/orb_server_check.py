"""Offline smoke check for the orb service: FakeBrain + mocked TTS, no external calls.

Starts CompanionService on 127.0.0.1 (ephemeral port), sends one chat over the WebSocket,
fetches /tts/<id>, and checks /health and a bad-token 401.

    python scripts/orb_server_check.py
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import aiohttp  # noqa: E402

from core.config import AppConfig  # noqa: E402
from core.orb_fakes import FakeBrain, FakeTTS  # noqa: E402
from core.companion_service import CompanionService  # noqa: E402


async def main() -> int:
    server = CompanionService(AppConfig(), FakeBrain(), FakeTTS())
    port = await server.start(port=0)
    base = f"http://127.0.0.1:{port}"
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(f"{base}/health") as r:
                print("health:", r.status, await r.json())
            async with session.get(f"{base}/ws", params={"token": "wrong"}) as r:
                print("bad token:", r.status)
                assert r.status == 401
            async with session.ws_connect(f"{base}/ws", params={"token": server.token}) as ws:
                await ws.send_json({"type": "chat", "text": "hello orb"})
                event = await ws.receive_json(timeout=5)
                print("reply:", event)
                assert event["type"] == "reply"
            async with session.get(f"{base}/tts/{event['id']}", params={"token": server.token}) as r:
                audio = await r.read()
                print("tts:", r.status, r.content_type, len(audio), "bytes")
                assert r.status == 200 and r.content_type == "audio/mpeg"
    finally:
        await server.stop()
    print("OK")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
