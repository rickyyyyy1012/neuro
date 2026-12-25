"""generate_json resilience (mocked SDK, no network): lenient parsing, one retry on invalid
JSON and on 5xx (the fallback, then the default), the other model on 429, and a response snippet in the final error."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from core.config import AppConfig, CompanionSection, ModelSection, load_config
from core.telemetry import DailyUsage
from providers.gemini import GeminiBlockedError, GeminiError, GeminiProvider, GeminiRateLimitError, parse_json_object

GOOD = {"reply": "hey", "mood_delta": {"energy": 0.1, "mischief": 0.0},
        "new_memory": None}
CONTENTS = [{"role": "user", "parts": [{"text": "a long voice transcript"}]}]


def _text(text: str | None) -> SimpleNamespace:
    return SimpleNamespace(parsed=None, text=text)


class _ServerError(Exception):
    code = 503


class _RL(Exception):
    code = 429


def _provider(tmp_path: Path, side_effect: Any) -> tuple[GeminiProvider, MagicMock, Path]:
    client = MagicMock()
    client.models.generate_content.side_effect = side_effect
    cfg = AppConfig(
        model=ModelSection(default="gemini-3.5-flash-lite", fallback="gemini-3.1-flash-lite", thinking_level="MINIMAL"),
        companion=CompanionSection(),
    )
    log = tmp_path / "requests.jsonl"
    return GeminiProvider(cfg, client=client, log_path=log), client, log


def _log(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines()]


def _models(client: MagicMock) -> list[str]:
    return [c.kwargs["model"] for c in client.models.generate_content.call_args_list]


def test_default_max_output_tokens_is_1024(tmp_path: Path) -> None:
    assert CompanionSection().max_output_tokens == 1024
    path = tmp_path / "config.toml"
    path.write_text("[companion]\nenabled = true\n", encoding="utf-8")
    assert load_config(path).companion.max_output_tokens == 1024


@pytest.mark.parametrize(
    "text",
    [
        json.dumps(GOOD),
        "```json\n" + json.dumps(GOOD) + "\n```",
        "```\n" + json.dumps(GOOD) + "```",
        "Sure! Here you go:\n" + json.dumps(GOOD) + "\nHope that helps.",
    ],
)
def test_parse_json_object_lenient(text: str) -> None:
    assert parse_json_object(text) == GOOD


@pytest.mark.parametrize("text", [None, "", "just words", '{"reply": "cut off', "[1, 2]", "```json\n```"])
def test_parse_json_object_rejects(text: str | None) -> None:
    assert parse_json_object(text) is None


async def test_truncated_json_retries_once_and_succeeds(tmp_path: Path) -> None:
    truncated = json.dumps(GOOD)[:40]
    provider, client, log = _provider(tmp_path, [_text(truncated), _text(json.dumps(GOOD))])
    assert await provider.generate_json("S", CONTENTS, None, source="chat") == GOOD
    assert _models(client) == ["gemini-3.5-flash-lite", "gemini-3.5-flash-lite"]  # same model
    entries = _log(log)
    assert [e["ok"] for e in entries] == [False, True]
    assert entries[0]["error"].startswith("invalid_json (retrying): {")


async def test_fenced_and_prose_wrapped_json_parse_without_retry(tmp_path: Path) -> None:
    provider, client, _ = _provider(tmp_path, [_text("```json\n" + json.dumps(GOOD) + "\n```")])
    assert await provider.generate_json("S", CONTENTS, None) == GOOD
    provider, client2, _ = _provider(tmp_path, [_text("Okay: " + json.dumps(GOOD) + " -- done")])
    assert await provider.generate_json("S", CONTENTS, None) == GOOD
    assert client.models.generate_content.call_count == 1 and client2.models.generate_content.call_count == 1


async def test_plain_text_twice_raises_with_snippet(tmp_path: Path) -> None:
    words = "I am not JSON at all, " * 20
    provider, client, log = _provider(tmp_path, [_text(words), _text(words)])
    with pytest.raises(GeminiError) as info:
        await provider.generate_json("S", CONTENTS, None, source="chat")
    message = str(info.value)
    assert "not a JSON object: I am not JSON at all," in message
    snippet = message.split("not a JSON object: ", 1)[1]
    assert len(snippet) <= 121 and snippet.endswith("…")
    assert client.models.generate_content.call_count == 2
    last = _log(log)[-1]
    assert last["ok"] is False and last["error"].startswith("invalid_json: I am not JSON")


@pytest.mark.parametrize("resp", [_text(""), _text(None), SimpleNamespace(parsed=None)])
async def test_empty_or_missing_text_is_invalid_json(tmp_path: Path, resp: Any) -> None:
    provider, client, log = _provider(tmp_path, [resp, resp])
    with pytest.raises(GeminiError, match=r"not a JSON object: \(empty\)"):
        await provider.generate_json("S", CONTENTS, None)
    assert client.models.generate_content.call_count == 2


async def test_parsed_dict_wins_over_text(tmp_path: Path) -> None:
    provider, _client, _ = _provider(tmp_path, [SimpleNamespace(parsed=GOOD, text="garbage")])
    assert await provider.generate_json("S", CONTENTS, None) == GOOD


DEFAULT, FALLBACK = "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"


async def test_429_from_both_models_asks_each_only_once(tmp_path: Path) -> None:
    provider, client, _ = _provider(tmp_path, _RL("429 RESOURCE_EXHAUSTED"))
    with pytest.raises(GeminiRateLimitError):
        await provider.generate_json("S", CONTENTS, None)
    assert _models(client) == [DEFAULT, FALLBACK]


async def test_429_without_a_fallback_is_not_retried(tmp_path: Path) -> None:
    provider, client, _ = _provider(tmp_path, _RL("429 RESOURCE_EXHAUSTED"))
    provider._config.model.fallback = ""  # noqa: SLF001
    with pytest.raises(GeminiRateLimitError):
        await provider.generate_json("S", CONTENTS, None)
    assert _models(client) == [DEFAULT]


async def test_429_goes_to_the_model_that_has_requests_left_and_stays_there(tmp_path: Path) -> None:
    provider, client, log = _provider(tmp_path, [_RL("429"), _ServerError("503"), _text(json.dumps(GOOD))])
    assert await provider.generate_json("S", CONTENTS, None) == GOOD
    assert _models(client) == [DEFAULT, FALLBACK, FALLBACK]
    assert [e["error"] for e in _log(log)] == ["rate_limited_429 (retrying)", "_ServerError 503 (retrying)", None]


async def test_a_5xx_that_mentions_429_is_a_5xx(tmp_path: Path) -> None:
    provider, _client, _ = _provider(tmp_path, [_ServerError("503, request 14290"), _text(json.dumps(GOOD))])
    assert await provider.generate_json("S", CONTENTS, None) == GOOD


class TransportError(Exception):
    """httpx's base class; its RemoteProtocolError is a connection that the server closed."""


