"""A chat file that cannot be read at the moment, as on Windows while another program has it open, is no normal chat.

A roleplay that is taken for one reads the owner's facts, keeps the scene as facts and changes the mood.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
import json
from pathlib import Path
import time
from types import SimpleNamespace
from typing import Any

import aiohttp
import pytest

from core.brain import CompanionBrain
from core.companion_service import CompanionService
from core.config import AppConfig
from core.fakes import FakeBrain, FakeTTS
from core.files import IN_USE_WAITS_S
from core.history import DEFAULT_TITLE, ChatHistory

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
SCENE = "Ann is a spy in Prague."
OWNER = {"id": "1", "name": "Sam", "is_owner": True}


class Model:
    def __init__(self) -> None:
        self.asked: list[tuple[str, str]] = []  # the system instruction, and all the messages

    async def generate_json(self, system: str, contents: Any, *_a: Any, **_kw: Any) -> Any:
        self.asked.append((system, json.dumps(contents)))
        return {"reply": "Hm.", "mood_delta": {"energy": 0.2, "mischief": 0.2}, "new_memory": "The user is a spy."}


class Memory:
    enabled = True

    def __init__(self) -> None:
        self.used: list[str] = []

    def __getattr__(self, name: str) -> Callable[..., Any]:
        if name in ("learned", "core_facts"):
            raise AttributeError(name)

        def call(*_a: Any, **_kw: Any) -> Any:
            self.used.append(name)
            return "" if name == "read_summary" else []

        return call


class InUse:
    """The first line of a chat cannot be read: always, or the next ``times`` tries. What is known of the rest of it still can."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.chat: str | None = None
        self.left = 0
        real = Path.open

        def open_(path: Path, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
            if path.stem == self.chat and mode == "rb" and self.left:
                self.left -= 1
                raise PermissionError(13, "in use by another program")
            return real(path, mode, *args, **kwargs)

        monkeypatch.setattr(Path, "open", open_)

    def __call__(self, chat: str | None, times: int = 1000) -> None:
        self.chat, self.left = chat, times


@pytest.fixture
def in_use(monkeypatch: pytest.MonkeyPatch) -> InUse:
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    return InUse(monkeypatch)


@pytest.fixture
def world(tmp_path: Path) -> SimpleNamespace:
    model, memory, history = Model(), Memory(), ChatHistory(tmp_path / "history", clock=lambda: NOW)
    brain = CompanionBrain(AppConfig(), model, history, memory, mood_path=tmp_path / "memory" / "mood.json", schema=object(), clock=lambda: NOW)
    return SimpleNamespace(
        brain=brain, model=model, memory=memory, history=history, folder=tmp_path / "memory", scene=history.create_roleplay_chat("Spies", SCENE))


def _said(history: ChatHistory, chat: str) -> list[str]:
    return [message["content"] for message in history.load_messages(chat)]


# --------------------------------------------------------------- the history


def test_only_a_missing_or_damaged_chat_has_no_metadata(tmp_path: Path, in_use: InUse) -> None:
    history = ChatHistory(tmp_path)
    chat = history.create_roleplay_chat("Spies", SCENE)
    in_use(chat, len(IN_USE_WAITS_S))
    assert history.roleplay_scenario(chat) == SCENE  # it was in use for a moment only
    in_use(chat)
    with pytest.raises(PermissionError):
        history.get_meta(chat)
    with pytest.raises(PermissionError):
        history.roleplay_scenario(chat)
    in_use(None)
    (tmp_path / f"{chat}.jsonl").write_bytes(b"\xff\n")
    assert history.get_meta(chat) == history.get_meta("2026-01-01-0000") == history.get_meta("Spies") == {}


def test_a_message_that_is_stored_is_stored_and_does_not_rename_its_chat(
    tmp_path: Path, in_use: InUse, capsys: pytest.CaptureFixture[str],
) -> None:
    history = ChatHistory(tmp_path)
    named, new = history.create_chat("Companion"), history.create_chat()
    in_use(named, 1)
    history.append(named, "user", "hello there")
    assert history.get_chat(named).title == "Companion"
    in_use(new)
    history.append(new, "user", "hello there")
    assert "could not name chat" in capsys.readouterr().err
    in_use(None)
    assert _said(history, new) == ["hello there"] and history.get_chat(new).title == DEFAULT_TITLE
    history.append(new, "user", "the next one")
    assert history.get_chat(new).title == "the next one"


def test_a_new_title_does_not_end_a_roleplay(tmp_path: Path, in_use: InUse, monkeypatch: pytest.MonkeyPatch) -> None:
    history = ChatHistory(tmp_path)
    chat = history.create_roleplay_chat("Spies", SCENE)
    real = Path.read_bytes

    def read_bytes(path: Path) -> bytes:
        raw = real(path)
        in_use(chat)  # from now on
        return raw

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_bytes", read_bytes)
        with pytest.raises(PermissionError):
            history.set_title(chat, "Other spies")
    in_use(None)
    assert history.roleplay_scenario(chat) == SCENE and history.get_chat(chat).title == "Spies"


def test_a_roleplay_in_use_is_not_found_by_its_title(tmp_path: Path, in_use: InUse) -> None:
    history = ChatHistory(tmp_path)
    chat = history.create_chat("Companion")
    history.append(chat, "user", "hi")
    scene = history.create_roleplay_chat("Companion", SCENE)
    history.append(scene, "user", "I hide.")  # the newer one
    history.list_chats()
    in_use(scene)
    assert history.find_titled("Companion") == chat


# ----------------------------------------------------------------- the brain


async def test_a_scene_in_use_is_no_normal_turn_and_keeps_the_message(world: SimpleNamespace, in_use: InUse) -> None:
    world.history.append(world.scene, "assistant", "You hide.")
    in_use(world.scene)
    for text in ("I shoot him.", "And I run."):
        with pytest.raises(PermissionError):
            await world.brain.companion_turn(text, world.scene, input_source="discord", speaker=OWNER)
    assert world.model.asked == [] and world.memory.used == [] and not (world.folder / "mood.json").exists()
    kept = json.loads((world.folder / "unanswered.json").read_text(encoding="utf-8"))
    assert [entry["content"] for entry in kept[world.scene]] == ["I shoot him.", "And I run."]

    in_use(None)
    result = await world.brain.companion_turn("Anyone there?", world.scene, input_source="discord", speaker=OWNER)
    system, contents = world.model.asked[0]
    assert SCENE in system and "I shoot him." in contents and "And I run." in contents
    assert result.new_memory is None and world.memory.used == [] and not (world.folder / "mood.json").exists()
    assert _said(world.history, world.scene) == ["You hide.", "I shoot him.", "And I run.", "Anyone there?", "Hm."]
    assert json.loads((world.folder / "unanswered.json").read_text(encoding="utf-8")) == {}


async def test_a_timers_turn_in_a_scene_in_use_keeps_nothing(world: SimpleNamespace, in_use: InUse) -> None:
    in_use(world.scene)
    with pytest.raises(PermissionError):
        await world.brain.companion_turn("(look at this)", world.scene, input_source="watch")
    with pytest.raises(PermissionError):
        await world.brain.proactive_turn("Say hi.", world.scene)
    assert world.model.asked == [] and not (world.folder / "unanswered.json").exists()


async def test_what_is_only_recorded_is_not_sent_again_and_not_remembered(
    world: SimpleNamespace, in_use: InUse, capsys: pytest.CaptureFixture[str],
) -> None:
    turns = [{"role": "user", "content": "/roll 1d6"}, {"role": "assistant", "content": "A 4."}]
    in_use(world.scene)
    assert await world.brain.record_turns(world.scene, turns, OWNER) == 2
    await world.brain.note_reaction("[thumbs up]", world.scene, OWNER)
    assert world.memory.used == [] and "brain warning" in capsys.readouterr().err
    in_use(None)
    assert _said(world.history, world.scene) == ["/roll 1d6", "A 4.", "[thumbs up]"]


# --------------------------------------------------------------- the service


async def test_the_service_shows_what_it_can_and_calls_no_scene_a_normal_chat(tmp_path: Path, in_use: InUse) -> None:
    history = ChatHistory(tmp_path / "history")
    config = AppConfig()
    config.paths.memory_dir, config.paths.requests_log = str(tmp_path / "memory"), str(tmp_path / "requests.jsonl")
    config.memory.enabled = False
    scene, chat = history.create_roleplay_chat("Spies", SCENE), history.create_chat("Companion")
    config.discord.active_chat_id = scene
    server = CompanionService(config, FakeBrain(), FakeTTS(), history=history)
    base = f"http://127.0.0.1:{await server.start(port=0, background=False)}"
    try:
        async with aiohttp.ClientSession(headers={"Authorization": f"Bearer {server.token}"}) as http:
            async def get(path: str) -> tuple[int, Any]:
                async with http.get(base + path) as response:
                    return response.status, await response.json() if response.status == 200 else None

            in_use(scene)
            _, status = await get("/status")
            assert status["chats_count"] == 2 and status["active_chat"]["chat_id"] == scene
            assert (await get(f"/rp/meta/{scene}"))[0] == 500  # the bot takes a null mode for a normal chat
            assert (await get(f"/rp/meta/{chat}"))[0] == 200
            with pytest.raises(PermissionError):
                server._proactive_chat_is_roleplay()  # and the scheduler makes no turn then
            in_use(None)
            _, status = await get("/status")
            assert status["chats_count"] == 2 and status["active_chat"] == {"chat_id": scene, "title": "Spies"}
            assert server._chat_titles() == {scene: None, chat: "Companion"}
    finally:
        await server.stop()
