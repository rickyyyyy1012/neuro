"""Phase 13: roleplay chats in history, the brain, the service and the terminal. Offline: the model is a fake."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import aiohttp
import pytest

from core import companion_service as service_module
from core.brain import TITLE_PROMPT, CompanionBrain
from core.companion_service import CompanionService
from core.config import AppConfig, DiscordSection, IdleSection, MemorySection, RoleplaySection, load_config, save_config
from core.fakes import FakeBrain, FakeTTS
from core.history import ChatHistory
from core.idle import IdleController
from core.memory import MemoryStore
from core.mood import MoodState
from core.persona import roleplay_block
from providers.fake import FakeProvider
from ui.chat import ChatApp

NOW = datetime(2026, 12, 22, 21, 15, tzinfo=timezone.utc)
SCENARIO = "a noir detective and a talking cat {in} 1940s London"
RAW = {
    "reply": "Rain again.", "mood_delta": {"energy": 0.2, "mischief": 0.2}, "new_memory": "The user is a detective.",
    "react": None,
}


class FakeModel:
    def __init__(self, raw: Any = None) -> None:
        self.raw = RAW if raw is None else raw
        self.calls: list[dict[str, Any]] = []

    async def generate_json(self, system: str, contents: Any, schema: Any, image: Any = None, *, source: str = "chat") -> Any:
        self.calls.append({"system": system, "contents": contents, "source": source})
        if isinstance(self.raw, Exception):
            raise self.raw
        return dict(self.raw)


class SpyMemory:
    """Remembers one fact and a summary, and records whether anyone asked or told it something."""

    enabled = True

    def __init__(self) -> None:
        self.calls: list[str] = []

    def retrieve(self, _query: str, speaker_id: str, context: Any = ()) -> list[dict[str, str]]:
        self.calls.append("retrieve")
        return [{"kind": "fact", "content": "likes espresso"}]

    def read_summary(self) -> str:
        self.calls.append("summary")
        return "They talked about work."

    def has_fact(self, _fact: str, speaker_id: str) -> bool:
        return False

    def add_fact(self, _fact: str, speaker_id: str) -> None:
        self.calls.append("add_fact")


def _history(tmp_path: Path) -> ChatHistory:
    return ChatHistory(tmp_path / "history", clock=lambda: NOW)


def _brain(tmp_path: Path, model: Any = None, memory: Any = None, config: AppConfig | None = None) -> CompanionBrain:
    return CompanionBrain(config or AppConfig(), model or FakeModel(), _history(tmp_path), memory,
                          mood_path=tmp_path / "mood.json", clock=lambda: NOW)


# --------------------------------------------------------------- history


def test_roleplay_meta(tmp_path: Path) -> None:
    history = _history(tmp_path)
    normal, chat = history.create_chat("Companion"), history.create_roleplay_chat("Cat Noir", SCENARIO)
    assert history.get_meta(chat) == {
        "type": "meta", "id": chat, "title": "Cat Noir", "created_at": NOW.isoformat(), "mode": "roleplay",
        "scenario": SCENARIO,
    }
    assert history.get_meta(normal) == {
        "type": "meta", "id": normal, "title": "Companion", "created_at": NOW.isoformat(),
    }
    assert history.roleplay_scenario(chat) == SCENARIO and history.roleplay_scenario(normal) is None
    history.set_title(chat, "Renamed in F4")
    assert history.roleplay_scenario(chat) == SCENARIO


def test_get_meta_of_what_is_not_there(tmp_path: Path) -> None:
    history = _history(tmp_path)
    assert history.get_meta("2026-01-01-0000") == {} and history.get_meta("../Companion") == {}
    chat = history.create_chat()
    for broken in (b"", b"not json\n", b"[1]\n", b"\xff\xfe\n", b'{"role": "user"}\n'):
        (tmp_path / "history" / f"{chat}.jsonl").write_bytes(broken)
        assert history.get_meta(chat) == {}


def test_update_title_rewrites_the_meta_line_only(tmp_path: Path) -> None:
    history = _history(tmp_path)
    chat = history.create_roleplay_chat("Old", SCENARIO)
    history.append(chat, "user", "caf\u00e9")
    path = tmp_path / "history" / f"{chat}.jsonl"
    with path.open("ab") as f:
        f.write(b'{"broken": \n{"role":"user",  "content":"odd   spacing"}\n')
    before = path.read_bytes().split(b"\n", 1)[1]
    meta = history.get_meta(chat)
    history.update_title(chat, "  New \n title ")
    assert path.read_bytes().split(b"\n", 1)[1] == before
    assert history.get_meta(chat) == {**meta, "title": "New title"}


# ----------------------------------------------------------------- brain


async def test_a_roleplay_turn_is_kept_apart_from_everything_else(tmp_path: Path) -> None:
    model, memory = FakeModel({**RAW, "reply": "word " * 200}), SpyMemory()
    brain = _brain(tmp_path, model, memory)
    MoodState(energy=0.4, mischief=0.4, updated_at=NOW).save(tmp_path / "mood.json")
    mood_before = (tmp_path / "mood.json").read_bytes()
    chat = brain.history.create_roleplay_chat("Cat Noir", SCENARIO)
    brain.history.append(chat, "assistant", "The cat blinks.")

    result = await brain.companion_turn("I light a cigarette", chat_id=chat, input_source="discord")
    system = model.calls[0]["system"]
    assert system.endswith("\n\n" + roleplay_block(SCENARIO)) and f"Scenario: {SCENARIO}" in system
    assert "ROLEPLAY MODE \u2014 active." in system and "Current time:" in system
    assert "Your last message to this user" not in system and "[Memory Summary]" not in system
    assert "[Limits] reply is at most 600 characters." in system
    assert [c["parts"][0]["text"] for c in model.calls[0]["contents"]] == ["The cat blinks.", "I light a cigarette"]
    assert memory.calls == [] and result.new_memory is None
    assert (tmp_path / "mood.json").read_bytes() == mood_before and result.mood["energy"] == pytest.approx(0.4)
    assert 300 < len(result.reply) <= 600
    assert [m["role"] for m in brain.history.load_messages(chat)] == ["assistant", "user", "assistant"]


async def test_a_normal_turn_is_unchanged(tmp_path: Path) -> None:
    model, memory = FakeModel({**RAW, "reply": "word " * 500}), SpyMemory()
    brain = _brain(tmp_path, model, memory)
    MoodState(energy=0.4, mischief=0.4, updated_at=NOW).save(tmp_path / "mood.json")
    chat = brain.history.create_chat("Companion")
    brain.history.append(chat, "assistant", "hm")
    result = await brain.companion_turn("hi", chat_id=chat)
    system = model.calls[0]["system"]
    assert "ROLEPLAY" not in system and "Your last message to this user was just now." in system
    assert "They talked about work." in system and "[Limits] reply is at most 1800 characters." in system
    assert "likes espresso" in model.calls[0]["contents"][0]["parts"][0]["text"]
    assert memory.calls == ["retrieve", "summary", "add_fact"] and result.new_memory == RAW["new_memory"]
    assert result.mood["energy"] == pytest.approx(0.6, abs=0.02) and len(result.reply) <= 1800


async def test_the_roleplay_cap_is_configurable(tmp_path: Path) -> None:
    model = FakeModel({**RAW, "reply": "word " * 200})
    brain = _brain(tmp_path, model, config=AppConfig(roleplay=RoleplaySection(reply_max_chars=50)))
    chat = brain.history.create_roleplay_chat("Cat Noir", SCENARIO)
    assert len((await brain.companion_turn("hi", chat_id=chat)).reply) <= 50
    assert "at most 50 characters" in model.calls[0]["system"]


async def test_a_roleplay_named_like_a_channels_chat_does_not_take_it_over(tmp_path: Path) -> None:
    model = FakeModel()
    brain = _brain(tmp_path, model)
    normal = brain.history.create_chat("Companion")
    roleplay = brain.history.create_roleplay_chat("Companion", SCENARIO)  # newer, so it is found first
    await brain.companion_turn("hi", chat_id="Companion", input_source="discord")
    assert "ROLEPLAY" not in model.calls[0]["system"] and brain.companion_chat_id() == normal
    assert len(brain.history.load_messages(normal)) == 2 and brain.history.load_messages(roleplay) == []


async def test_title_prompt(tmp_path: Path) -> None:
    model = FakeModel({"title": ' "The Cat and the Detective" '})
    assert await _brain(tmp_path, model).roleplay_title(SCENARIO) == "The Cat and the Detective"
    call, = model.calls
    assert call["system"] == TITLE_PROMPT and call["contents"][0]["parts"] == [{"text": SCENARIO}]
    assert call["source"] == "title"


# --------------------------------------------------------------- service


class Client:
    """A running service and a session that has its token."""

    def __init__(self, tmp_path: Path, brain: Any, **kw: Any) -> None:
        self.history = _history(tmp_path)
        self.service = CompanionService(kw.pop("config", AppConfig()), brain, FakeTTS(), history=self.history, **kw)

    async def __aenter__(self) -> Client:
        self.base = f"http://127.0.0.1:{await self.service.start(port=0, background=False)}"
        self.http = aiohttp.ClientSession()
        self.auth: dict[str, str] = {"Authorization": f"Bearer {self.service.token}"}
        return self

    async def __aexit__(self, *_exc: Any) -> None:
        await self.http.close()
        await self.service.stop()

    async def call(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        async with self.http.request(method, self.base + path, json=body, headers=self.auth) as r:
            return r.status, await r.json()


async def test_start_with_a_title(tmp_path: Path) -> None:
    brain = FakeBrain()
    async with Client(tmp_path, brain) as c:
        status, chat = await c.call("POST", "/rp/start", {"scenario": f"  {SCENARIO}\n", "title": " Cat\n Noir "})
        assert status == 200 and brain.calls == []
        assert chat == {"ok": True, "chat_id": chat["chat_id"], "title": "Cat Noir", "scenario": SCENARIO}
        meta = c.history.get_meta(chat["chat_id"])
        assert (meta["mode"], meta["title"], meta["scenario"]) == ("roleplay", "Cat Noir", SCENARIO)
        _status, chat = await c.call("POST", "/rp/start", {"scenario": SCENARIO, "title": "x" * 150})
        assert chat["title"] == "x" * 100


@pytest.mark.parametrize(("raw", "title"), [
    ({"title": "The Cat and the Detective"}, "The Cat and the Detective"),
    ({"title": "y" * 150}, "y" * 100),
    ({"title": "  "}, SCENARIO[:40].strip()),
    ({}, SCENARIO[:40].strip()),
    (RuntimeError("down"), SCENARIO[:40].strip()),
])
async def test_start_without_a_title_asks_the_model(tmp_path: Path, raw: Any, title: str) -> None:
    async with Client(tmp_path, _brain(tmp_path, FakeModel(raw))) as c:
        status, chat = await c.call("POST", "/rp/start", {"scenario": SCENARIO, "title": " "})
        assert status == 200 and chat["title"] == title == c.history.get_meta(chat["chat_id"])["title"]


async def test_a_slow_title_falls_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Slow(FakeBrain):
        async def roleplay_title(self, scenario: str) -> str:
            await asyncio.Event().wait()
            return ""

    monkeypatch.setattr(service_module, "TITLE_TIMEOUT_S", 0.01)
    async with Client(tmp_path, Slow()) as c:
        assert (await c.call("POST", "/rp/start", {"scenario": "short one"}))[1]["title"] == "short one"


async def test_bad_requests_create_nothing(tmp_path: Path) -> None:
    async with Client(tmp_path, FakeBrain()) as c:
        for body in ({"scenario": " \n"}, {"scenario": "x" * 2001}, {}, ["scenario"]):
            assert await c.call("POST", "/rp/start", body) == (400, {"error": "invalid_scenario"})
        assert c.history.list_chats() == []
        assert (await c.call("POST", "/rp/start", {"scenario": "x" * 2000}))[0] == 200
        c.auth = {}
        for method, path in (("POST", "/rp/start"), ("POST", "/rp/rename"), ("GET", "/rp/meta/2026-12-22-2115")):
            assert (await c.call(method, path, {"scenario": "s"}))[0] == 401
        assert len(c.history.list_chats()) == 1


async def test_rename_and_meta(tmp_path: Path) -> None:
    async with Client(tmp_path, FakeBrain()) as c:
        chat = c.history.create_roleplay_chat("Old", "long  scenario " * 20)
        normal = c.history.create_chat("Companion")
        assert await c.call("POST", "/rp/rename", {"chat_id": chat, "new_title": "z" * 150}) == (200, {"ok": True})
        status, meta = await c.call("GET", f"/rp/meta/{chat}")
        assert status == 200 and meta["mode"] == "roleplay" and meta["title"] == "z" * 100
        assert meta["scenario_preview"].startswith("long scenario long") and len(meta["scenario_preview"]) <= 120
        assert (await c.call("GET", f"/rp/meta/{normal}"))[1] == {
            "mode": None, "scenario_preview": "", "title": "Companion"}
        assert (await c.call("POST", "/rp/rename", {"chat_id": chat, "new_title": " "}))[0] == 400
        assert (await c.call("POST", "/rp/rename", {"chat_id": "2020-01-01-0000", "new_title": "a"}))[0] == 404
        assert (await c.call("GET", "/rp/meta/nope"))[0] == 404


async def test_the_channel_id_is_logged(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    async with Client(tmp_path, FakeBrain()) as c:
        url = f"{c.base}/ws?client=discord"
        async with c.http.ws_connect(url, headers=c.auth) as ws:
            await ws.send_json({"type": "chat", "text": "secret", "chat_id": "2026-12-22-2115", "channel_id": 77})
            assert (await ws.receive_json(timeout=5))["error"] == "unknown_chat"  # there is none, but it was asked
    err = capsys.readouterr().err
    assert "discord turn, chat '2026-12-22-2115', channel 77" in err and "secret" not in err


class Quota:
    def can_proactive(self, now: object = None) -> bool:
        return True


@pytest.mark.parametrize("roleplay", [True, False])
async def test_no_proactive_turn_into_a_roleplay(tmp_path: Path, roleplay: bool) -> None:
    history = _history(tmp_path)
    chat = history.create_roleplay_chat("Cat Noir", SCENARIO) if roleplay else history.create_chat("Companion")
    config = AppConfig(
        idle=IdleSection(proactive_min_s=10, proactive_max_s=10, proactive_max_per_hour=2), discord=DiscordSection(active_chat_id=chat)
    )
    idle = IdleController(config, state_path=tmp_path / "idle.json", start=1000.0)
    brain = FakeBrain()
    async with Client(tmp_path, brain, config=config, idle=idle, quota=Quota(), clock=lambda: 1000.0) as c:
        async with c.http.ws_connect(f"{c.base}/ws", headers=c.auth):
            event = await c.service.scheduler_tick(1060.0)
    assert (event is None) is roleplay and len(brain.calls) == (0 if roleplay else 1)
    assert bool(idle.proactive_times) is not roleplay  # a skipped turn uses up no cooldown and no seed


# -------------------------------------------------------------- terminal


class RecordingProvider(FakeProvider):
    def __init__(self) -> None:
        super().__init__()
        self.requests: list[tuple[list[dict[str, str]], str]] = []

    async def stream_chat(self, messages: Any, system: str) -> Any:
        self.requests.append((list(messages), system))
        yield "The cat blinks."


async def test_the_terminal_without_a_service_follows_the_chat_too(tmp_path: Path) -> None:
    history = _history(tmp_path)
    normal, roleplay = history.create_chat("Companion"), history.create_roleplay_chat("Cat Noir", SCENARIO)
    history.append(normal, "user", "hello")
    history.set_last_chat_id(roleplay)
    config = AppConfig(memory=MemorySection(summarize_every_n_turns=2))
    memory = MemoryStore(config, base_dir=tmp_path / "memory", embedder=lambda _t: [1.0, 0.0, 0.0, 0.0], embedding_dim=4)
    memory.add_fact("likes espresso")
    provider = RecordingProvider()
    app = ChatApp(provider=provider, config=config, memory=memory, history=history,
                  config_path=tmp_path / "config.toml", system_prompt="Be brief.")
    try:
        async with app.run_test() as pilot:
            for text in ("I light a cigarette", "I pet the cat"):
                app.query_one("Input").value = text  # type: ignore[attr-defined]
                await pilot.press("enter")
                await app.workers.wait_for_complete()
                await pilot.pause()
            messages, system = provider.requests[-1]
            assert len(provider.requests) == 2  # no summary was made
            assert system == "Be brief.\n\n" + roleplay_block(SCENARIO)
            assert [m["content"] for m in messages] == ["I light a cigarette", "The cat blinks.", "I pet the cat"]
            assert memory.turn_count() == 0
            assert len(history.load_messages(roleplay)) == 4

            empty = history.create_roleplay_chat("Not begun", SCENARIO)
            app._open_chat(empty)  # noqa: SLF001
            app._open_chat(normal)  # noqa: SLF001
            assert history.exists(empty)  # leaving a normal chat without a message deletes it
    finally:
        memory.close()


# ---------------------------------------------------------------- config


def test_roleplay_section(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text("[roleplay]\n", encoding="utf-8")
    assert load_config(path).roleplay == RoleplaySection(reply_max_chars=600, cast_enabled=True)  # the defaults
    path.write_text("[roleplay]\nreply_max_chars = 200\ncast_enabled = false\n", encoding="utf-8")
    config = load_config(path)
    assert config.roleplay == RoleplaySection(reply_max_chars=200, cast_enabled=False)
    save_config(config, path)  # a save from the terminal keeps the section
    assert load_config(path).roleplay == RoleplaySection(reply_max_chars=200, cast_enabled=False)
