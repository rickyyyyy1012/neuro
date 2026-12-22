"""Fish Audio text-to-speech client (aiohttp).

The API key is resolved from ``FISH_API_KEY`` or the OS keyring
(service ``"fish-audio"``, username ``"api_key"``) and is never logged,
echoed, or included in an exception message. Response bodies are never
surfaced either, since they could echo request headers.

TTS calls are logged to ``logs/tts_requests.jsonl`` (not ``requests.jsonl``)
so they do not count against the Gemini daily quota in ``core/quota.py``.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import time
from typing import Any

from core.config import AppConfig
from core.emoji import strip_emoji
from core.telemetry import log_request

FISH_TTS_URL = "https://api.fish.audio/v1/tts"
ENV_FISH_KEY = "FISH_API_KEY"
KEYRING_SERVICE = "fish-audio"
KEYRING_USERNAME = "api_key"
RATE_LIMIT_BACKOFF_S = 1.5
DEFAULT_TTS_LOG = Path("logs/tts_requests.jsonl")


class TTSError(RuntimeError):
    """TTS request failed. The message carries only an HTTP status or error type."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class TTSRateLimited(TTSError):
    """HTTP 429 twice in a row."""


class MissingTTSKeyError(TTSError):
    """Neither FISH_API_KEY nor the keyring entry is set."""


def resolve_fish_key() -> str:
    env_key = os.environ.get(ENV_FISH_KEY, "").strip()
    if env_key:
        return env_key
    try:
        import keyring

        stored = keyring.get_password(KEYRING_SERVICE, KEYRING_USERNAME)
        if stored and stored.strip():
            return stored.strip()
    except Exception:  # noqa: BLE001
        pass
    raise MissingTTSKeyError(
        "Fish Audio API key not found. Provide it via either:\n"
        f"  1. Environment variable {ENV_FISH_KEY}\n"
        f"  2. OS keyring: keyring.set_password('{KEYRING_SERVICE}', '{KEYRING_USERNAME}', 'YOUR_KEY')"
    )


class FishTTS:
    """``await FishTTS(config).synthesize(text)`` -> MP3 bytes."""

    def __init__(
        self,
        config: AppConfig,
        *,
        session: Any | None = None,
        url: str = FISH_TTS_URL,
        log_path: Path | str = DEFAULT_TTS_LOG,
        sleep: Any = asyncio.sleep,
    ) -> None:
        self.config = config
        self._session = session  # injected (tests) or created lazily
        self._owns_session = session is None
        self.url = url
        self.log_path = Path(log_path)
        self._sleep = sleep

    async def _get_session(self) -> Any:
        if self._session is None:
            import aiohttp

            self._session = aiohttp.ClientSession()
        return self._session

    async def close(self) -> None:
        if self._owns_session and self._session is not None:
            await self._session.close()
            self._session = None

    def _headers(self, key: str) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "model": self.config.tts.model,
        }

    def _body(self, text: str) -> dict[str, str]:
        body = {"text": text, "format": self.config.tts.format or "mp3"}
        if self.config.tts.voice_id.strip():
            body["reference_id"] = self.config.tts.voice_id.strip()
        return body

    def _log(self, start: float, ok: bool, error: str | None) -> None:
        log_request(
            provider="fish",
            model=self.config.tts.model,
            est_input_tokens=0,
            latency_ms=(time.perf_counter() - start) * 1000.0,
            ok=ok,
            error=error,
            path=self.log_path,
            source="tts",
        )

    async def synthesize(self, text: str) -> bytes:
        """POST the text without emoji (inline ``[bracket]`` cues are intended) and return audio bytes."""
        import aiohttp

        text = strip_emoji(text)

        key = resolve_fish_key()
        session = await self._get_session()
        timeout = aiohttp.ClientTimeout(total=self.config.tts.timeout_s)
        start = time.perf_counter()

        for attempt in range(2):
            try:
                async with session.post(
                    self.url, headers=self._headers(key), json=self._body(text), timeout=timeout
                ) as resp:
                    status = int(resp.status)
                    if status == 200:
                        audio = await resp.read()
                        self._log(start, True, None)
                        return audio
            except asyncio.CancelledError:
                raise
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
                self._log(start, False, type(exc).__name__)
                raise TTSError(f"Fish Audio TTS network error: {type(exc).__name__}") from None

            if status == 429 and attempt == 0:
                await self._sleep(RATE_LIMIT_BACKOFF_S)
                continue
            if status == 429:
                self._log(start, False, "rate_limited_429")
                raise TTSRateLimited("Fish Audio TTS rate limited (HTTP 429).", status=429)
            self._log(start, False, f"http_{status}")
            raise TTSError(f"Fish Audio TTS failed (HTTP {status}).", status=status)

        raise TTSError("Fish Audio TTS failed.")  # unreachable
