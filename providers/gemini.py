"""Gemini API provider using the google-genai SDK."""

from __future__ import annotations

import asyncio
import copy
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Sequence
import json
import os
from pathlib import Path
import time
from typing import Any, NamedTuple

from core.config import AppConfig
from core.keys import stored_secret
from core.quota import model_now
from core.telemetry import DEFAULT_REQUESTS_LOG, DailyUsage, log_request
from providers.base import LLMProvider, Message

KEYRING_SERVICE = "neuro-chat"
KEYRING_USERNAME = "api_key"
ENV_API_KEY = "GEMINI_API_KEY"
MAX_NETWORK_RETRIES = 1
MAX_INVALID_JSON_RETRIES = 1  # same request, same model
MAX_SERVER_ERROR_RETRIES = 2  # 5xx: first on the other model, then once more on the first one; 429 is never retried
SERVER_ERROR_PAUSE_S = 1.0  # before the second of them
SNIPPET_CHARS = 120

_STREAM_END = object()


class GeminiError(RuntimeError):
    """Typed error raised by GeminiProvider on API or network failures."""


class GeminiRateLimitError(GeminiError):
    """Raised on HTTP 429 / quota exhaustion. Never retried automatically."""


class PromptBudgetExceeded(GeminiError):
    """Raised when estimated input tokens exceed the configured prompt budget."""


class MissingAPIKeyError(GeminiError):
    """Raised when neither GEMINI_API_KEY nor keyring entry is present."""


class TextAnswer(NamedTuple):
    text: str


class ToolCalls(NamedTuple):
    """The model wants tools before it answers. ``content`` goes back as it came: it holds the thought signatures."""

    content: dict[str, Any]
    calls: list[Any]  # types.FunctionCall


RunTool = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]  # name, arguments -> result; must not raise


def resolve_api_key() -> str:
    """Resolve the Gemini API key without logging or exposing it.

    Resolution order:
      1. Environment variable ``GEMINI_API_KEY``
      2. OS keyring entry (service ``"neuro-chat"``, username ``"api_key"``)
    """
    env_key = os.environ.get(ENV_API_KEY, "").strip()
    if env_key:
        return env_key

    if stored_key := stored_secret(KEYRING_SERVICE, KEYRING_USERNAME):
        return stored_key

    raise MissingAPIKeyError(
        "Gemini API key not found. Provide it via either:\n"
        f"  1. Environment variable {ENV_API_KEY}\n"
        f"  2. OS keyring: keyring.set_password('{KEYRING_SERVICE}', '{KEYRING_USERNAME}', 'YOUR_KEY')"
    )


def estimate_tokens(text: str) -> int:
    """Rough char/4 token estimate."""
    if not text:
        return 0
    return (len(text) + 3) // 4


def build_contents(messages: Sequence[Message]) -> list[dict[str, Any]]:
    """Build Gemini ``contents`` from conversation messages only.

    System prompts are passed separately via ``GenerateContentConfig.system_instruction``.
    """
    contents: list[dict[str, Any]] = []
    for message in messages:
        role = message.get("role", "user")
        gemini_role = "model" if role == "assistant" else "user"
        text = message.get("content", "")
        contents.append({"role": gemini_role, "parts": [{"text": text}]})
    return contents


def attach_image(contents: list[dict[str, Any]], image: tuple[bytes, str]) -> list[dict[str, Any]]:
    """Return a copy of ``contents`` with an inline image part appended to the last user turn.

    ``image`` is ``(bytes, mime_type)``. If there is no user turn, a new one is added.
    Pure dicts, so no SDK import is needed (the SDK validates ``inline_data`` itself).
    """
    data, mime_type = image
    out = copy.deepcopy(contents)
    part = {"inline_data": {"mime_type": mime_type, "data": data}}
    for item in reversed(out):
        if item.get("role") == "user":
            item.setdefault("parts", []).append(part)
            return out
    out.append({"role": "user", "parts": [part]})
    return out


def _estimate_contents_tokens(contents: Sequence[dict[str, Any]], system: str = "") -> int:
    total_chars = len(system)
    for item in contents:
        for part in item.get("parts", []):
            total_chars += len(str(part.get("text", "")))
            for key in ("function_call", "function_response"):
                if key in part:
                    total_chars += len(str(part[key]))
    return (total_chars + 3) // 4 if total_chars else 0


def _is_rate_limit_error(exc: Exception) -> bool:
    code = getattr(exc, "code", None)
    status_code = getattr(exc, "status_code", None)
    if code == 429 or status_code == 429:
        return True
    msg = str(exc).upper()
    return "429" in msg or "RESOURCE_EXHAUSTED" in msg


