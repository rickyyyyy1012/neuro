"""Offline tests for core.tts.FishTTS with a mocked aiohttp session."""

from __future__ import annotations

from collections.abc import AsyncIterator
import json
from pathlib import Path
from unittest.mock import patch

import aiohttp
import pytest

from core.config import AppConfig, TTSSection
from core.tts import (
    ENV_FISH_KEY,
    KEYRING_SERVICE,
    KEYRING_USERNAME,
    FishTTS,
    MissingTTSKeyError,
    TTSError,
    TTSRateLimited,
    resolve_fish_key,
)

SECRET = "sk-test-SECRET-123"


class _Resp:
    """An answer whose body arrives in ``chunks``; an exception among them is raised there."""

    def __init__(self, status: int, body: bytes = b"", chunks: list[bytes | Exception] | None = None) -> None:
        self.status = status
        self.chunks = [body] if chunks is None else chunks
        self.content = self
        self.closed = False

    async def iter_any(self) -> AsyncIterator[bytes]:
        for chunk in self.chunks:
            if isinstance(chunk, Exception):
                raise chunk
            yield chunk

    async def __aenter__(self) -> "_Resp":
        return self

    async def __aexit__(self, *exc: object) -> None:
        self.closed = True


class _Session:
    def __init__(self, responses: list[_Resp]) -> None:
        self.responses = list(responses)
        self.calls: list[dict] = []

    def post(self, url: str, **kwargs: object) -> _Resp:
        self.calls.append({"url": url, **kwargs})
        return self.responses.pop(0)


def _tts(tmp_path: Path, responses: list[_Resp], voice_id: str = "") -> tuple[FishTTS, _Session, list[float]]:
    session = _Session(responses)
    sleeps: list[float] = []

    async def fake_sleep(s: float) -> None:
        sleeps.append(s)

    cfg = AppConfig(tts=TTSSection(voice_id=voice_id))
    return FishTTS(cfg, session=session, log_path=tmp_path / "tts.jsonl", sleep=fake_sleep), session, sleeps


@pytest.fixture
def fish_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_FISH_KEY, SECRET)


async def test_request_shape(tmp_path: Path, fish_key: None) -> None:
    tts, session, _ = _tts(tmp_path, [_Resp(200, b"mp3")])
    assert await tts.synthesize("hi [laughs]") == b"mp3"
    call = session.calls[0]
    assert call["url"] == "https://api.fish.audio/v1/tts"
    assert call["headers"]["model"] == "s3-pro-free"
    assert call["headers"]["Authorization"] == f"Bearer {SECRET}"
    assert call["headers"]["Content-Type"] == "application/json"
    assert call["json"] == {"text": "hi [laughs]", "format": "mp3", "latency": "balanced"}
    log = json.loads((tmp_path / "tts.jsonl").read_text().splitlines()[0])
    assert log["ok"] is True and log["source"] == "tts" and SECRET not in json.dumps(log)


async def test_reference_id_included_when_voice_set(tmp_path: Path, fish_key: None) -> None:
    tts, session, _ = _tts(tmp_path, [_Resp(200, b"x")], voice_id="voice-abc")
    await tts.synthesize("yo")
    assert session.calls[0]["json"]["reference_id"] == "voice-abc"


async def test_emoji_are_not_sent_to_fish(tmp_path: Path, fish_key: None) -> None:
    tts, session, _ = _tts(tmp_path, [_Resp(200, b"mp3")])
    await tts.synthesize("[sigh] hello \U0001f44b world")
    assert session.calls[0]["json"]["text"] == "[sigh] hello world"


async def test_marks_and_links_of_a_written_answer_are_not_read_out(tmp_path: Path, fish_key: None) -> None:
    tts, session, _ = _tts(tmp_path, [_Resp(200, b"mp3")])
    await tts.synthesize("You need:\n- beans\n- cumin\nSee https://www.example.com/chili?x=1")
    assert session.calls[0]["json"]["text"] == "You need: beans. cumin. See example.com"


async def test_429_once_then_success(tmp_path: Path, fish_key: None) -> None:
    tts, session, sleeps = _tts(tmp_path, [_Resp(429), _Resp(200, b"ok")])
    assert await tts.synthesize("x") == b"ok"
    assert len(session.calls) == 2 and sleeps == [1.5]


async def test_429_twice_raises(tmp_path: Path, fish_key: None) -> None:
    tts, session, sleeps = _tts(tmp_path, [_Resp(429), _Resp(429)])
    with pytest.raises(TTSRateLimited):
        await tts.synthesize("x")
    assert len(session.calls) == 2 and sleeps == [1.5]


async def test_other_errors_status_only_never_body_or_key(tmp_path: Path, fish_key: None) -> None:
    tts, _, _ = _tts(tmp_path, [_Resp(401, f"bad key {SECRET}".encode())])
    with pytest.raises(TTSError) as info:
        await tts.synthesize("x")
    assert info.value.status == 401
    assert "401" in str(info.value) and SECRET not in str(info.value) and SECRET not in repr(info.value)
    assert SECRET not in (tmp_path / "tts.jsonl").read_text()


async def test_stream_yields_the_audio_as_it_arrives(tmp_path: Path, fish_key: None) -> None:
    tts, session, sleeps = _tts(tmp_path, [_Resp(429), _Resp(200, chunks=[b"one", b"two"])])
    assert [chunk async for chunk in tts.stream("x", "v-1")] == [b"one", b"two"]
    assert sleeps == [1.5] and session.calls[1]["json"]["reference_id"] == "v-1"
    assert len((tmp_path / "tts.jsonl").read_text().splitlines()) == 1


async def test_a_stream_that_breaks_off_is_an_error(tmp_path: Path, fish_key: None) -> None:
    tts, _, _ = _tts(tmp_path, [_Resp(200, chunks=[b"one", aiohttp.ClientPayloadError(SECRET)])])
    got = []
    with pytest.raises(TTSError, match="ClientPayloadError") as info:
        async for chunk in tts.stream("x"):
            got.append(chunk)
    assert got == [b"one"] and SECRET not in str(info.value)
    assert json.loads((tmp_path / "tts.jsonl").read_text())["ok"] is False


async def test_giving_up_a_stream_closes_the_request(tmp_path: Path, fish_key: None) -> None:
    tts, _, _ = _tts(tmp_path, [answer := _Resp(200, chunks=[b"one", b"two"])])
    stream = tts.stream("x")
    assert await anext(stream) == b"one" and not answer.closed
    await stream.aclose()
    assert answer.closed


def test_key_env_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_FISH_KEY, " envkey ")
    with patch("keyring.get_password", return_value="kr") as kr:
        assert resolve_fish_key() == "envkey"
    kr.assert_not_called()


def test_key_keyring_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV_FISH_KEY, raising=False)
    with patch("keyring.get_password", return_value="kr-key") as kr:
        assert resolve_fish_key() == "kr-key"
    kr.assert_called_once_with(KEYRING_SERVICE, KEYRING_USERNAME)


async def test_missing_key_names_both_sources(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV_FISH_KEY, raising=False)
    tts, session, _ = _tts(tmp_path, [])
    with patch("keyring.get_password", return_value=None):
        with pytest.raises(MissingTTSKeyError) as info:
            await tts.synthesize("x")
    assert ENV_FISH_KEY in str(info.value) and "fish-audio" in str(info.value)
    assert session.calls == []
