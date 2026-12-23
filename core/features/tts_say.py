"""``POST /tts/say``: a text in Neuro's voice, as MP3 bytes. Used by the bot's ``/say``.

An error is ``{"error": "<code>", "message": "<text for the user>"}`` with a status of its own, which the bot's
``post_for_audio`` understands. The message never holds the text of an exception. ``FishTTS`` logs each request.
"""

from __future__ import annotations

import sys
from typing import Any

from aiohttp import web

from core.emoji import strip_emoji
from core.features._registry import FeatureContext, Route
from core.tts import MissingTTSKeyError, TTSError, TTSRateLimited

NO_TEXT = "Give me something to say."
EMOJI_ONLY = "I can't say that out loud: there are only emoji in it."
NO_TTS = "I have no voice right now: text-to-speech isn't set up in the companion service."
NO_KEY = "I have no voice yet: no Fish Audio key is set up on the companion service."
RATE_LIMITED = "Fish Audio is rate limiting me. Try again in a bit."
FAILED = "Fish Audio couldn't make that audio. Try again in a moment."


class SayError(Exception):
    """Something the user should hear about."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(code)
        self.status, self.code, self.message = status, code, message


def clean_text(raw: Any, max_chars: int) -> str:
    """The trimmed text. Raises SayError if it is empty, too long, or has nothing to say."""
    text = raw.strip() if isinstance(raw, str) else ""
    if not text:
        raise SayError(400, "empty_text", NO_TEXT)
    if len(text) > max_chars:
        raise SayError(400, "text_too_long", f"That's too long: {len(text)} characters, and I say at most {max_chars}.")
    if not strip_emoji(text).strip():
        raise SayError(400, "nothing_to_say", EMOJI_ONLY)
    return text


class TTSSay:
    def __init__(self, ctx: FeatureContext) -> None:
        self._ctx = ctx

    def routes(self) -> list[Route]:
        return [Route("POST", "/tts/say", self._route)]  # GET /tts/{id} is the service's own

    async def say(self, raw: Any) -> bytes:
        """The MP3 of the text. Raises SayError."""
        text = clean_text(raw, self._ctx.config.tts_say.max_chars)
        if self._ctx.tts is None:
            raise SayError(503, "tts_unavailable", NO_TTS)
        try:
            audio = await self._ctx.tts.synthesize(text)
        except TTSRateLimited:
            raise SayError(503, "tts_rate_limited", RATE_LIMITED) from None
        except MissingTTSKeyError:
            raise SayError(500, "tts_key_missing", NO_KEY) from None
        except Exception as exc:  # noqa: BLE001 - the user hears about it, whatever it is
            if not isinstance(exc, TTSError):  # those are in the TTS log
                print(f"companion service: /tts/say failed ({type(exc).__name__})", file=sys.stderr)
            raise SayError(502, "tts_failed", FAILED) from None
        if not audio:
            raise SayError(502, "tts_failed", FAILED)
        return audio

    async def _route(self, request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except ValueError:
            body = None
        try:
            audio = await self.say(body.get("text") if isinstance(body, dict) else None)
        except SayError as exc:
            return web.json_response({"error": exc.code, "message": exc.message}, status=exc.status)
        return web.Response(body=audio, content_type="audio/mpeg")


def setup(ctx: FeatureContext) -> TTSSay:
    return TTSSay(ctx)
