"""Slash commands in the chat history: the bot's recorder and ``POST /history/append``. Offline."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
import types
from typing import Any

import aiohttp
import pytest

discord = pytest.importorskip("discord")

from core.brain import CompanionBrain  # noqa: E402
from core.companion_service import CompanionService  # noqa: E402
from core.config import AppConfig, load_config, save_config  # noqa: E402
from core.fakes import FakeBrain, FakeTTS  # noqa: E402
from core.history import ChatHistory  # noqa: E402
from core.memory import MemoryStore  # noqa: E402
from discord_bot.client import NeuroBot  # noqa: E402
from discord_bot.command_log import ARGS_MAX_CHARS, REPLY_KEY, REPLY_MAX_CHARS, CommandLog, command_line  # noqa: E402
from discord_bot.config import DiscordConfig, load_discord_config  # noqa: E402
from discord_bot.rp import ThreadRegistry  # noqa: E402
from discord_bot.service_client import ServiceUnavailable  # noqa: E402

MAIN_ID, FRIENDS_ID, THREAD_ID, OWNER_ID, GUEST_ID = 42, 43, 1000, 7, 8
RP_CHAT = "2026-12-22-2115"


# --------------------------------------------------------------------- the bot


class FakeService:
    def __init__(self) -> None:
        self.posts: list[tuple[str, Any]] = []
        self.asked: list[str] = []
        self.modes: dict[str, str] = {}  # path -> mode
        self.result: Any = {"ok": True, "appended": 2}

    async def get_json(self, path: str) -> Any:
        self.asked.append(path)
        return {"mode": self.modes[path]} if path in self.modes else None

    async def post_json(self, path: str, body: Any, timeout_s: float | None = None) -> Any:
        self.posts.append((path, body))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def _interaction(reply: str | None = "Sunny.", *, original: Any = None, channel_id: int = MAIN_ID, user_id: int = OWNER_ID,
                 bot: bool = False, **options: Any) -> Any:
    async def original_response() -> Any:
        if isinstance(original, Exception):
            raise original
        return types.SimpleNamespace(content=original)

    return types.SimpleNamespace(
        namespace=list(options.items()), channel_id=channel_id, original_response=original_response,
        user=types.SimpleNamespace(id=user_id, display_name="Ric" if user_id == OWNER_ID else "Alice", bot=bot),
        extras={} if reply is None else {REPLY_KEY: reply},
    )


def _command(name: str) -> Any:
    return types.SimpleNamespace(qualified_name=name)


def _recorder(service: FakeService, **config: Any) -> CommandLog:
    settings = {"channels": {str(MAIN_ID): "Companion", str(FRIENDS_ID): "Friends"}, **config}
    roleplays = ThreadRegistry()
    roleplays.add(THREAD_ID, chat_id=RP_CHAT, title="Noir", scenario_preview="")
    return CommandLog(DiscordConfig(guild_id=1, chat_channel_id=MAIN_ID, owner_user_id=OWNER_ID, **settings), service,
                      roleplays)


async def _record(interaction: Any, name: str = "search", **config: Any) -> FakeService:
    service = FakeService()
    await _recorder(service, **config).completed(interaction, _command(name))
    return service


def _contents(service: FakeService) -> list[str]:
    [(_path, body)] = service.posts
    assert [turn["role"] for turn in body["turns"]] == ["user", "assistant"]
    return [turn["content"] for turn in body["turns"]]


async def test_a_command_and_its_answer_are_two_turns() -> None:
    service = await _record(_interaction("Sunny [1].", query="weather"))
    assert service.posts == [("/history/append", {
        "chat_id": "Companion", "speaker": {"id": "7", "name": "Ric", "is_owner": True},
        "turns": [{"role": "user", "content": "/search weather"}, {"role": "assistant", "content": "Sunny [1]."}],
    })]


def test_the_command_line() -> None:
    def line(name: str, **options: Any) -> str:
        return command_line(_interaction(**options), _command(name))

    file = object.__new__(discord.Attachment)
    file.filename = "house.md"
    assert line("chats") == "/chats"
    assert line("rp start", scenario="a  noir\ndetective", title=None) == "/rp start a noir detective"
    assert line("remind in", duration="5m", text="tea") == "/remind in duration=5m text=tea"
    private = line("remind in", duration="5m", text="tea", private=True)
    assert private == "/remind in duration=5m text=(private) private=True"
    assert "text=tea" in line("remind in", duration="5m", text="tea", private=False)
    assert line("doc add", file=file) == "/doc add file:house.md"
    assert line("memory add", file=file, note="x") == "/memory add file:house.md note=x"
    assert line("join", channel=types.SimpleNamespace(name="General")) == "/join General"
    long = line("search", query="x" * 500)
    assert len(long) == len("/search ") + ARGS_MAX_CHARS and long.endswith("…")


async def test_the_answer_is_cut() -> None:
    answer = _contents(await _record(_interaction("y" * 3000)))[1]
    assert len(answer) == REPLY_MAX_CHARS and answer.endswith("…")


@pytest.mark.parametrize(("original", "answer"), [
    ("Joined General.", "Joined General."),
    ("", "Ran /join General."), (None, "Ran /join General."), ("Thinking...", "Ran /join General."),
    ("Bot is thinking...", "Ran /join General."), ("Neuro is thinking…", "Ran /join General."),
    (discord.ClientException("no channel"), "Ran /join General."),
])
async def test_without_a_noted_answer_discord_is_asked(original: Any, answer: str) -> None:
    service = await _record(_interaction(None, original=original, channel="General"), "join")
    assert _contents(service) == ["/join General", answer]


async def test_which_chat() -> None:
    async def chat(channel_id: int, **config: Any) -> str | None:
        service = await _record(_interaction(channel_id=channel_id), **config)
        return service.posts[0][1]["chat_id"] if service.posts else None

    assert await chat(MAIN_ID) == "Companion" and await chat(FRIENDS_ID) == "Friends"
    assert await chat(MAIN_ID, channels={}, active_chat_id="Main") == "Main"
    assert await chat(MAIN_ID, channels={str(FRIENDS_ID): "Friends"}, active_chat_id="Main") == "Main"
    assert await chat(99) is None
    assert await chat(THREAD_ID) is None and await chat(THREAD_ID, record_commands_in_roleplay=True) == RP_CHAT


async def test_a_mapped_channel_that_is_a_roleplay() -> None:
    for flag, recorded in ((False, 0), (True, 1)):
        service = FakeService()
        service.modes[f"/rp/meta/{RP_CHAT}"] = "roleplay"
        recorder = _recorder(service, channels={str(MAIN_ID): RP_CHAT}, record_commands_in_roleplay=flag)
        await recorder.completed(_interaction(), _command("status"))
        assert len(service.posts) == recorded


async def test_a_guest_is_a_guest() -> None:
    service = await _record(_interaction(user_id=GUEST_ID))
    assert service.posts[0][1]["speaker"] == {"id": "8", "name": "Alice", "is_owner": False}


async def test_switched_off_and_other_bots() -> None:
    assert (await _record(_interaction(), record_commands=False)).posts == []
    assert (await _record(_interaction(bot=True))).posts == []


@pytest.mark.parametrize("result", [ServiceUnavailable("HTTP 400"), RuntimeError("odd"), None])
async def test_a_failure_is_only_logged(result: Any, caplog: pytest.LogCaptureFixture) -> None:
    service = FakeService()
    service.result = result
    await _recorder(service).completed(_interaction(query="secret plans"), _command("search"))
    assert len(service.posts) == 1  # never sent twice
    [record] = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert "not recorded" in record.getMessage() and "secret" not in caplog.text


# ------------------------------------------ through discord.py's own command tree


class TreeInteraction:
    """Enough of an interaction for ``CommandTree._call``, which finds, runs and reports a command."""

    type = discord.InteractionType.application_command

    def __init__(self, data: dict[str, Any]) -> None:
        self.data, self.command_failed, self.extras = {"type": 1, **data}, False, {}
        self.channel_id, self.guild_id, self.guild = MAIN_ID, 1, None
        self.channel = types.SimpleNamespace(id=MAIN_ID)
        self.user = types.SimpleNamespace(id=OWNER_ID, display_name="Ric", bot=False)
        self.sent: list[str] = []
        self.followup = types.SimpleNamespace(send=self._send)
        self.response = types.SimpleNamespace(defer=self._defer, is_done=lambda: True, send_message=self._send)
        self._state = None

    command = property(lambda self: self._cs_command)
    namespace = property(lambda self: self._cs_namespace)

    async def _send(self, text: str, **_kw: Any) -> None:
        self.sent.append(text)

    async def _defer(self, **_kw: Any) -> None:
        pass


async def _run(data: dict[str, Any], fail: Exception | None = None) -> tuple[TreeInteraction, FakeService]:
    service = FakeService()
    bot = NeuroBot(DiscordConfig(guild_id=1, chat_channel_id=MAIN_ID, owner_user_id=OWNER_ID), service)  # type: ignore[arg-type]
    bot.loop = asyncio.get_running_loop()
    if fail is not None:
        async def broken(*_args: Any) -> None:
            raise fail

        bot.bridge.rp_status = broken  # type: ignore[method-assign]
    interaction = TreeInteraction(data)
    before = asyncio.all_tasks()
    bot.tree._from_interaction(interaction)  # type: ignore[arg-type]  # noqa: SLF001
    while new := asyncio.all_tasks() - before:  # the command, and then the event it causes
        await asyncio.gather(*new)
    return interaction, service


RP_STATUS = {"name": "rp", "options": [{"type": 1, "name": "status", "options": []}]}
CHATS = {"name": "chats", "options": []}


async def test_discord_reports_commands_and_subcommands() -> None:
    interaction, service = await _run(CHATS)
    assert interaction.sent == ["No chats yet."] and _contents(service) == ["/chats", "No chats yet."]
    _interaction_, service = await _run(RP_STATUS)
    assert _contents(service) == ["/rp status", "Not in roleplay."]


async def test_a_command_that_fails_is_recorded_once_as_an_error() -> None:
    interaction, service = await _run(RP_STATUS, fail=KeyError("private"))
    assert interaction.sent == ["That didn't work (KeyError)."]
    assert _contents(service) == ["/rp status", "[error] KeyError"]


async def test_an_unknown_command_is_not_recorded() -> None:
    bot = NeuroBot(DiscordConfig(guild_id=1, chat_channel_id=MAIN_ID), service := FakeService())  # type: ignore[arg-type]
    interaction = types.SimpleNamespace(command=None)
    await bot._on_command_error(interaction, discord.app_commands.CommandNotFound("old", []))  # type: ignore[arg-type]  # noqa: SLF001
    assert service.posts == []


# ----------------------------------------------------------------- the service


OWNER = {"id": "7", "name": "Ric", "is_owner": True}
GUEST = {"id": "8", "name": "Alice", "is_owner": False}
TURNS = [{"role": "user", "content": "/search weather"}, {"role": "assistant", "content": "Sunny [1]."}]


class NoModel:
    async def generate_json(self, *_a: Any, **_kw: Any) -> Any:
        raise AssertionError("no model call for a command")


class World:
    def __init__(self, tmp_path: Path) -> None:
        config = AppConfig()
        self.root = tmp_path
        self.history = ChatHistory(tmp_path / "history")
        self.memory = MemoryStore(config, embedder=lambda _t: [1.0, 0.0], embedding_dim=2, base_dir=tmp_path)
        brain = CompanionBrain(config, NoModel(), self.history, self.memory, mood_path=tmp_path / "mood.json",
                               schema=object())
        self.server = CompanionService(config, brain, FakeTTS(), history=self.history)
        self.base = ""

    async def append(self, chat_id: Any, speaker: Any = OWNER, turns: Any = TURNS, token: str | None = None) -> tuple[int, Any]:
        headers = {"Authorization": f"Bearer {self.server.token if token is None else token}"}
        async with aiohttp.ClientSession(headers=headers) as s:
            body = {"chat_id": chat_id, "speaker": speaker, "turns": turns}
            async with s.post(f"{self.base}/history/append", json=body) as r:
                return r.status, await r.json()

    def stored(self) -> list[tuple[str, str, str]]:
        assert self.memory.connection is not None
        return self.memory.connection.execute("SELECT kind, speaker_id, content FROM memory_entries ORDER BY id").fetchall()


@pytest.fixture
async def world(tmp_path: Path) -> Any:
    world = World(tmp_path)
    world.base = f"http://127.0.0.1:{await world.server.start(port=0, background=False)}"
    yield world
    await world.server.stop()
    world.memory.close()


async def test_append_writes_history_and_memory_and_nothing_else(world: World) -> None:
    chat = world.history.create_chat("Companion")
    world.history.set_last_chat_id(chat)
    assert await world.append(chat) == (200, {"ok": True, "appended": 2})
    assert world.history.load_messages(chat) == TURNS
    assert world.stored() == [("turn", "owner", "/search weather"), ("turn", "owner", "Sunny [1].")]
    assert [(t["role"], t["content"]) for t in world.memory.read_recent()] == [tuple(t.values()) for t in TURNS]
    assert not (world.root / "mood.json").exists() and world.memory.learned.waiting_speakers() == []


async def test_the_recent_buffer_is_the_owners_terminal_chat_only(world: World) -> None:
    other = world.history.create_chat("Friends")
    world.history.set_last_chat_id(mine := world.history.create_chat("Companion"))
    await world.append(other)
    await world.append(mine, GUEST)
    assert world.memory.read_recent() == []
    assert [speaker for _kind, speaker, _text in world.stored()] == ["owner", "owner", "8", "8"]
    assert {hit["content"] for hit in world.memory.retrieve("weather", speaker_id="8")} == {t["content"] for t in TURNS}
    assert len(world.memory.retrieve("weather", 10, speaker_id="owner")) == 2


async def test_a_title_finds_its_chat_and_an_unknown_one_makes_none(world: World) -> None:
    chat = world.history.create_chat("Friends")
    world.history.create_roleplay_chat("Noir", "a scenario")
    assert (await world.append("Friends"))[0] == 200 and world.history.load_messages(chat) == TURNS
    for unknown in ("Nobody", "Noir", "2020-01-01-0000", "../x", "", None):
        assert await world.append(unknown) == (400, {"error": "unknown_chat"})
    assert len(world.history.list_chats()) == 2


async def test_a_roleplay_stays_out_of_memory(world: World) -> None:
    chat = world.history.create_roleplay_chat("Noir", "a scenario")
    assert (await world.append(chat))[0] == 200
    assert len(world.history.load_messages(chat)) == 2 and world.stored() == []


async def test_a_memory_that_fails_does_not_undo_the_history(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    chat = world.history.create_chat("Companion")
    monkeypatch.setattr(world.memory, "add_turn", lambda *_a, **_kw: 1 / 0)
    assert (await world.append(chat))[0] == 200 and world.history.load_messages(chat) == TURNS


async def test_bad_requests_and_the_token(world: World) -> None:
    chat = world.history.create_chat("Companion")
    assert (await world.append(chat, token="nope"))[0] == 401
    for turns in ([], None, "x", ["x"], [{"role": "system", "content": "x"}], [*TURNS, {"role": "user"}]):
        assert await world.append(chat, turns=turns) == (400, {"error": "invalid_turns"})
    for speaker in (None, {"name": "Alice", "is_owner": False}):  # nobody is taken for the owner by mistake
        assert await world.append(chat, speaker) == (400, {"error": "invalid_turns"})
    assert world.history.load_messages(chat) == []


async def test_the_next_prompt_shows_the_command(world: World) -> None:
    chat = world.history.create_chat("Companion")
    await world.append(chat)
    seen: list[Any] = []

    class Model:
        async def generate_json(self, _system: str, contents: Any, _schema: Any, **_kw: Any) -> Any:
            seen.extend(part["text"] for turn in contents for part in turn["parts"])
            return {"reply": "The weather."}

    world.server.brain.model = Model()  # type: ignore[attr-defined]
    await world.server.brain.companion_turn("what did I search?", chat_id=chat)
    assert seen[-3:] == ["/search weather", "Sunny [1].", "what did I search?"]


def test_the_settings(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text("[discord]\nguild_id = 1\n", encoding="utf-8")
    assert load_discord_config(path).record_commands and not load_discord_config(path).record_commands_in_roleplay
    path.write_text("[discord]\nrecord_commands = false\nrecord_commands_in_roleplay = true\n", encoding="utf-8")
    save_config(load_config(path), path)
    config = load_discord_config(path)
    assert not config.record_commands and config.record_commands_in_roleplay


async def test_the_fake_brain_can_record_too() -> None:
    assert await FakeBrain().record_turns("x", TURNS, OWNER) == 2
