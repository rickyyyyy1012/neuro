"""When a request is sent again: a connection that is gone for a while, and two answers that both came back broken. No network."""

from __future__ import annotations

import json
from pathlib import Path
import time
from types import SimpleNamespace
from typing import Any

import pytest

from core.config import AppConfig, ModelSection
from providers.gemini import GeminiError, GeminiProvider

CONTENTS = [{"role": "user", "parts": [{"text": "hi"}]}]


class ConnectError(Exception):
    """By its name httpx's error for "no connection"."""


class Client:
    def __init__(self, *answers: tuple[float, Any]) -> None:
        self.answers, self.limits, self.asked, self.models = list(answers), [], [], self

    def generate_content(self, *, model: str, contents: Any, config: Any) -> Any:
        seconds, result = self.answers[min(len(self.asked), len(self.answers) - 1)]
        self.asked.append(model)
        self.limits.append(config.max_output_tokens)
        time.sleep(seconds)
        if isinstance(result, Exception):
            raise result
        text, reason = result
        return SimpleNamespace(parsed=None, text=text, candidates=[SimpleNamespace(finish_reason=SimpleNamespace(name=reason))])


GOOD, CUT_OFF = (json.dumps({"n": 1}), "STOP"), ('{"n', "MAX_TOKENS")


def _provider(tmp_path: Path, client: Client) -> GeminiProvider:
    return GeminiProvider(
        AppConfig(model=ModelSection(default="d", fallback="f")), client=client, log_path=tmp_path / "requests.jsonl")  # type: ignore[arg-type]


async def test_without_a_connection_it_goes_on_until_the_network_is_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("providers.gemini.NETWORK_PAUSE_S", 0.001)
    client = Client(*[(0, ConnectError("no route"))] * 6, (0, GOOD))
    assert await _provider(tmp_path, client).generate_json("S", CONTENTS, None) == {"n": 1}
    assert len(client.asked) == 7


async def test_but_not_longer_than_an_answer_may_take(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("providers.gemini.NETWORK_PAUSE_S", 0.02)
    monkeypatch.setattr("providers.gemini.ANSWER_TIMEOUT_S", 0.2)
    client = Client((0, ConnectError("no route")))
    with pytest.raises(GeminiError, match="ConnectError"):
        await _provider(tmp_path, client).generate_json("S", CONTENTS, None)
    assert 3 <= len(client.asked) <= 6  # the pauses get longer
    last = json.loads((tmp_path / "requests.jsonl").read_text().splitlines()[-1])
    assert last["error"] == "ConnectError"


async def test_a_connection_that_breaks_is_not_tried_for_a_minute(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("providers.gemini.NETWORK_PAUSE_S", 0.001)
    client = Client((0, ConnectionResetError("reset")))  # that request may have cost quota
    with pytest.raises(GeminiError):
        await _provider(tmp_path, client).generate_json("S", CONTENTS, None)
    assert len(client.asked) == 3


async def test_two_broken_answers_at_once_still_leave_the_second_try(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("providers.gemini.HEDGE_AFTER_S", 0.05)
    client = Client((0.2, CUT_OFF), (0.3, CUT_OFF), (0, GOOD))
    assert await _provider(tmp_path, client).generate_json("S", CONTENTS, None, max_output_tokens=500) == {"n": 1}
    assert client.limits == [500, 500, 1000]


async def test_and_only_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("providers.gemini.HEDGE_AFTER_S", 0.05)
    client = Client((0.2, CUT_OFF), (0.3, CUT_OFF), (0, CUT_OFF))
    with pytest.raises(GeminiError, match="cut off at 1000 tokens"):
        await _provider(tmp_path, client).generate_json("S", CONTENTS, None, max_output_tokens=500)
    assert len(client.asked) == 3
