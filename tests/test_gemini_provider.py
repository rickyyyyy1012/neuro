"""Offline unit tests for providers.gemini using a mocked genai.Client."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from core.config import AppConfig, ModelSection
from providers.gemini import (
    ENV_API_KEY,
    GeminiError,
    GeminiProvider,
    GeminiRateLimitError,
    KEYRING_SERVICE,
    KEYRING_USERNAME,
    MissingAPIKeyError,
    PromptBudgetExceeded,
    resolve_api_key,
)


class _Fake429Error(Exception):
    def __init__(self, message: str = "429 RESOURCE_EXHAUSTED") -> None:
        super().__init__(message)
        self.code = 429


def _make_config(max_prompt_tokens: int = 15000, thinking_level: str = "MINIMAL") -> AppConfig:
    return AppConfig(
        model=ModelSection(
            default="gemini-3.5-flash-lite",
            fallback="gemini-3.1-flash-lite",
            thinking_level=thinking_level,
            max_prompt_tokens=max_prompt_tokens,
        )
    )


def _make_mock_client(side_effect_or_chunks) -> MagicMock:
    client = MagicMock()
    if isinstance(side_effect_or_chunks, list):
        chunks = [SimpleNamespace(text=text) for text in side_effect_or_chunks]
        client.models.generate_content_stream.return_value = iter(chunks)
    else:
        client.models.generate_content_stream.side_effect = side_effect_or_chunks
    return client


async def test_stream_chat_yields_chunks_in_order_and_logs_ok(tmp_path: Path) -> None:
    log_path = tmp_path / "requests.jsonl"
    client = _make_mock_client(["Hello ", "", "world", "!"])
    provider = GeminiProvider(config=_make_config(), client=client, log_path=log_path)

    messages = [{"role": "user", "content": "Say hi"}]
    chunks = [chunk async for chunk in provider.stream_chat(messages, system="Be concise.")]

    assert chunks == ["Hello ", "world", "!"]
    entries = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    assert len(entries) == 1
    assert entries[0]["ok"] is True
    assert entries[0]["provider"] == "gemini"
    assert entries[0]["model"] == "gemini-3.5-flash-lite"
    assert entries[0]["error"] is None
    assert entries[0]["latency_ms"] >= 0


async def test_system_prompt_and_messages_passed_in_order(tmp_path: Path) -> None:
    log_path = tmp_path / "requests.jsonl"
    client = _make_mock_client(["ok"])
    provider = GeminiProvider(
        config=_make_config(thinking_level="LOW"),
        client=client,
        log_path=log_path,
    )

    messages = [
        {"role": "user", "content": "First user message"},
        {"role": "assistant", "content": "First assistant reply"},
        {"role": "user", "content": "Second user message"},
    ]
    _ = [chunk async for chunk in provider.stream_chat(messages, system="System rules")]

    assert client.models.generate_content_stream.call_count == 1
    kwargs = client.models.generate_content_stream.call_args.kwargs
    assert kwargs["model"] == "gemini-3.5-flash-lite"
    assert kwargs["contents"] == [
        {"role": "user", "parts": [{"text": "First user message"}]},
        {"role": "model", "parts": [{"text": "First assistant reply"}]},
        {"role": "user", "parts": [{"text": "Second user message"}]},
    ]
    assert kwargs["config"].system_instruction == "System rules"
    assert kwargs["config"].thinking_config.thinking_level.name == "LOW"


async def test_budget_guard_raises_prompt_budget_exceeded(tmp_path: Path) -> None:
    log_path = tmp_path / "requests.jsonl"
    client = _make_mock_client(["should not happen"])
    provider = GeminiProvider(
        config=_make_config(max_prompt_tokens=10),
        client=client,
        log_path=log_path,
    )

    long_messages = [{"role": "user", "content": "x" * 200}]
    with pytest.raises(PromptBudgetExceeded):
        _ = [chunk async for chunk in provider.stream_chat(long_messages, system="sys")]

    client.models.generate_content_stream.assert_not_called()


async def test_429_from_both_models_raises(tmp_path: Path) -> None:
    log_path = tmp_path / "requests.jsonl"
    client = _make_mock_client(_Fake429Error())
    provider = GeminiProvider(config=_make_config(), client=client, log_path=log_path)

    with pytest.raises(GeminiRateLimitError) as exc_info:
        _ = [chunk async for chunk in provider.stream_chat([{"role": "user", "content": "hi"}], system="")]

    assert isinstance(exc_info.value, GeminiError)
    entries = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    assert [(e["model"], e["ok"], e["error"]) for e in entries] == [
        ("gemini-3.5-flash-lite", False, "rate_limited_429 (retrying)"), ("gemini-3.1-flash-lite", False, "rate_limited_429")]


async def test_transient_network_error_retries_once(tmp_path: Path) -> None:
    log_path = tmp_path / "requests.jsonl"
    client = MagicMock()
    client.models.generate_content_stream.side_effect = [
        ConnectionError("reset"),
        iter([SimpleNamespace(text="recovered")]),
    ]
    provider = GeminiProvider(config=_make_config(), client=client, log_path=log_path)

    chunks = [chunk async for chunk in provider.stream_chat([{"role": "user", "content": "hi"}], system="")]
    assert chunks == ["recovered"]
    assert client.models.generate_content_stream.call_count == 2

    entries = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    assert [(e["ok"], e["error"]) for e in entries] == [(False, "ConnectionError (retrying)"), (True, None)]


async def test_a_stream_that_breaks_off_is_not_started_again(tmp_path: Path) -> None:
    def broken():
        yield SimpleNamespace(text="Hello ")
        raise ConnectionError("reset")

    client = MagicMock()
    client.models.generate_content_stream.side_effect = [broken(), iter([SimpleNamespace(text="Hello there")])]
    provider = GeminiProvider(config=_make_config(), client=client, log_path=tmp_path / "requests.jsonl")
    chunks: list[str] = []
    with pytest.raises(GeminiError):
        async for chunk in provider.stream_chat([{"role": "user", "content": "hi"}], system=""):
            chunks.append(chunk)
    assert chunks == ["Hello "]


async def test_warm_up_keeps_a_missing_key_for_the_first_message(tmp_path: Path) -> None:
    provider = GeminiProvider(config=_make_config(), log_path=tmp_path / "requests.jsonl")
    with patch("providers.gemini.resolve_api_key", side_effect=MissingAPIKeyError("no key")):
        await provider.warm_up()
        with pytest.raises(MissingAPIKeyError):
            _ = [chunk async for chunk in provider.stream_chat([{"role": "user", "content": "hi"}], system="")]


def test_resolve_api_key_prefers_env_over_keyring(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_API_KEY, "env-test-key")
    with patch("keyring.get_password", return_value="keyring-test-key") as mock_get:
        assert resolve_api_key() == "env-test-key"
        mock_get.assert_not_called()


def test_resolve_api_key_falls_back_to_keyring(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV_API_KEY, raising=False)
    with patch("keyring.get_password", return_value="keyring-test-key") as mock_get:
        assert resolve_api_key() == "keyring-test-key"
        mock_get.assert_called_once_with(KEYRING_SERVICE, KEYRING_USERNAME)


def test_resolve_api_key_errors_clearly_when_both_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV_API_KEY, raising=False)
    with patch("keyring.get_password", return_value=None):
        with pytest.raises(MissingAPIKeyError) as exc_info:
            resolve_api_key()

    message = str(exc_info.value)
    assert ENV_API_KEY in message
    assert KEYRING_SERVICE in message
    assert "keyring" in message.lower()