def _is_transient_network_error(exc: Exception) -> bool:
    if isinstance(exc, (OSError, TimeoutError, ConnectionError)):
        return True
    exc_type = type(exc).__name__.lower()
    if any(token in exc_type for token in ("timeout", "connect", "network", "transport")):
        return True
    return False


def _is_server_error(exc: Exception) -> bool:
    """HTTP 5xx from the API (google.genai.errors.ServerError or anything with a 5xx code)."""
    for attr in ("code", "status_code"):
        value = getattr(exc, attr, None)
        if isinstance(value, int) and 500 <= value <= 599:
            return True
    return type(exc).__name__ == "ServerError"


def _strip_fence(text: str) -> str:
    t = text.strip()
    if t.startswith("```"):
        t = t[3:]
        if t[:4].lower() == "json":
            t = t[4:]
        t = t.lstrip()
    if t.endswith("```"):
        t = t[:-3].rstrip()
    return t


def parse_json_object(text: str | None) -> dict[str, Any] | None:
    """Model text -> a JSON object, tolerating a ```json fence and prose around the object."""
    if not text:
        return None
    body = _strip_fence(text)
    for candidate in (body, body[body.find("{") : body.rfind("}") + 1] if "{" in body else ""):
        if not candidate:
            continue
        try:
            value = json.loads(candidate)
        except (TypeError, ValueError):
            continue
        if isinstance(value, dict):
            return value
    return None


def _read_json(response: Any) -> dict[str, Any] | None:
    parsed = getattr(response, "parsed", None)
    text = getattr(response, "text", None)
    if not isinstance(parsed, dict):
        parsed = parse_json_object(text if isinstance(text, str) else None)
    return parsed if isinstance(parsed, dict) else None


def _read_json_or_calls(response: Any) -> dict[str, Any] | ToolCalls | None:
    calls = getattr(response, "function_calls", None)
    if calls:
        return ToolCalls(response.candidates[0].content.model_dump(exclude_none=True), list(calls))
    return _read_json(response)


def response_snippet(text: str | None, limit: int = SNIPPET_CHARS) -> str:
    """First ``limit`` chars of a response, on one line, for error messages and telemetry."""
    flat = " ".join(str(text or "").split())
    return flat[:limit] + ("…" if len(flat) > limit else "") if flat else "(empty)"


def _short_error(exc: Exception) -> str:
    if _is_rate_limit_error(exc):
        return "rate_limited_429"
    return f"{type(exc).__name__}"


def _next_chunk(iterator: Iterator[Any]) -> Any:
    return next(iterator, _STREAM_END)


