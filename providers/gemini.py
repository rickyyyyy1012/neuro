"""Gemini API provider using the google-genai SDK."""

from __future__ import annotations

import asyncio
import copy
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Sequence
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import socket
import threading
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
MAX_NETWORK_RETRIES = 2  # a lost connection, or no answer in time
NETWORK_PAUSE_S = 2.0  # before the second of them
MAX_OFFLINE_PAUSE_S = 8.0  # without any connection it goes on, with longer and longer pauses, for as long as an answer may take
MAX_INVALID_JSON_RETRIES = 1  # same request, same model
MAX_SERVER_ERROR_RETRIES = 2  # 5xx: first on the other model, then once more on the first one
SERVER_ERROR_PAUSE_S = 1.0  # before the second of them
SNIPPET_CHARS = 120

# Without these a request waits forever, and with it every later message. Google refuses a limit under 10 s.
REQUEST_TIMEOUT_S = 30.0  # one request
ANSWER_TIMEOUT_S = 60.0  # one answer, with its retries
TURN_TIMEOUT_S = 90.0  # all answers of a turn with tools; must end well before the service gives up on the turn
BACKGROUND_TIMEOUT_S = 120.0  # one request that writes a lot, while nobody waits
BACKGROUND_ANSWER_TIMEOUT_S = 300.0  # and with its retries
BACKGROUND_SOURCES = frozenset({"consolidation", "sorting", "reflection", "summary", "diary", "brief", "episode"})

# A request takes about 2 s, but one in ten waits much longer at Google. By then the other model is asked too, and the first
# answer counts. By the log of 500 turns that costs one more request in eight turns, and makes the slowest 1% 10 s instead of 18 s.
HEDGE_AFTER_S = 7.0
HEDGED_SOURCES = frozenset({"chat", "search", "doc"})  # the user is waiting

