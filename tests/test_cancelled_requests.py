"""A request that was given up has cost something too: one line in the log, and it stays given up. No network."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
import json
from pathlib import Path
import threading
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from core.config import AppConfig
from core.tts import ENV_FISH_KEY, RATE_LIMIT_BACKOFF_S, FishTTS
from providers.gemini import GeminiProvider

HI = [{"role": "user", "content": "hi"}]


def _logged(path: Path) -> list[tuple[bool, str | None]]:
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    return [(entry["ok"], entry["error"]) for entry in map(json.loads, lines)]


# -------------------------------------------------------- the Gemini stream


@pytest.fixture
def gate() -> threading.Event:
    """What a thread waits for. Set it after the cancelling, or the end of the test waits for that thread."""
    return threading.Event()


def _gemini(tmp_path: Path, stream: Any) -> GeminiProvider:
    client = MagicMock()
    client.models.generate_content_stream.side_effect = stream
    return GeminiProvider(AppConfig(), client=client, log_path=tmp_path / "log.jsonl")


@pytest.mark.parametrize("shown", [0, 1])
async def test_a_cancelled_stream_is_logged_once(tmp_path: Path, gate: threading.Event, shown: int) -> None:
    waiting = threading.Event()

    def stream(**_kw: Any) -> Iterator[Any]:
        for _ in range(shown):
            yield SimpleNamespace(text="Hello")
        waiting.set()
        gate.wait(5)

    got: list[str] = []

    async def read() -> None:
        async for text in _gemini(tmp_path, stream).stream_chat(HI, system=""):
            got.append(text)

    task = asyncio.create_task(read())
    assert await asyncio.to_thread(waiting.wait, 5)
    task.cancel()
    await asyncio.sleep(0)
    gate.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert got == ["Hello"] * shown and _logged(tmp_path / "log.jsonl") == [(False, "CancelledError")]


async def test_a_stream_that_is_closed_is_logged_once(tmp_path: Path) -> None:
    chunks = _gemini(tmp_path, lambda **_kw: iter([SimpleNamespace(text="Hello"), SimpleNamespace(text="there")])).stream_chat(HI, system="")
    assert await anext(chunks) == "Hello"
    await chunks.aclose()
    assert _logged(tmp_path / "log.jsonl") == [(False, "GeneratorExit")]


async def test_a_stream_that_is_cancelled_before_its_request_is_not_logged(tmp_path: Path, gate: threading.Event) -> None:
    provider = _gemini(tmp_path, lambda **_kw: iter(()))
    provider._get_client = lambda: gate.wait(5)  # type: ignore[method-assign]
    task = asyncio.create_task(anext(provider.stream_chat(HI, system="")))
    await asyncio.sleep(0.05)
    task.cancel()
    await asyncio.sleep(0)
    gate.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert _logged(tmp_path / "log.jsonl") == []


# --------------------------------------------------------------- Fish Audio


class Response:
    """Sends ``chunks``, then waits: for its first byte, for more, or to be closed (``at``)."""

    def __init__(self, at: str, status: int = 200) -> None:
        self.at, self.status, self.content = at, status, self
        self.reached = asyncio.Event()

    async def _wait(self, at: str) -> None:
        if at == self.at:
            self.reached.set()
            await asyncio.Event().wait()

    async def iter_any(self) -> AsyncIterator[bytes]:
        yield b"one"
        await self._wait("body")

    async def __aenter__(self) -> Response:
        await self._wait("answer")
        return self

    async def __aexit__(self, *exc: Any) -> None:
        if exc[0] is None:
            await self._wait("end")


def _fish(tmp_path: Path, response: Response) -> FishTTS:
    async def sleep(seconds: float) -> None:
        assert seconds == RATE_LIMIT_BACKOFF_S
        await response._wait("pause")

    return FishTTS(AppConfig(), session=SimpleNamespace(post=lambda *_a, **_kw: response), log_path=tmp_path / "log.jsonl", sleep=sleep)


@pytest.mark.parametrize(("at", "status"), [("answer", 200), ("body", 200), ("end", 200), ("pause", 429)])
async def test_a_cancelled_fish_request_is_logged_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, at: str, status: int) -> None:
    monkeypatch.setenv(ENV_FISH_KEY, "k")
    response = Response(at, status)
    task = asyncio.create_task(_fish(tmp_path, response).synthesize("hi"))
    await asyncio.wait_for(response.reached.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert _logged(tmp_path / "log.jsonl") == [(False, "CancelledError")]


async def test_speech_that_is_closed_is_logged_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_FISH_KEY, "k")
    speech = _fish(tmp_path, Response("")).stream("hi")
    assert await anext(speech) == b"one"
    await speech.aclose()
    assert _logged(tmp_path / "log.jsonl") == [(False, "GeneratorExit")]
    assert await _fish(tmp_path, Response("")).synthesize("hi") == b"one"
    assert _logged(tmp_path / "log.jsonl")[1:] == [(True, None)]