class RemoteProtocolError(TransportError):
    pass


async def test_a_lost_connection_is_tried_twice_more(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setattr("providers.gemini.NETWORK_PAUSE_S", 0)
    lost = RemoteProtocolError("Server disconnected without sending a response.")
    provider, client, _ = _provider(tmp_path, [lost, lost, _text(json.dumps(GOOD))])
    assert await provider.generate_json("S", CONTENTS, None) == GOOD
    assert _models(client) == [DEFAULT, FALLBACK, DEFAULT]


# ------------------------------------------------------------ an answer that is cut off or refused


def _response(text: str | None, reason: str, **more: Any) -> SimpleNamespace:
    return SimpleNamespace(parsed=None, text=text, candidates=[SimpleNamespace(finish_reason=SimpleNamespace(name=reason))], **more)


def _limits(client: MagicMock) -> list[int]:
    return [call.kwargs["config"].max_output_tokens for call in client.models.generate_content.call_args_list]


async def test_a_cut_off_answer_gets_twice_the_tokens(tmp_path: Path) -> None:
    provider, client, log = _provider(tmp_path, [_response('{"reply": "so', "MAX_TOKENS"), _text(json.dumps(GOOD))])
    assert await provider.generate_json("S", CONTENTS, None, max_output_tokens=500) == GOOD
    assert _limits(client) == [500, 1000] and _models(client) == [DEFAULT, DEFAULT]
    assert [e.get("finish") for e in _log(log)] == ["MAX_TOKENS", None]


async def test_a_cut_off_text_is_better_than_none(tmp_path: Path) -> None:
    provider, client, _ = _provider(tmp_path, [_response("Dear di", "MAX_TOKENS"), _response("Dear diary, to", "MAX_TOKENS")])
    assert (await provider.generate_text("S", CONTENTS, source="diary", max_output_tokens=500)).text == "Dear diary, to"
    assert _limits(client) == [500, 1000]


@pytest.mark.parametrize("refusal", [
    _response(None, "SAFETY"),
    SimpleNamespace(parsed=None, text=None, prompt_feedback=SimpleNamespace(block_reason=SimpleNamespace(name="OTHER"))),
])
async def test_a_refusal_asks_the_other_model_and_then_says_so(tmp_path: Path, refusal: Any) -> None:
    provider, client, _ = _provider(tmp_path, [refusal, _text(json.dumps(GOOD))])
    assert await provider.generate_json("S", CONTENTS, None) == GOOD
    assert _models(client) == [DEFAULT, FALLBACK]
    provider, _client, _ = _provider(tmp_path, [refusal, refusal])
    with pytest.raises(GeminiBlockedError, match="filters"):
        await provider.generate_json("S", CONTENTS, None)


async def test_the_log_has_what_google_counted(tmp_path: Path) -> None:
    usage = SimpleNamespace(prompt_token_count=1500, cached_content_token_count=None, thoughts_token_count=300, candidates_token_count=40)
    provider, _client, log = _provider(tmp_path, [_response(json.dumps(GOOD), "STOP", usage_metadata=usage)])
    await provider.generate_json("S", CONTENTS, None, thinking_level="medium")
    [entry] = _log(log)
    assert entry["tokens"] == {"prompt": 1500, "thoughts": 300, "output": 40} and entry["thinking"] == "MEDIUM"
    assert not {"finish", "attempt", "hedge", "unused"} & set(entry)


# ------------------------------------------------------------ slow answers


class SlowClient:
    """Each model answers after its own time: a dict, or an exception."""

    def __init__(self, **answers: tuple[float, Any]) -> None:
        self.answers, self.asked, self.models = {"d": answers["default"], "f": answers["fallback"]}, [], self

    def generate_content(self, *, model: str, contents: Any, config: Any) -> Any:
        self.asked.append(model)
        seconds, result = self.answers[model]
        time.sleep(seconds)
        if isinstance(result, Exception):
            raise result
        return _text(json.dumps(result))


def _slow(tmp_path: Path, monkeypatch: Any, **answers: tuple[float, Any]) -> tuple[GeminiProvider, SlowClient, Path]:
    monkeypatch.setattr("providers.gemini.HEDGE_AFTER_S", 0.05)
    client, log = SlowClient(**answers), tmp_path / "requests.jsonl"
    return GeminiProvider(AppConfig(model=ModelSection(default="d", fallback="f")), client=client, log_path=log), client, log


async def _settled(provider: GeminiProvider) -> None:
    while provider._overtaken:  # noqa: SLF001
        await asyncio.sleep(0.01)


async def test_a_slow_answer_is_overtaken_by_the_other_model(tmp_path: Path, monkeypatch: Any) -> None:
    provider, client, log = _slow(tmp_path, monkeypatch, default=(0.5, {"n": 1}), fallback=(0, {"n": 2}))
    assert await provider.generate_json("S", CONTENTS, None) == {"n": 2}
    await _settled(provider)
    assert client.asked == ["d", "f"]
    won, lost = _log(log)
    assert (won["model"], won["ok"], won["hedge"], won.get("unused")) == ("f", True, True, None)
    assert (lost["model"], lost["ok"], lost.get("hedge"), lost["unused"]) == ("d", True, None, True)
    assert lost["latency_ms"] >= 450 > won["latency_ms"]
    assert DailyUsage(log).today() == {"d": 1, "f": 1}  # Google counts both


async def test_the_first_answer_counts_even_if_the_other_model_was_asked(tmp_path: Path, monkeypatch: Any) -> None:
    provider, client, _ = _slow(tmp_path, monkeypatch, default=(0.15, {"n": 1}), fallback=(0.6, {"n": 2}))
    assert await provider.generate_json("S", CONTENTS, None) == {"n": 1}
    await _settled(provider)
    assert client.asked == ["d", "f"]


@pytest.mark.parametrize("error", [_ServerError("503"), _RL("429"), ValueError("odd")])
async def test_a_failure_waits_for_the_other_one(tmp_path: Path, monkeypatch: Any, error: Exception) -> None:
    provider, client, _ = _slow(tmp_path, monkeypatch, default=(0.3, {"n": 1}), fallback=(0, error))
    assert await provider.generate_json("S", CONTENTS, None) == {"n": 1}
    assert client.asked == ["d", "f"]


@pytest.mark.parametrize("source", ["proactive", "consolidation"])
async def test_nobody_waits_so_only_one_model_is_asked(tmp_path: Path, monkeypatch: Any, source: str) -> None:
    provider, client, _ = _slow(tmp_path, monkeypatch, default=(0.2, {"n": 1}), fallback=(0, {"n": 2}))
    assert await provider.generate_json("S", CONTENTS, None, source=source) == {"n": 1}
    assert client.asked == ["d"]


async def test_no_second_request_if_the_other_model_is_used_up(tmp_path: Path, monkeypatch: Any) -> None:
    provider, client, log = _slow(tmp_path, monkeypatch, default=(0.2, {"n": 1}), fallback=(0, {"n": 2}))
    _use(log, "f", 500)
    assert await provider.generate_json("S", CONTENTS, None) == {"n": 1}
    assert client.asked == ["d"]


async def test_an_answer_that_never_comes_is_given_up(tmp_path: Path, monkeypatch: Any) -> None:
    provider, _client, log = _slow(tmp_path, monkeypatch, default=(0.6, {"n": 1}), fallback=(0.6, {"n": 2}))
    monkeypatch.setattr("providers.gemini.ANSWER_TIMEOUT_S", 0.2)
    with pytest.raises(GeminiError, match="did not answer"):
        await provider.generate_json("S", CONTENTS, None)
    await _settled(provider)
    assert [e["unused"] for e in _log(log)] == [True, True]


async def test_every_request_has_a_time_limit(tmp_path: Path) -> None:
    provider, client, _ = _provider(tmp_path, [_text(json.dumps(GOOD))] * 2)
    for source in ("chat", "reflection"):
        await provider.generate_json("S", CONTENTS, None, source=source)
    limits = [call.kwargs["config"].http_options.timeout for call in client.models.generate_content.call_args_list]
    assert limits == [30_000, 120_000]


async def test_5xx_goes_to_the_fallback_at_once(tmp_path: Path) -> None:
    provider, client, log = _provider(tmp_path, [_ServerError("503 UNAVAILABLE"), _text(json.dumps(GOOD))])
    assert await provider.generate_json("S", CONTENTS, None) == GOOD
    assert _models(client) == [DEFAULT, FALLBACK]
    assert [(e["ok"], e["model"]) for e in _log(log)] == [(False, DEFAULT), (True, FALLBACK)]


async def test_5xx_from_both_models_tries_the_default_once_more(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setattr("providers.gemini.SERVER_ERROR_PAUSE_S", 0)
    provider, client, _ = _provider(tmp_path, [_ServerError("503"), _ServerError("503"), _text(json.dumps(GOOD))])
    assert await provider.generate_json("S", CONTENTS, None) == GOOD
    assert _models(client) == [DEFAULT, FALLBACK, DEFAULT]


async def test_5xx_three_times_raises(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setattr("providers.gemini.SERVER_ERROR_PAUSE_S", 0)
    provider, client, _ = _provider(tmp_path, [_ServerError("503")] * 3)
    with pytest.raises(GeminiError, match="request failed"):
        await provider.generate_json("S", CONTENTS, None)
    assert client.models.generate_content.call_count == 3


async def test_5xx_without_a_fallback_stays_on_the_default(tmp_path: Path) -> None:
    provider, client, _ = _provider(tmp_path, [_ServerError("503"), _text(json.dumps(GOOD))])
    provider._config.model.fallback = ""  # noqa: SLF001
    assert await provider.generate_json("S", CONTENTS, None) == GOOD
    assert _models(client) == [DEFAULT, DEFAULT]


# ------------------------------------------------------------ near the daily limit


def _use(log: Path, model: str, times: int) -> None:
    entry = {"ts": datetime.now(timezone.utc).isoformat(), "provider": "gemini", "model": model, "ok": True}
    with log.open("a", encoding="utf-8") as f:
        f.write((json.dumps(entry) + "\n") * times)


async def test_the_fallback_answers_once_the_default_is_near_its_limit(tmp_path: Path) -> None:
    provider, client, log = _provider(tmp_path, lambda **_kw: _text(json.dumps(GOOD)))
    _use(log, DEFAULT, 448)
    for _ in range(4):  # its own requests count too
        assert await provider.generate_json("S", CONTENTS, None) == GOOD
    assert _models(client) == [DEFAULT, DEFAULT, FALLBACK, FALLBACK]
    await provider.generate_text("S", CONTENTS, source="diary")
    assert _models(client)[-1] == FALLBACK


async def test_after_the_switch_a_5xx_goes_to_the_default(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setattr("providers.gemini.SERVER_ERROR_PAUSE_S", 0)
    provider, client, log = _provider(tmp_path, [_ServerError("503"), _ServerError("503"), _text(json.dumps(GOOD))])
    _use(log, DEFAULT, 450)
    assert await provider.generate_json("S", CONTENTS, None) == GOOD
    assert _models(client) == [FALLBACK, DEFAULT, FALLBACK]


async def test_no_switch_if_it_is_turned_off(tmp_path: Path) -> None:
    provider, client, log = _provider(tmp_path, [_text(json.dumps(GOOD))])
    provider._config.quota.switch_model_at = 0  # noqa: SLF001
    _use(log, DEFAULT, 499)
    await provider.generate_json("S", CONTENTS, None)
    assert _models(client) == [DEFAULT]


async def test_the_streamed_reply_switches_too(tmp_path: Path) -> None:
    provider, client, log = _provider(tmp_path, [])
    client.models.generate_content_stream.return_value = [SimpleNamespace(text="hi")]
    _use(log, DEFAULT, 450)
    assert [chunk async for chunk in provider.stream_chat([{"role": "user", "content": "hey"}], "S")] == ["hi"]
    assert client.models.generate_content_stream.call_args.kwargs["model"] == FALLBACK
    assert _log(log)[-1]["model"] == FALLBACK


async def test_service_error_carries_snippet_detail() -> None:
    """The service forwards our own GeminiError message to the sender as ``detail``."""
    import aiohttp

    from core.companion_service import CompanionService
    from core.fakes import FakeBrain, FakeTTS

    class Failing(FakeBrain):
        async def companion_turn(self, *a: Any, **k: Any) -> Any:
            raise GeminiError("Gemini returned a response that is not a JSON object: {\"reply\": \"cut")

    server = CompanionService(AppConfig(), Failing(), FakeTTS())
    port = await server.start(port=0, background=False)
    try:
        async with aiohttp.ClientSession() as s, \
                s.ws_connect(f"http://127.0.0.1:{port}/ws", params={"token": server.token, "client": "terminal"}) as ws:
            await ws.send_json({"type": "chat", "text": "hello", "request_id": "r1"})
            error = await ws.receive_json(timeout=5)
    finally:
        await server.stop()
    assert (error["type"], error["error"], error["request_id"]) == ("error", "GeminiError", "r1")
    assert error["detail"].endswith('not a JSON object: {"reply": "cut')
