"""What was said in a chat that got no answer goes with the chat when that is deleted: a new chat can have the same id."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import datetime, timezone
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import aiohttp
import pytest

from core.brain import UNANSWERED_NAME, CompanionBrain
from core.companion_service import CompanionService
from core.config import AppConfig
from core.fakes import FakeTTS
from core.history import ChatHistory
from providers.gemini import GeminiError

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
SECRET = "the present is a red bicycle"


class Model:
    def __init__(self) -> None:
        self.down = True
        self.contents: list[str] = []

    async def generate_json(self, _system: str, contents: Any, *_a: Any, **_kw: Any) -> Any:
        self.contents.append(json.dumps(contents))
        if self.down:
            raise GeminiError("no")
        return {"reply": "Hm."}


@pytest.fixture
async def world(tmp_path: Path) -> AsyncIterator[SimpleNamespace]:
    model, history = Model(), ChatHistory(tmp_path / "history", clock=lambda: NOW)
    brain = CompanionBrain(AppConfig(), model, history, mood_path=tmp_path / "memory" / "mood.json", schema=object(), clock=lambda: NOW)
    server = CompanionService(AppConfig(), brain, FakeTTS(), history=history)
    base = f"http://127.0.0.1:{await server.start(port=0, background=False)}"
    async with aiohttp.ClientSession(headers={"Authorization": f"Bearer {server.token}"}) as http:
        async def post(path: str, body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
            async with http.post(base + path, json=body or {}) as response:
                return response.status, await response.json()

        yield SimpleNamespace(brain=brain, history=history, model=model, post=post, file=tmp_path / "memory" / UNANSWERED_NAME)
    await server.stop()


async def test_a_new_chat_does_not_get_what_was_said_in_a_deleted_one(world: SimpleNamespace) -> None:
    _, new = await world.post("/history/new")
    other = world.history.create_chat("Companion")
    for chat, text in ((new["chat_id"], SECRET), (other, "still there?")):
        with pytest.raises(GeminiError):
            await world.brain.companion_turn(text, chat)
    assert SECRET in world.file.read_text(encoding="utf-8")

    assert await world.post("/history/delete", {"chat_id": new["chat_id"]}) == (200, {"ok": True})
    assert list(json.loads(world.file.read_text(encoding="utf-8"))) == [other]
    _, again = await world.post("/history/new")
    assert again["chat_id"] == new["chat_id"]  # made in the same minute
    world.model.down = False
    await world.brain.companion_turn("hi", again["chat_id"])
    assert SECRET not in world.model.contents[-1]
    assert [m["content"] for m in world.history.load_messages(again["chat_id"])] == ["hi", "Hm."]
    await world.brain.companion_turn("hi", other)
    assert "still there?" in world.model.contents[-1]


async def test_a_chat_that_was_not_deleted_keeps_what_was_said(world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    chat = world.history.create_chat("Companion")
    with pytest.raises(GeminiError):
        await world.brain.companion_turn(SECRET, chat)
    real = Path.unlink

    def unlink(path: Path, missing_ok: bool = False) -> None:
        if path.name in in_use:
            raise PermissionError(13, "in use")
        real(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", unlink)
    in_use = {f"{chat}.jsonl"}
    assert (await world.post("/history/delete", {"chat_id": chat}))[0] == 500
    assert SECRET in world.file.read_text(encoding="utf-8")

    world.history.set_last_chat_id(chat)
    in_use = {"last.json"}  # it only names the chat
    assert (await world.post("/history/delete", {"chat_id": chat}))[0] == 200
    assert not world.history.exists(chat) and world.file.read_text(encoding="utf-8") == "{}"
    assert world.history.last_chat_id() is None