class GeminiProvider(LLMProvider):
    """Streaming LLM provider backed by the google-genai SDK."""

    name: str = "gemini"

    def __init__(
        self,
        config: AppConfig,
        *,
        client: Any | None = None,
        log_path: Path | str | None = None,
    ) -> None:
        self._config = config
        self._log_path = Path(log_path) if log_path is not None else Path(
            config.paths.requests_log or DEFAULT_REQUESTS_LOG
        )
        self._client = client
        self._usage = DailyUsage(self._log_path)

    async def _models(self) -> tuple[str, str]:
        """The model for the next request, and the one to try when that fails. They swap near the daily limit of the default."""
        default, fallback = self._config.model.default, self._config.model.fallback or self._config.model.default
        model = model_now(self._config, await asyncio.to_thread(self._usage.today))
        return model, default if model != default else fallback

    def update_config(self, config: AppConfig) -> None:
        """Hot-reload runtime configuration (model, fallback, thinking_level, budget)."""
        self._config = config

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        api_key = resolve_api_key()
        from google import genai

        self._client = genai.Client(api_key=api_key)
        return self._client

    def _build_generate_config(self, system: str) -> Any:
        from google.genai import types

        level_name = self._config.model.thinking_level.strip().upper()
        thinking_level = types.ThinkingLevel[level_name]
        return types.GenerateContentConfig(
            system_instruction=system or None,
            thinking_config=types.ThinkingConfig(thinking_level=thinking_level),
        )

    async def stream_chat(
        self,
        messages: Sequence[Message],
        system: str,
    ) -> AsyncIterator[str]:
        contents = build_contents(messages)
        est_tokens = _estimate_contents_tokens(contents, system)
        max_prompt_tokens = self._config.model.max_prompt_tokens
        if est_tokens > max_prompt_tokens:
            raise PromptBudgetExceeded(
                f"Estimated input tokens ({est_tokens}) exceed budget ({max_prompt_tokens})."
            )

        client = self._get_client()
        gen_config = self._build_generate_config(system)
        model, _ = await self._models()
        start = time.perf_counter()
        attempt = 0

        while True:
            try:
                stream = await asyncio.to_thread(
                    client.models.generate_content_stream,
                    model=model,
                    contents=contents,
                    config=gen_config,
                )
                iterator = iter(stream)
                while True:
                    chunk = await asyncio.to_thread(_next_chunk, iterator)
                    if chunk is _STREAM_END:
                        break
                    text = getattr(chunk, "text", None)
                    if text:
                        yield text

                latency_ms = (time.perf_counter() - start) * 1000.0
                log_request(
                    provider=self.name,
                    model=model,
                    est_input_tokens=est_tokens,
                    latency_ms=latency_ms,
                    ok=True,
                    error=None,
                    path=self._log_path,
                )
                return
            except Exception as exc:  # noqa: BLE001
                if _is_rate_limit_error(exc):
                    latency_ms = (time.perf_counter() - start) * 1000.0
                    log_request(
                        provider=self.name,
                        model=model,
                        est_input_tokens=est_tokens,
                        latency_ms=latency_ms,
                        ok=False,
                        error=_short_error(exc),
                        path=self._log_path,
                    )
                    raise GeminiRateLimitError("Gemini API rate limit exceeded (429).") from exc

                if _is_transient_network_error(exc) and attempt < MAX_NETWORK_RETRIES:
                    attempt += 1
                    continue

                latency_ms = (time.perf_counter() - start) * 1000.0
                log_request(
                    provider=self.name,
                    model=model,
                    est_input_tokens=est_tokens,
                    latency_ms=latency_ms,
                    ok=False,
                    error=_short_error(exc),
                    path=self._log_path,
                )
                raise GeminiError(f"Gemini request failed: {_short_error(exc)}") from exc

    # ------------------------------------------------------------ JSON mode

    def _build_json_config(
        self,
        system_instruction: str,
        schema: Any,
        max_output_tokens: int | None = None,
        declarations: Sequence[dict[str, Any]] = (),
        *,
        may_call: bool = True,
        thinking_level: str | None = None,
    ) -> Any:
        from google.genai import types

        tools: dict[str, Any] = {}
        if declarations:
            mode = types.FunctionCallingConfigMode.AUTO if may_call else types.FunctionCallingConfigMode.NONE
            tools = {
                "tools": [types.Tool(function_declarations=[types.FunctionDeclaration(**d) for d in declarations])],
                "tool_config": types.ToolConfig(function_calling_config=types.FunctionCallingConfig(mode=mode)),
                "automatic_function_calling": types.AutomaticFunctionCallingConfig(disable=True),
            }

        level_name = (thinking_level or self._config.model.thinking_level).strip().upper()
        return types.GenerateContentConfig(
            system_instruction=system_instruction or None,
            response_mime_type="application/json",
            response_schema=schema,
            thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel[level_name]),
            max_output_tokens=max_output_tokens or self._config.companion.max_output_tokens,
            **tools,
        )

    async def generate_json(
        self,
        system_instruction: str,
        contents: list[dict[str, Any]],
        schema: Any,
        image: tuple[bytes, str] | None = None,
        *,
        source: str = "chat",
        max_output_tokens: int | None = None,
        thinking_level: str | None = None,
    ) -> dict[str, Any]:
        """One non-streaming structured-output call; returns the parsed JSON object.

        ``contents`` is Gemini-format (``{"role": "user"|"model", "parts": [...]}``).
        The model is ``[model] default``, or near its daily limit the fallback (``core.quota.model_now``).
        429 is never retried; a transient network error is retried once, on the other of the two
        models. A 5xx means that a model is overloaded, so it goes to the other one
        at once, and if that fails too, back to the first after a second. An unparseable response (truncated
        JSON, plain text) is retried once with the same request and model. The text is
        parsed leniently (```json fences, prose around the object). The final invalid-JSON error
        carries a short snippet of the response. Every attempt outcome is logged with ``source``.
        ``max_output_tokens`` replaces ``[companion] max_output_tokens``, which is meant for a chat reply,
        and ``thinking_level`` replaces the one of ``[model]``.
        """
        if image is not None:
            contents = attach_image(contents, image)

        return await self._generate(
            system_instruction, contents,
            lambda: self._build_json_config(system_instruction, schema, max_output_tokens, thinking_level=thinking_level),
            _read_json, source=source, unusable="invalid_json",
            complaint="Gemini returned a response that is not a JSON object",
        )

    async def generate_json_with_tools(
        self,
        system_instruction: str,
        contents: list[dict[str, Any]],
        schema: Any,
        declarations: Sequence[dict[str, Any]],
        run_tool: RunTool,
        *,
        max_rounds: int,
        source: str = "chat",
    ) -> dict[str, Any]:
        """``generate_json``, but the model may first ask for tools, at most ``max_rounds`` times.

        Every request carries both the tools and the schema (Gemini 3 takes them together): an answer is either function
        calls or the final JSON. After the last round the tools are switched off, because a model can go on asking for the
        same one. So a turn costs 1 to ``max_rounds`` + 1 requests, each one logged with the ``tool_rounds`` before it.
        ``declarations`` are keyword arguments of ``types.FunctionDeclaration``.
        """
        contents = list(contents)
        for done in range(max_rounds + 1):
            may_call = done < max_rounds
            answer = await self._generate(
                system_instruction, contents,
                lambda: self._build_json_config(system_instruction, schema, None, declarations, may_call=may_call),
                _read_json_or_calls if may_call else _read_json,
                source=source, unusable="invalid_json", tool_rounds=done,
                complaint="Gemini returned a response that is not a JSON object",
            )
            if not isinstance(answer, ToolCalls):
                return answer
            contents.append(answer.content)
            parts = []
            for call in answer.calls:  # one after the other: the memory's database belongs to this thread
                response = {"name": call.name, "response": await run_tool(str(call.name), dict(call.args or {}))}
                parts.append({"function_response": {"id": call.id, **response} if call.id else response})
            contents.append({"role": "user", "parts": parts})
        raise AssertionError("the last round has no tools")

    async def generate_text(
        self,
        system_instruction: str,
        contents: list[dict[str, Any]],
        *,
        source: str,
        max_output_tokens: int | None = None,
    ) -> TextAnswer:
        """One non-streaming plain-text call, with the errors and retries of ``generate_json``."""

        def config() -> Any:
            from google.genai import types

            level_name = self._config.model.thinking_level.strip().upper()
            return types.GenerateContentConfig(
                system_instruction=system_instruction or None,
                thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel[level_name]),
                max_output_tokens=max_output_tokens or self._config.companion.max_output_tokens,
            )

        def read(response: Any) -> TextAnswer | None:
            text = getattr(response, "text", None)
            text = text.strip() if isinstance(text, str) else ""
            return TextAnswer(text) if text else None

        return await self._generate(
            system_instruction, contents, config, read, source=source, unusable="empty_response",
            complaint="Gemini returned an empty response",
        )

    async def _generate(
        self,
        system_instruction: str,
        contents: list[dict[str, Any]],
        build_config: Callable[[], Any],
        read: Callable[[Any], Any],
        *,
        source: str,
        unusable: str,
        complaint: str,
        tool_rounds: int | None = None,
    ) -> Any:
        """The call and its retries. ``read`` gives what the caller wants of a response, or None if it is unusable."""
        est_tokens = _estimate_contents_tokens(contents, system_instruction)
        max_prompt_tokens = self._config.model.max_prompt_tokens
        if est_tokens > max_prompt_tokens:
            raise PromptBudgetExceeded(
                f"Estimated input tokens ({est_tokens}) exceed budget ({max_prompt_tokens})."
            )

        client = self._get_client()
        gen_config = build_config()
        first, other = await self._models()
        model = first
        start = time.perf_counter()
        attempt = 0
        server_retries = 0
        invalid_retries = 0

        def _log(ok: bool, error: str | None) -> None:
            log_request(
                provider=self.name,
                model=model,
                est_input_tokens=est_tokens,
                latency_ms=(time.perf_counter() - start) * 1000.0,
                ok=ok,
                error=error,
                path=self._log_path,
                source=source,
                tool_rounds=tool_rounds,
            )

        while True:
            try:
                response = await asyncio.to_thread(
                    client.models.generate_content,
                    model=model,
                    contents=contents,
                    config=gen_config,
                )
            except asyncio.CancelledError:  # nobody waits for it any more, but Google has it and counts it
                _log(False, "cancelled")
                raise
            except Exception as exc:  # noqa: BLE001
                if _is_rate_limit_error(exc):
                    _log(False, _short_error(exc))
                    raise GeminiRateLimitError("Gemini API rate limit exceeded (429).") from exc
                if _is_transient_network_error(exc) and attempt < MAX_NETWORK_RETRIES:
                    attempt += 1
                    model = other
                    continue
                if _is_server_error(exc) and server_retries < MAX_SERVER_ERROR_RETRIES:
                    server_retries += 1
                    _log(False, f"{_short_error(exc)} (retrying)")
                    if server_retries == 1:
                        model = other
                    else:
                        model = first
                        await asyncio.sleep(SERVER_ERROR_PAUSE_S)
                    continue
                _log(False, _short_error(exc))
                raise GeminiError(f"Gemini request failed: {_short_error(exc)}") from exc

            value = read(response)
            if value is not None:
                _log(True, None)
                return value
            text = getattr(response, "text", None)
            snippet = response_snippet(text if isinstance(text, str) else None)
            if invalid_retries < MAX_INVALID_JSON_RETRIES:
                invalid_retries += 1
                _log(False, f"{unusable} (retrying): {snippet}")
                continue
            _log(False, f"{unusable}: {snippet}")
            raise GeminiError(f"{complaint}: {snippet}")
