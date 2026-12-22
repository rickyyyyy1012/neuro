"""Offline tests for core.tts.FishTTS with a mocked aiohttp session."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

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
    def __init__(self, status: int, body: bytes = b"") -> None:
        self.status = status
        self._body = body

    async def read(self) -> bytes:
        return self._body

    async def __aenter__(self) -> "_Resp":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None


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
    assert call["json"] == {"text": "hi [laughs]", "format": "mp3"}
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
