"""``/personality``, the file behind it, and what it changes in a turn. Offline."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import threading
import types
from typing import Any

import pytest

from core import companion_service, personality
from core.backups import MEMORY_FILES
from core.brain import HISTORY_TURNS, WRITTEN_SOURCES, CompanionBrain, in_another_voice
from core.config import AppConfig, PathsSection, save_config
from core.features import persona_notes
from core.features.guest_summary import SUMMARY_PROMPT
from core.history import ChatHistory
from core.mood import MoodState
from core.persona import COMPANION_SYSTEM_PROMPT, JSON_RULE, build_system_instruction, companion_prompt
from core.personality import DEFAULT, FILE_NAME, OWN_FILE, PERSONALITIES, Personality, read_own, select, selected

NOW = datetime(2026, 12, 23, 18, 0, tzinfo=timezone.utc)
OWNER_ID, GUEST_ID, CHANNEL_ID = 7, 8, 42
SUNNY, USUAL = (companion_prompt(name, written=True).rstrip() for name in ("sunny", DEFAULT))  # a typed message
SUNNY_SPOKEN = companion_prompt("sunny").rstrip()
CHANGED = "[Change of voice]"
RAW = {"reply": "hi", "mood_delta": {"energy": 0.1, "mischief": 0.1}, "new_memory": None, "react": None}


# -------------------------------------------------------------- the prompts


def test_the_default_is_the_prompt_she_always_had() -> None:
    assert COMPANION_SYSTEM_PROMPT.startswith("You are Neuro, a sharp-tongued, playful AI companion: dry, teasing, and warm underneath.\n\n- Reply")
    assert "\n- Dry wit over slapstick; deadpan lands best." in COMPANION_SYSTEM_PROMPT
    assert "drop the jokes and be kind.\n- Before a reply with a sum" in COMPANION_SYSTEM_PROMPT


@pytest.mark.parametrize("name", PERSONALITIES)
def test_only_the_voice_differs(name: str) -> None:
    """The output rules, and with them mood, memory and the limits on emoji and cues, are the same for every personality."""
    chosen, usual = PERSONALITIES[name], PERSONALITIES[DEFAULT]
    text = companion_prompt(name)
    assert text.replace(chosen.who, usual.who).replace(chosen.manner, usual.manner) == COMPANION_SYSTEM_PROMPT
    assert text.count(JSON_RULE) == 1 and "{" not in text
    assert all(line.startswith(("- ", "  ")) for line in chosen.manner.splitlines())


def test_discord_accepts_the_names() -> None:
    assert len(PERSONALITIES) <= 25 and all(1 <= len(name) <= 100 for name in PERSONALITIES)


@pytest.mark.parametrize("name", PERSONALITIES)
def test_the_change_is_mentioned_only_when_it_shows(name: str) -> None:
    mood = MoodState()
    plain = build_system_instruction(mood, NOW, personality=name)
    assert CHANGED not in plain
    noted = build_system_instruction(mood, NOW, personality=name, switched=True)
    assert noted.startswith(f"{plain}\n\n{CHANGED}\n") and noted.count(f"you are {PERSONALITIES[name].who}") == 1 and "{" not in noted


def test_her_role_stays_out_of_what_she_remembers() -> None:
    assert "Leave out her tone, her affection and any role of hers" in SUMMARY_PROMPT


# ----------------------------------------------------- the user's own ones

PIRATE = '[pirate]\nwho = "a pirate."\nmanner = """\n- Say arr.\n"""\nswitched = "Arr."\n'


def test_own_personalities_are_read_from_a_file(tmp_path: Path) -> None:
    path = tmp_path / "personalities.toml"
    assert read_own(path) == {}
    path.write_text("\ufeff" + PIRATE, encoding="utf-8")  # Notepad
    assert read_own(path) == {"pirate": Personality(who="a pirate.", manner="- Say arr.", switched="Arr.")}


@pytest.mark.parametrize("content", [
    "[pirate", "pirate = 3", '[pirate]\nwho = "x"', PIRATE.replace("a pirate.", " "), PIRATE.replace('"Arr."', "3"),
    PIRATE.replace("[pirate]", "[default]"), PIRATE.replace("[pirate]", f"[{'x' * 101}]"),
])
def test_a_mistake_in_the_file_does_not_stop_her(tmp_path: Path, capsys: pytest.CaptureFixture[str], content: str) -> None:
    path = tmp_path / "personalities.toml"
    path.write_text(content, encoding="utf-8")
    assert read_own(path) == {}
    error = capsys.readouterr().err
    assert "personalities.toml" in error and "pirate" not in error


def test_not_more_than_discord_can_list(tmp_path: Path) -> None:
    path = tmp_path / "personalities.toml"
    path.write_text("\n".join(PIRATE.replace("[pirate]", f"[p{n}]") for n in range(30)), encoding="utf-8")
    assert len(read_own(path)) == 24  # and the default


def test_the_file_stays_on_the_pc() -> None:
    assert OWN_FILE.parent == Path(__file__).resolve().parents[1] / "memory" and OWN_FILE.name in MEMORY_FILES
    assert "/memory/" in (OWN_FILE.parents[1] / ".gitignore").read_text("utf-8").splitlines()


# ----------------------------------------------------------------- the file


def test_switching_there_and_back(tmp_path: Path) -> None:
    folder = tmp_path / "memory"
    assert selected(folder) == DEFAULT
    assert not select(folder, DEFAULT) and not folder.exists()  # nothing to do, so nothing is written
    assert select(folder, "sunny") and selected(folder) == "sunny"
    assert not select(folder, "sunny") and selected(folder) == "sunny"
    assert select(folder, DEFAULT) and selected(folder) == DEFAULT
    assert [path.name for path in folder.iterdir()] == [FILE_NAME]


@pytest.mark.parametrize("content", [
    b"", b"{", b"\xff\xfe", b"null", b"[]", b"3", b"{}", b'{"name": null}', b'{"name": ["sunny"]}', b'{"name": "pirate"}',
    b"[" * 100_000,
])
def test_a_damaged_file_is_the_default_and_can_be_replaced(tmp_path: Path, content: bytes) -> None:
    (tmp_path / FILE_NAME).write_bytes(content)
    assert selected(tmp_path) == DEFAULT
    assert select(tmp_path, "sunny") and selected(tmp_path) == "sunny"


def test_a_file_edited_with_notepad(tmp_path: Path) -> None:
    (tmp_path / FILE_NAME).write_text('\ufeff{"name": "sunny"}\r\n', encoding="utf-8")
    assert selected(tmp_path) == "sunny"


def test_reading_while_it_is_being_replaced(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    select(tmp_path, "sunny")
    failures, waits, real = [persona_notes.FILE_ATTEMPTS - 1], [], Path.read_text

    def read_text(self: Path, *args: Any, **kwargs: Any) -> str:
        if failures[0]:
            failures[0] -= 1
            raise PermissionError("in use")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    monkeypatch.setattr(personality.time, "sleep", waits.append)
    assert selected(tmp_path) == "sunny"
    assert sum(waits) <= 0.01  # it is read on the event loop
    failures[0] = persona_notes.FILE_ATTEMPTS
    assert selected(tmp_path) == DEFAULT


def test_in_another_voice() -> None:
    def said(role: str, content: str = "x", **voice: str) -> dict[str, str]:
        return {"role": role, "content": content, **voice}

    usual, sunny = said("assistant"), said("assistant", personality="sunny")
    assert not in_another_voice([], DEFAULT) and not in_another_voice([], "sunny")
    assert in_another_voice([usual, said("user")], "sunny") and not in_another_voice([usual, said("user")], DEFAULT)
    assert in_another_voice([sunny], DEFAULT) and not in_another_voice([sunny], "sunny")
    assert not in_another_voice([said("user")], "sunny")
    assert not in_another_voice([said("user", "/mood"), usual], "sunny")  # the answer to a command is not hers
    assert in_another_voice([usual] + [said("user")] * (HISTORY_TURNS - 1), "sunny")
    assert not in_another_voice([usual] + [said("user")] * HISTORY_TURNS, "sunny")  # it is not in the prompt any more
    assert not in_another_voice([said("user", "/mood"), usual] + [said("user")] * (HISTORY_TURNS - 1), "sunny")


# ------------------------------------------------------------------- a turn


class Model:
    def __init__(self) -> None:
        self.systems: list[str] = []
        self.contents: list[Any] = []

    async def generate_json(self, system: str, contents: Any, _schema: Any, image: Any = None, *, source: str = "chat") -> Any:
        self.systems.append(system)
        self.contents.append(contents)
        return dict(RAW)


class Talk:
    """A brain with a clock that goes on by a minute for every turn."""

    def __init__(self, folder: Path) -> None:
        self.now, self.model, self.memory_dir = NOW, Model(), folder / "memory"
        self.history = ChatHistory(folder / "history", clock=lambda: self.now)
        self.brain = CompanionBrain(
            AppConfig(), self.model, self.history, mood_path=self.memory_dir / "mood.json", clock=lambda: self.now, schema={})

    async def say(self, text: str = "hey", **kwargs: Any) -> str:
        """The system instruction of the turn."""
        self.now += timedelta(minutes=1)
        await self.brain.companion_turn(text, **kwargs)
        return self.model.systems[-1]

    def switch(self, name: str) -> None:
        assert select(self.memory_dir, name)


async def test_a_switch_counts_from_the_next_message_on_and_keeps_the_rest(tmp_path: Path) -> None:
    talk = Talk(tmp_path)
    assert (await talk.say("one")).startswith(USUAL)
    mood, chat = (talk.memory_dir / "mood.json").read_bytes(), talk.brain.companion_chat_id()
    talk.switch("sunny")
    assert (talk.memory_dir / "mood.json").read_bytes() == mood
    system = await talk.say("two")
    assert system.startswith(SUNNY) and "Dry wit" not in system and CHANGED in system
    assert [c["parts"][0]["text"] for c in talk.model.contents[-1]] == ["one", "hi", "two"]  # the same conversation goes on
    talk.switch(DEFAULT)
    system = await talk.say("three")
    assert system.startswith(USUAL) and "sunny" not in system and CHANGED in system
    assert talk.brain.companion_chat_id() == chat
    voices = [entry.get("personality") for entry in talk.history.load_entries(chat)]
    assert voices == [None, None, None, "sunny", None, None]  # only a reply in another voice than the usual one says so


async def test_the_note_about_the_change_goes_away(tmp_path: Path) -> None:
    talk = Talk(tmp_path)
    await talk.say()
    talk.switch("sunny")
    noted = [CHANGED in await talk.say() for _ in range(HISTORY_TURNS // 2 + 2)]
    assert noted == [True] * (HISTORY_TURNS // 2) + [False] * 2  # a turn is two messages
    assert talk.model.systems[-1].startswith(SUNNY)


async def test_there_and_back_without_a_message_needs_no_note(tmp_path: Path) -> None:
    talk = Talk(tmp_path)
    await talk.say()
    talk.switch("sunny")
    talk.switch(DEFAULT)
    assert CHANGED not in await talk.say()


async def test_a_new_chat_needs_no_note(tmp_path: Path) -> None:
    talk = Talk(tmp_path)
    talk.switch("sunny")
    system = await talk.say()
    assert system.startswith(SUNNY) and CHANGED not in system


async def test_mood_does_not_depend_on_the_personality(tmp_path: Path) -> None:
    moods = []
    for name in PERSONALITIES:
        talk = Talk(tmp_path / name)
        if name != DEFAULT:
            talk.switch(name)
        await talk.say()
        moods.append((talk.memory_dir / "mood.json").read_text(encoding="utf-8"))
    assert len(set(moods)) == 1


async def test_where_it_applies(tmp_path: Path) -> None:
    talk = Talk(tmp_path)
    talk.switch("sunny")
    owner = {"id": str(OWNER_ID), "name": "Ric", "is_owner": True}
    for source in ("discord", "discord-voice", "discord-reaction", "watch", "terminal"):
        assert (await talk.say(input_source=source, speaker=owner)).startswith(
            SUNNY if source in WRITTEN_SOURCES else SUNNY_SPOKEN)
    await talk.brain.proactive_turn("Say something.")
    assert talk.model.systems[-1].startswith(SUNNY_SPOKEN)

    guest = {"id": str(GUEST_ID), "name": "Alice", "is_owner": False}
    system = await talk.say(input_source="discord", speaker=guest)
    assert system.startswith(USUAL) and CHANGED not in system
    scene = talk.history.create_roleplay_chat("Noir", "A noir detective.")
    system = await talk.say(chat_id=scene, speaker=owner)
    assert system.startswith(COMPANION_SYSTEM_PROMPT.rstrip()) and "ROLEPLAY MODE" in system and CHANGED not in system
    assert "personality" not in talk.history.load_entries(scene)[-1]


# -------------------------------------------------------------- the command

discord = pytest.importorskip("discord")

from discord_bot.client import NeuroBot  # noqa: E402
from discord_bot.config import DiscordConfig  # noqa: E402
from discord_bot.features import personality as feature  # noqa: E402
from discord_bot.features._registry import FEATURE_MODULES  # noqa: E402


class Service:
    def __init__(self) -> None:
        self.posts: list[str] = []

    async def get_json(self, _path: str) -> Any:
        return None

    async def post_json(self, path: str, _body: Any, timeout_s: float | None = None) -> Any:
        self.posts.append(path)
        return {"ok": True}


class Commands:
    def __init__(self, memory_dir: Path, owner: int = OWNER_ID) -> None:
        self.service = Service()
        config = DiscordConfig(guild_id=1, chat_channel_id=CHANNEL_ID, owner_user_id=owner, active_chat_id="Companion")
        self.bot = NeuroBot(config, self.service)  # type: ignore[arg-type]
        feature.setup(self.bot, lambda: AppConfig(paths=PathsSection(memory_dir=str(memory_dir))))
        self.command: Any = self.bot.tree.get_command("personality")

    async def __call__(self, name: str, *, user: int = OWNER_ID, channel: int = CHANNEL_ID) -> str:
        answers: list[str] = []

        async def answer(text: str, **_kw: Any) -> None:
            answers.append(text)

        async def defer(**_kw: Any) -> None: ...

        interaction = types.SimpleNamespace(
            user=types.SimpleNamespace(id=user, display_name="Ric", bot=False), channel_id=channel, extras={},
            namespace=[("name", name)], response=types.SimpleNamespace(send_message=answer, defer=defer),
            followup=types.SimpleNamespace(send=answer),
        )
        await self.command.callback(interaction, name)
        await self.bot.on_app_command_completion(interaction, self.command)
        text, = answers
        return text


def test_the_command_offers_every_personality(tmp_path: Path) -> None:
    assert "personality" in FEATURE_MODULES
    option, = Commands(tmp_path).command.parameters
    assert option.name == "name" and option.required
    assert [(choice.name, choice.value) for choice in option.choices] == [(name, name) for name in PERSONALITIES]
    assert {"default", "sunny"} <= set(PERSONALITIES)


async def test_the_command_switches(tmp_path: Path) -> None:
    commands = Commands(tmp_path)
    assert await commands(DEFAULT) == "I'm already on `default`."
    assert await commands("sunny") == PERSONALITIES["sunny"].switched
    assert selected(tmp_path) == "sunny"
    assert await commands("sunny") == "I'm already on `sunny`."
    assert await commands(DEFAULT) == PERSONALITIES[DEFAULT].switched
    assert selected(tmp_path) == DEFAULT
    assert await commands("pirate") == feature.UNKNOWN and "`sunny`" in feature.UNKNOWN
    assert commands.service.posts == []  # not in the chat history, unlike the other commands


async def test_who_may_switch_and_where(tmp_path: Path) -> None:
    commands, nobody = Commands(tmp_path), Commands(tmp_path, owner=0)
    assert await commands("sunny", user=GUEST_ID) == feature.OWNER_ONLY
    assert await nobody("sunny", user=0) == feature.NO_OWNER
    assert await commands("sunny", channel=43) == "Use this in the companion channel."
    assert list(tmp_path.iterdir()) == [] and commands.service.posts == []


async def test_a_file_that_cannot_be_written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    commands, failures, real = Commands(tmp_path), [persona_notes.FILE_ATTEMPTS], personality.os.replace

    def replace(source: Any, target: Any) -> None:
        if failures[0]:
            failures[0] -= 1
            raise PermissionError("in use")
        real(source, target)

    monkeypatch.setattr(personality.os, "replace", replace)
    monkeypatch.setattr(persona_notes, "FILE_RETRY_S", 0)
    assert await commands("sunny") == feature.NOT_SAVED
    assert selected(tmp_path) == DEFAULT
    failures[0] = persona_notes.FILE_ATTEMPTS - 1  # it is only tried again so often
    assert await commands("sunny") == PERSONALITIES["sunny"].switched


async def test_the_brain_hears_what_the_command_wrote(tmp_path: Path) -> None:
    talk = Talk(tmp_path)
    await Commands(talk.memory_dir)("sunny")
    assert (await talk.say()).startswith(SUNNY)


async def test_the_file_is_written_in_a_thread(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    threads: list[threading.Thread] = []
    monkeypatch.setattr(feature, "select", lambda *_args: threads.append(threading.current_thread()) or True)
    await Commands(tmp_path)("sunny")
    assert threads and threads[0] is not threading.main_thread()


async def test_a_reaction_to_the_answer_stays_out_of_the_chat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bridge, turns = Commands(tmp_path).bot.bridge, []
    bridge.bot_user_id = 99

    async def send_chat(text: str, *_args: Any, **_kw: Any) -> None:
        turns.append(text)

    async def react_to(content: str) -> None:
        async def fetch_message(_id: int) -> Any:
            return types.SimpleNamespace(author=types.SimpleNamespace(id=99), content=content)

        monkeypatch.setattr(bridge, "_channel", lambda _id: types.SimpleNamespace(fetch_message=fetch_message))
        await bridge.on_reaction(types.SimpleNamespace(
            user_id=OWNER_ID, channel_id=CHANNEL_ID, message_id=5, member=None, emoji="\u2764"))

    monkeypatch.setattr(bridge.service, "send_chat", send_chat, raising=False)
    for chosen in PERSONALITIES.values():
        await react_to(chosen.switched)
    assert turns == []
    await react_to("I'm so happy for you!")
    assert len(turns) == 1


async def test_the_service_and_the_bot_mean_the_same_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The bot writes to ``[paths] memory_dir``; the brain reads next to its mood file."""
    class Stop(Exception): ...

    given: dict[str, Any] = {}

    def brain(*_args: Any, **kwargs: Any) -> None:
        given.update(kwargs)
        raise Stop

    monkeypatch.setattr("core.brain.CompanionBrain", brain)
    for name in ("core.memory.MemoryStore", "providers.gemini.GeminiProvider", "core.history.ChatHistory"):
        monkeypatch.setattr(name, lambda *_args: None)
    path = tmp_path / "config.toml"
    save_config(AppConfig(paths=PathsSection(memory_dir=str(tmp_path / "m"), requests_log=str(tmp_path / "r.jsonl"))), path)
    with pytest.raises(Stop):
        await companion_service._serve(companion_service._parse_args(["--config", str(path)]))
    assert Path(given["mood_path"]).parent == tmp_path / "m"