REFUSALS = frozenset({"SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "RECITATION", "MODEL_ARMOR"})

_STREAM_END = object()


class GeminiError(RuntimeError):
    """Typed error raised by GeminiProvider on API or network failures."""


class GeminiRateLimitError(GeminiError):
    """Raised when every model answers HTTP 429 (quota exhausted). The same model is never asked again."""


class GeminiBlockedError(GeminiError):
    """Raised when Gemini's own filters stop the message or the answer."""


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


def _http_code(exc: BaseException) -> int | None:
    for attr in ("code", "status_code"):
        if isinstance(value := getattr(exc, attr, None), int):
            return value
    return None


def _is_rate_limit_error(exc: BaseException) -> bool:
    if (code := _http_code(exc)) is not None:
        return code == 429
    msg = str(exc).upper()
    return "429" in msg or "RESOURCE_EXHAUSTED" in msg


def _is_transient_network_error(exc: BaseException) -> bool:
    if isinstance(exc, (OSError, TimeoutError, ConnectionError)):
        return True
    # Of the base classes too: httpx's ReadError and RemoteProtocolError (a lost connection) are TransportErrors.
    names = " ".join(cls.__name__ for cls in type(exc).__mro__).lower()
    return any(token in names for token in ("timeout", "connect", "network", "transport"))


def _never_connected(exc: BaseException) -> bool:
    """The request never got out, so it cost no quota: the network is down, or the name was not found."""
    if isinstance(exc, (ConnectionRefusedError, socket.gaierror)):
        return True
    return any(cls.__name__ in ("ConnectError", "ConnectTimeout") for cls in type(exc).__mro__)


def _is_server_error(exc: BaseException) -> bool:
    """HTTP 5xx from the API (google.genai.errors.ServerError or anything with a 5xx code)."""
    if (code := _http_code(exc)) is not None:
        return 500 <= code <= 599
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


def _short_error(exc: BaseException) -> str:
    if _is_rate_limit_error(exc):
        return "rate_limited_429"
    code = _http_code(exc)
    return type(exc).__name__ if code is None else f"{type(exc).__name__} {code}"


def _why_it_stopped(response: Any) -> str:
    """The finish reason (``STOP``, ``MAX_TOKENS``, ...), or ``BLOCKED_...`` if the prompt was refused. "" if unknown."""
    if reason := getattr(getattr(response, "prompt_feedback", None), "block_reason", None):
        return f"BLOCKED_{getattr(reason, 'name', reason)}"
    candidates = getattr(response, "candidates", None)
    reason = getattr(candidates[0], "finish_reason", None) if candidates else None
    return str(getattr(reason, "name", reason) or "")


def _was_refused(reason: str) -> bool:
    return reason in REFUSALS or reason.startswith("BLOCKED_")


def _token_counts(response: Any) -> dict[str, int]:
    """What Google counted. The thinking is not in ``output``."""
    usage = getattr(response, "usage_metadata", None)
    fields = {"prompt": "prompt_token_count", "cached": "cached_content_token_count",
              "thoughts": "thoughts_token_count", "output": "candidates_token_count"}
    return {name: count for name, field in fields.items() if isinstance(count := getattr(usage, field, None), int)}


@dataclass(eq=False)
class _Request:
    """One request on its way."""

    model: str
    number: int  # of this answer, from 1
    hedge: bool = False
    started: float = field(default_factory=time.perf_counter)


def _with_timeout(config: Any, seconds: float) -> Any:
    """The limit is Google's too (it answers 504 then), so that a request nobody waits for any more ends there as well."""
    from google.genai import types

    return config.model_copy(update={"http_options": types.HttpOptions(timeout=int(seconds * 1000))})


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
        self._client_key: str | None = None  # the key that it was made with; None for one that was passed in
        self._client_lock = threading.Lock()
        self._usage = DailyUsage(self._log_path)
        self._overtaken: set[asyncio.Task[Any]] = set()  # requests whose answer is no longer needed

    async def _models(self) -> tuple[str, str, bool]:
        """The model for the next request, the one to try when that fails, and whether that has requests left today.

        They swap near the daily limit of the default.
        """
        default, fallback = self._config.model.default, self._config.model.fallback or self._config.model.default
        used = await asyncio.to_thread(self._usage.today)
        model = model_now(self._config, used)
        other = default if model != default else fallback
        return model, other, used.get(other, 0) < self._config.quota.daily_limit

    def update_config(self, config: AppConfig) -> None:
        """Hot-reload runtime configuration (model, fallback, thinking_level, budget), and the key if there is another one now."""
        self._config = config
        if self._client_key is None:
            return
        try:
            key = resolve_api_key()
        except MissingAPIKeyError:  # or the store cannot be read now: the client that works stays
            return
        with self._client_lock:
            if key != self._client_key:
                self._client = self._client_key = None  # the next request makes a new one; one that runs keeps its own

    async def warm_up(self) -> None:
        """Load the SDK and the key now, so that the first message does not wait for it. Problems show up there."""
        try:
            await asyncio.to_thread(self._get_client)
        except Exception:  # noqa: BLE001
            pass

    def _get_client(self) -> Any:
        """Takes about a second the first time, so call it in a thread."""
        with self._client_lock:
            if self._client is None:
                api_key = resolve_api_key()
                from google import genai

                self._client = genai.Client(api_key=api_key)
                self._client_key = api_key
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

        client = await asyncio.to_thread(self._get_client)
        gen_config = _with_timeout(self._build_generate_config(system), BACKGROUND_TIMEOUT_S)
        model, other, _ = await self._models()
        retried = False

        while True:
            request = _Request(model, 2 if retried else 1)
            begun = False  # what was shown cannot be taken back, so from then on nothing is tried again
            last = None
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
                    last = chunk
                    text = getattr(chunk, "text", None)
                    if text:
                        begun = True
                        yield text
                self._log(request, est_tokens, None, response=last)
                return
            except (asyncio.CancelledError, GeneratorExit) as exc:  # nobody reads on, but Google has counted the request
                self._log(request, est_tokens, _short_error(exc), response=last)
                raise
            except Exception as exc:  # noqa: BLE001
                limited = _is_rate_limit_error(exc)
                again = not begun and not retried and (
                    model != other if limited else _is_transient_network_error(exc) or _is_server_error(exc))
                self._log(request, est_tokens, _short_error(exc) + (" (retrying)" if again else ""))
                if again:
                    retried, model = True, other
                    continue
                if limited:
                    raise GeminiRateLimitError("Gemini API rate limit exceeded (429).") from exc
                raise GeminiError(f"Gemini request failed: {_short_error(exc)}") from exc

    def _log(
        self,
        request: _Request,
        est_tokens: int,
        error: str | None,
        *,
        response: Any = None,
        source: str = "chat",
        tool_rounds: int | None = None,
        thinking: str | None = None,
        unused: bool = False,
    ) -> None:
        """One line for one request, with its own time (until 2026-12-25 it was the time since the first attempt)."""
        details: dict[str, Any] = {"thinking": (thinking or self._config.model.thinking_level).strip().upper()}
        if tokens := _token_counts(response):
            details["tokens"] = tokens
        if (reason := _why_it_stopped(response)) not in ("", "STOP"):
            details["finish"] = reason
        if request.number > 1:
            details["attempt"] = request.number
        if request.hedge:
            details["hedge"] = True
        if unused:
            details["unused"] = True
        log_request(
            provider=self.name, model=request.model, est_input_tokens=est_tokens,
            latency_ms=(time.perf_counter() - request.started) * 1000.0,
            ok=error is None, error=error, path=self._log_path, source=source, tool_rounds=tool_rounds, details=details,
        )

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
        A model that answers 429 is not asked again, but the other one has a limit of its own. A lost connection or a
        5xx (the model is overloaded) goes to the other one at once, and if that fails too, back to the first after a
        pause. Without a connection it is tried until the time is up. An unparseable response (plain text, broken JSON) is retried once with the same request and model, with
        twice the tokens if it was cut off, or on the other model if Gemini's filters stopped it. While the user waits
        (``HEDGED_SOURCES``) the other model is asked as well after ``HEDGE_AFTER_S``. The text is parsed leniently
        (```json fences, prose around the object). The final invalid-JSON error
        carries a short snippet of the response. Every request is logged with ``source``.
        ``max_output_tokens`` replaces ``[companion] max_output_tokens``, which is meant for a chat reply,
        and ``thinking_level`` replaces the one of ``[model]``.
        """
        if image is not None:
            contents = attach_image(contents, image)

        return await self._generate(
            system_instruction, contents,
            lambda: self._build_json_config(system_instruction, schema, max_output_tokens, thinking_level=thinking_level),
            _read_json, source=source, unusable="invalid_json", thinking_level=thinking_level,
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
        before = len(contents) - 1  # of the message that is answered
        turn_ends = time.perf_counter() + TURN_TIMEOUT_S
        for done in range(max_rounds + 1):
            may_call = done < max_rounds
            answer = await self._generate(
                system_instruction, contents,
                lambda: self._build_json_config(system_instruction, schema, None, declarations, may_call=may_call),
                _read_json_or_calls if may_call else _read_json,
                source=source, unusable="invalid_json", tool_rounds=done, turn_ends=turn_ends,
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
            # A tool may have changed something by now, so its results must not make the turn fail: the oldest messages make room.
            budget = self._config.model.max_prompt_tokens
            while before > 0 and _estimate_contents_tokens(contents, system_instruction) > budget:
                del contents[0]
                before -= 1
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
        thinking_level: str | None = None,
        turn_ends: float | None = None,
    ) -> Any:
        """The call and its retries. ``read`` gives what the caller wants of a response, or None if it is unusable."""
        est_tokens = _estimate_contents_tokens(contents, system_instruction)
        max_prompt_tokens = self._config.model.max_prompt_tokens
        if est_tokens > max_prompt_tokens:
            raise PromptBudgetExceeded(
                f"Estimated input tokens ({est_tokens}) exceed budget ({max_prompt_tokens})."
            )

        client = await asyncio.to_thread(self._get_client)
        in_background = source in BACKGROUND_SOURCES
        gen_config = _with_timeout(build_config(), BACKGROUND_TIMEOUT_S if in_background else REQUEST_TIMEOUT_S)
        first, other, other_has_quota = await self._models()
        may_hedge = source in HEDGED_SOURCES and other != first and other_has_quota
        started = time.perf_counter()
        give_up_at = started + (BACKGROUND_ANSWER_TIMEOUT_S if in_background else ANSWER_TIMEOUT_S)
        if turn_ends is not None:
            give_up_at = min(give_up_at, turn_ends)
        if started >= give_up_at:  # the tools took all the time
            raise GeminiError("Gemini did not answer in time")
        sent = network_retries = offline_retries = server_retries = invalid_retries = 0
        token_limit = gen_config.max_output_tokens
        refused: set[str] = set()  # by a 429
        running: dict[asyncio.Task[Any], _Request] = {}

        def send(model: str, *, hedge: bool = False) -> None:
            nonlocal sent
            sent += 1
            task = asyncio.create_task(asyncio.to_thread(
                client.models.generate_content, model=model, contents=contents, config=gen_config))
            running[task] = _Request(model, sent, hedge)

        def log(request: _Request, error: str | None, response: Any = None, *, unused: bool = False) -> None:
            self._log(request, est_tokens, error, response=response, source=source, tool_rounds=tool_rounds,
                      thinking=thinking_level, unused=unused)

        def log_overtaken(task: asyncio.Task[Any], request: _Request) -> None:
            self._overtaken.discard(task)
            exc = asyncio.CancelledError() if task.cancelled() else task.exception()
            log(request, _short_error(exc) if exc else None, None if exc else task.result(), unused=True)

        send(first)
        try:
            while True:
                hedge_at = min(r.started for r in running.values()) + HEDGE_AFTER_S if may_hedge else give_up_at
                until = min(hedge_at, give_up_at)
                done, _ = await asyncio.wait(
                    running, timeout=max(0.0, until - time.perf_counter()), return_when=asyncio.FIRST_COMPLETED)
                if not done:
                    if until == give_up_at:
                        raise GeminiError("Gemini did not answer in time")
                    may_hedge = False
                    busy = {r.model for r in running.values()}
                    if spare := [m for m in (first, other) if m not in busy | refused]:
                        send(spare[0], hedge=True)
                    continue

                task = min(done, key=lambda t: running[t].number)
                request = running.pop(task)
                response, pause, elsewhere = None, 0.0, True  # elsewhere: on the other model
                if (exc := task.exception()) is None:
                    response = task.result()
                    value, reason = read(response), _why_it_stopped(response)
                    cut_off, elsewhere = reason == "MAX_TOKENS", _was_refused(reason)
                    again = invalid_retries < MAX_INVALID_JSON_RETRIES
                    # JSON that can be read is complete, but a text may end anywhere.
                    if value is not None and not (cut_off and again and isinstance(value, TextAnswer)):
                        log(request, None, response)
                        return value
                    text = getattr(response, "text", None)
                    snippet = response_snippet(text if isinstance(text, str) else None)
                    problem, tail = unusable, f": {snippet}"
                    failure = GeminiError(f"{complaint}: {snippet}")
                    if elsewhere:
                        failure = GeminiBlockedError(f"Gemini's filters stopped this ({reason})")
                    elif cut_off:
                        failure = GeminiError(f"Gemini's answer was cut off at {token_limit * (1 + invalid_retries)} tokens: {snippet}")
                        if again:
                            more = {"max_output_tokens": token_limit * 2}
                            gen_config = gen_config.model_copy(update=more)
                else:
                    problem, tail = _short_error(exc), ""
                    failure = GeminiError(f"Gemini request failed: {problem}")
                    if _is_rate_limit_error(exc):
                        refused.add(request.model)
                        again = bool({first, other} - refused)
                        failure = GeminiRateLimitError("Gemini API rate limit exceeded (429).")
                    elif _never_connected(exc):
                        offline_retries += 1
                        if offline_retries > 1:
                            pause = min(MAX_OFFLINE_PAUSE_S, NETWORK_PAUSE_S * 2 ** (offline_retries - 2))
                        again = time.perf_counter() + pause < give_up_at
                    elif _is_transient_network_error(exc):
                        network_retries += 1
                        again = network_retries <= MAX_NETWORK_RETRIES
                        pause = NETWORK_PAUSE_S if network_retries > 1 else 0.0
                    elif _is_server_error(exc):
                        server_retries += 1
                        again = server_retries <= MAX_SERVER_ERROR_RETRIES
                        pause = SERVER_ERROR_PAUSE_S if server_retries > 1 else 0.0
                    else:
                        again = False
                log(request, f"{problem}{' (retrying)' if again or running else ''}{tail}", response)
                if running:  # the other model may still answer
                    continue
                if not again:
                    raise failure from exc
                if exc is None:  # counted only now: if the other model was still running, nothing was sent again
                    invalid_retries += 1
                await asyncio.sleep(pause)
                usable = [model for model in (first, other) if model not in refused]
                send(next((model for model in usable if (model != request.model) == elsewhere), usable[0]))
        finally:
            for task, request in running.items():
                self._overtaken.add(task)
                task.add_done_callback(lambda t, r=request: log_overtaken(t, r))
