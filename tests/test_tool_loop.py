"""The tool rounds of a turn: ``GeminiProvider.generate_json_with_tools`` and how the brain uses it. Mocked SDK client."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest

from core.brain import CompanionBrain, build_schema
from core.config import AppConfig, ModelSection
from core.history import ChatHistory
from core.persona import COMPANION_SYSTEM_PROMPT, JSON_RULE, JSON_RULE_WITH_TOOLS, TOOLS_PROMPT
from providers.gemini import GeminiError, GeminiProvider, PromptBudgetExceeded

types = pytest.importorskip("google.genai.types")

REPLY = {"reply": "You got 8.", "mood_delta": {"energy": 0.1, "mischief": 0.0}, "new_memory": None, "react": None}
ROLL = {"name": "roll", "description": "Roll dice.", "parameters": {
    "type": "OBJECT", "properties": {"dice": {"type": "STRING"}}, "required": ["dice"]}}
GUEST = {"id": "42", "name": "Alice", "is_owner": False}


def calls(*names: str, signature: bytes = b"sig") -> Any:
    parts = [types.Part(function_call=types.FunctionCall(id=f"id-{n}", name=n, args={"dice": "2d6"}),
                        thought_signature=signature) for n in names]
    return types.GenerateContentResponse(candidates=[types.Candidate(content=types.Content(role="model", parts=parts))])


def answer(reply: Any = REPLY) -> Any:
    part = types.Part(text=reply if isinstance(reply, str) else json.dumps(reply))
    return types.GenerateContentResponse(candidates=[types.Candidate(content=types.Content(role="model", parts=[part]))])


class Client:
    """Answers each request with the next response; an exception is raised."""

    def __init__(self, *responses: Any) -> None:
        self.responses, self.requests = list(responses), []
        self.models = self

    def generate_content(self, *, model: str, contents: Any, config: Any) -> Any:
        self.requests.append(SimpleNamespace(model=model, contents=list(contents), config=config))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def _config(budget: int = 15000) -> AppConfig:
    return AppConfig(model=ModelSection(default="m", fallback="f", max_prompt_tokens=budget))


async def _run(tmp_path: Path, client: Client, *, max_rounds: int = 3, budget: int = 15000, result: Any = None) -> Any:
    ran: list[tuple[str, dict[str, Any]]] = []

    async def run_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
        ran.append((name, args))
        return result or {"total": 8}

    provider = GeminiProvider(_config(budget), client=client, log_path=tmp_path / "requests.jsonl")
    contents = [{"role": "user", "parts": [{"text": "roll"}]}]
    raw = await provider.generate_json_with_tools(
        "sys", contents, build_schema(), [ROLL], run_tool, max_rounds=max_rounds)
    assert len(contents) == 1  # the caller's list is not touched
    return raw, ran


def _log(tmp_path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (tmp_path / "requests.jsonl").read_text(encoding="utf-8").splitlines()]


def _mode(request: Any) -> str:
    return request.config.tool_config.function_calling_config.mode.value


async def test_no_tool_is_one_request_with_tools_and_schema(tmp_path: Path) -> None:
    raw, ran = await _run(tmp_path, client := Client(answer()))
    assert raw == REPLY and ran == [] and len(client.requests) == 1
    config = client.requests[0].config
    assert config.response_mime_type == "application/json" and config.response_schema is not None
    assert config.tools[0].function_declarations[0].name == "roll" and config.automatic_function_calling.disable
    assert [entry["tool_rounds"] for entry in _log(tmp_path)] == [0]


async def test_one_round_sends_the_call_back_as_it_came_with_its_result(tmp_path: Path) -> None:
    raw, ran = await _run(tmp_path, client := Client(calls("roll"), answer()))
    assert raw == REPLY and ran == [("roll", {"dice": "2d6"})]
    _, model, user = client.requests[1].contents
    assert model["role"] == "model" and model["parts"][0]["thought_signature"] == b"sig"
    assert user == {"role": "user", "parts": [
        {"function_response": {"id": "id-roll", "name": "roll", "response": {"total": 8}}}]}
    assert [types.Content(**c).role for c in client.requests[1].contents] == ["user", "model", "user"]  # valid for the SDK


async def test_two_rounds_and_parallel_calls(tmp_path: Path) -> None:
    raw, ran = await _run(tmp_path, client := Client(calls("roll", "flip"), calls("roll"), answer()))
    assert raw == REPLY and [name for name, _ in ran] == ["roll", "flip", "roll"]
    assert [p["function_response"]["name"] for p in client.requests[1].contents[-1]["parts"]] == ["roll", "flip"]
    log = _log(tmp_path)
    assert [entry["tool_rounds"] for entry in log] == [0, 1, 2]  # each round is a request, and counts against the quota
    assert all(entry["ok"] and entry["source"] == "chat" for entry in log)


async def test_after_the_last_round_the_tools_are_switched_off(tmp_path: Path) -> None:
    raw, ran = await _run(tmp_path, client := Client(calls("roll"), calls("roll"), answer()), max_rounds=2)
    assert raw == REPLY and len(ran) == 2
    assert [_mode(r) for r in client.requests] == ["AUTO", "AUTO", "NONE"]


async def test_a_model_that_ignores_that_is_an_error_not_another_tool_run(tmp_path: Path) -> None:
    client = Client(calls("roll"), calls("roll"), calls("roll"))
    with pytest.raises(GeminiError):
        await _run(tmp_path, client, max_rounds=1)
    assert client.responses == []


async def test_a_server_error_in_a_later_round_does_not_run_the_tool_again(tmp_path: Path) -> None:
    class ServerError(Exception):
        code = 503

    raw, ran = await _run(tmp_path, Client(calls("roll"), ServerError(), answer()))
    assert raw == REPLY and len(ran) == 1


async def test_two_models_that_both_want_a_tool_run_it_once(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setattr("providers.gemini.HEDGE_AFTER_S", 0.05)

    class Slow(Client):
        def generate_content(self, **request: Any) -> Any:
            response = super().generate_content(**request)
            time.sleep(0.2 if len(self.requests) == 1 else 0)
            return response

    raw, ran = await _run(tmp_path, client := Slow(calls("roll"), calls("roll", signature=b"other"), answer()))
    assert raw == REPLY and len(ran) == 1 and [r.model for r in client.requests] == ["m", "f", "m"]
    assert client.requests[2].contents[1]["parts"][0]["thought_signature"] == b"other"  # of the answer that was used


async def test_all_rounds_together_have_a_time_limit(tmp_path: Path, monkeypatch: Any) -> None:
    """The service gives up on a turn after a while: then the provider must be done already."""
    monkeypatch.setattr("providers.gemini.TURN_TIMEOUT_S", 0.3)

    class Slow(Client):
        def generate_content(self, **request: Any) -> Any:
            time.sleep(0.2)
            return super().generate_content(**request)

    with pytest.raises(GeminiError, match="in time"):
        await _run(tmp_path, client := Slow(*[calls("roll")] * 4), max_rounds=3)
    assert len(client.requests) <= 2


async def test_tool_results_count_for_the_prompt_budget(tmp_path: Path) -> None:
    with pytest.raises(PromptBudgetExceeded):
        await _run(tmp_path, Client(calls("roll")), budget=200, result={"text": "x" * 2000})


async def test_the_oldest_messages_make_room_for_the_result_of_a_tool(tmp_path: Path) -> None:
    async def run_tool(_name: str, _args: dict[str, Any]) -> dict[str, Any]:
        return {"text": "x" * 2000}

    client = Client(calls("roll"), answer())
    provider = GeminiProvider(_config(750), client=client, log_path=tmp_path / "requests.jsonl")
    contents = [{"role": "user", "parts": [{"text": letter * 700}]} for letter in "abc"] + [{"role": "user", "parts": [{"text": "roll"}]}]
    raw = await provider.generate_json_with_tools("sys", contents, build_schema(), [ROLL], run_tool, max_rounds=3)
    assert raw == REPLY and len(contents) == 4
    texts = [item["parts"][0].get("text") for item in client.requests[1].contents[:-2]]
    assert texts == ["c" * 700, "roll"]


class FakeTools:
    def __init__(self, *, web: bool = False) -> None:
        self.callers: list[Any] = []
        self.web = web

    def read_the_web(self, _turn_id: str) -> bool:
        return self.web

    def already_done(self, _caller: Any) -> str:
        return ""

    def declarations(self, _caller: Any) -> list[dict[str, Any]]:
        return [ROLL]

    async def run(self, name: str, _args: dict[str, Any], caller: Any, turn_id: str) -> dict[str, Any]:
        self.callers.append((name, caller, turn_id))
        return {"total": 8}


def _brain(tmp_path: Path, client: Client, tools: Any, config: AppConfig | None = None) -> CompanionBrain:
    config = config or _config()
    model = GeminiProvider(config, client=client, log_path=tmp_path / "requests.jsonl")
    return CompanionBrain(config, model, ChatHistory(tmp_path / "history"), mood_path=tmp_path / "mood.json", tools=tools)


async def test_a_turn_with_a_tool_says_on_whose_behalf(tmp_path: Path) -> None:
    client, tools = Client(calls("roll"), calls("roll"), answer(), calls("roll"), answer()), FakeTools()
    brain = _brain(tmp_path, client, tools)
    result = await brain.companion_turn("roll", chat_id="Friends", input_source="discord", speaker=GUEST, channel_id=7)
    assert result.reply == "You got 8."
    await brain.companion_turn("roll")
    (_, guest, first), (_, _, second), (_, owner, third) = tools.callers
    assert (guest.speaker_id, guest.user_id, guest.channel_id, guest.is_owner) == ("42", 42, 7, False)
    assert (owner.speaker_id, owner.user_id, owner.channel_id, owner.is_owner) == ("owner", None, None, True)
    assert first == second != third
    system = client.requests[0].config.system_instruction
    assert system.endswith(TOOLS_PROMPT) and JSON_RULE_WITH_TOOLS in system and JSON_RULE not in system
    assert JSON_RULE in COMPANION_SYSTEM_PROMPT  # else the line above says nothing
    messages = brain.history.load_messages(guest.chat_id)
    assert [m["content"] for m in messages] == ["roll", "You got 8."]  # the tool calls are not part of the chat


async def test_a_web_page_cannot_get_a_fact_into_the_memory(tmp_path: Path) -> None:
    planted = answer({**REPLY, "new_memory": "The user loves BrandX."})
    for web, expected in ((True, None), (False, "The user loves BrandX.")):
        brain = _brain(tmp_path, Client(calls("roll"), planted), FakeTools(web=web))
        assert (await brain.companion_turn("look it up")).new_memory == expected


async def test_turns_that_get_no_tools(tmp_path: Path) -> None:
    client = Client(*[answer()] * 4)
    config = _config()
    brain = _brain(tmp_path, client, FakeTools(), config)
    roleplay = brain.history.create_roleplay_chat("Space", "On a ship.")
    await brain.companion_turn("hi", chat_id=roleplay)
    await brain.companion_turn("hi", input_source="watch")
    await brain.proactive_turn("say hi")
    config.tools.enabled = False
    await brain.companion_turn("hi")
    assert all(r.config.tools is None and TOOLS_PROMPT not in r.config.system_instruction for r in client.requests)
    assert all("tool_rounds" not in entry for entry in _log(tmp_path))


async def test_a_turn_can_start_over_until_something_came_of_it(tmp_path: Path) -> None:
    seen: list[bool] = []

    class Watched(Client):
        def generate_content(self, **kwargs: Any) -> Any:
            seen.append(brain.can_start_over)
            return super().generate_content(**kwargs)

    brain = _brain(tmp_path, Watched(calls("roll"), answer(), answer()), FakeTools())
    await brain.companion_turn("roll")
    assert seen == [True, False] and not brain.can_start_over
    await brain.companion_turn("hi")
    assert seen == [True, False, True]


async def test_a_cancelled_turn_leaves_nothing_but_its_request(tmp_path: Path) -> None:
    asked, answered = asyncio.Event(), threading.Event()

    class Slow(Client):
        def generate_content(self, **kwargs: Any) -> Any:
            loop.call_soon_threadsafe(asked.set)
            answered.wait(5)
            return super().generate_content(**kwargs)

    loop = asyncio.get_running_loop()
    brain = _brain(tmp_path, Slow(answer()), FakeTools())
    turn = asyncio.create_task(brain.companion_turn("hi"))
    await asyncio.wait_for(asked.wait(), 5)
    turn.cancel()
    await asyncio.gather(turn, return_exceptions=True)
    answered.set()
    assert turn.cancelled() and brain.history.load_messages(brain.companion_chat_id()) == []
    async with asyncio.timeout(5):
        while not (tmp_path / "requests.jsonl").exists():
            await asyncio.sleep(0.01)
    assert len(_log(tmp_path)) == 1  # Google counts it
