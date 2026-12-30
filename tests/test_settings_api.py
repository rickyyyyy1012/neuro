"""GET and POST /settings, POST /keys: what can be set, what is refused, what is saved, and what the running service uses at once.

Offline, in temporary folders, with a credential store of its own.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, fields, is_dataclass
import json
from pathlib import Path
import random
import subprocess
import sys
import tomllib
from typing import Any, get_type_hints

import aiohttp
import keyring
import pytest

from core import companion_service, settings_schema as schema
from core.brain import CompanionBrain
from core.companion_service import CompanionService
from core.config import AppConfig, DiscordSection, IdleSection, load_config, save_config
from core.fakes import FakeBrain, FakeTTS
from core.features._registry import FeatureContext
from core.features.settings_api import KEYS, setup
from core.history import ChatHistory
from core.idle import IdleController
from core.memory import MemoryStore
from core.quota import QuotaGuard, model_now
from core.settings_schema import DETAILS, SECTIONS, SETTINGS, InvalidSettings, validate

ROOT = Path(__file__).resolve().parents[1]
CONFIG = """\
[model]
default = "first"
fallback = "second"
max_prompt_tokens = 15000

[memory]
recent_buffer_size = 20

[memory.summaries]
guest_summary_every_turns = 30
note = "mine"

[discord]
guild_id = 123456789012345678
chat_channel_id = 223456789012345678
owner_user_id = 323456789012345678
mirror_terminal = false
active_chat_id = "Companion"

[discord.channels]
223456789012345678 = "Companion"
423456789012345678 = "Friends"

[companion]
max_reply_chars = 300

[custom]
keep = [1, 2.5, "three"]
when = 2026-12-23T10:00:00Z

[custom.deeper.still]
x = { y = "z" }

[[custom.rows]]
a = 1

[[custom.rows]]
a = 2
"""
SECRET = "sk-test-SECRET-123"


class Store:
    """The credential store."""

    def __init__(self) -> None:
        self.data: dict[tuple[str, str], str] = {}
        self.error: Exception | None = None

    def get(self, service: str, username: str) -> str | None:
        return self.data.get((service, username))

    def set(self, service: str, username: str, value: str) -> None:
        if self.error is not None:
            raise self.error
        self.data[service, username] = value


@pytest.fixture(autouse=True)
def store(monkeypatch: pytest.MonkeyPatch) -> Store:
    found = Store()
    monkeypatch.setattr(keyring, "get_password", found.get)
    monkeypatch.setattr(keyring, "set_password", found.set)
    for variable, _service, _username in KEYS.values():
        monkeypatch.delenv(variable, raising=False)
    return found


@pytest.fixture
def path(tmp_path: Path) -> Path:
    found = tmp_path / "config.toml"
    found.write_text(CONFIG, encoding="utf-8")
    return found


class Client:
    def __init__(self, session: aiohttp.ClientSession, base: str, token: str) -> None:
        self.session, self.base, self.auth = session, base, {"Authorization": f"Bearer {token}"}

    async def get(self) -> tuple[int, dict[str, Any]]:
        async with self.session.get(f"{self.base}/settings", headers=self.auth) as r:
            assert r.headers["Cache-Control"] == "no-store"
            return r.status, await r.json()

    async def post(self, where: str, body: Any) -> tuple[int, dict[str, Any]]:
        data = body if isinstance(body, str) else json.dumps(body)
        headers = {**self.auth, "Content-Type": "application/json"}
        async with self.session.post(f"{self.base}/{where}", headers=headers, data=data) as r:
            assert r.headers["Cache-Control"] == "no-store"
            return r.status, await r.json()


@asynccontextmanager
async def serving(config: AppConfig, path: Path | None, memory: Any = None) -> AsyncIterator[Client]:
    feature = setup(FeatureContext(config, model=None, history=None, memory=memory, config_path=path))
    server = CompanionService(config, FakeBrain(), FakeTTS(), features=[feature])
    port = await server.start(port=0, background=False)
    try:
        async with aiohttp.ClientSession() as session:
            yield Client(session, f"http://127.0.0.1:{port}", server.token)
    finally:
        await server.stop()


def by_name(answer: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {f"{section['name']}.{found['key']}": found for section in answer["sections"] for found in section["fields"]}


# ------------------------------------------------------------------ the list


def _names(cls: type, prefix: str = "") -> set[str]:
    """Every field of the dataclass and of those in it. Written without ``core.settings_schema`` on purpose."""
    found: set[str] = set()
    for name, hint in get_type_hints(cls).items():
        found |= _names(hint, f"{prefix}{name}.") if is_dataclass(hint) else {prefix + name}
    return found


def test_every_field_is_listed_with_its_texts_and_who_must_restart() -> None:
    from discord_bot.config import DiscordConfig

    bot = {f.name: getattr(DiscordConfig(), f.name) for f in fields(DiscordConfig)}
    for name in [f.name for f in fields(DiscordSection)] + ["watch"]:
        del bot[name]
    assert schema.BOT_FIELDS == bot
    assert set(SETTINGS) == _names(AppConfig) | {f"discord.{name}" for name in bot}
    # A new field shows up without this, as one that needs a restart of everything. Look at who reads it, and add it.
    assert set(DETAILS) == set(SETTINGS)
    assert set(schema.TITLES) == set(SECTIONS)
    for name, details in DETAILS.items():
        assert details.label and details.help.endswith("."), name
        assert details.restart and set(details.restart) <= {"none", "service", "bot", "terminal"}, name
        assert not ({"none", "service"} <= set(details.restart)), name


def test_a_new_field_and_section_show_up_by_themselves() -> None:
    @dataclass
    class Inner:
        words: list[str] = field(default_factory=list)

    @dataclass
    class New:
        some_number: int = 3
        inner: Inner = field(default_factory=Inner)

    # The annotations of this module are texts, and the classes are local.
    New.__annotations__, Inner.__annotations__ = {"some_number": int, "inner": Inner}, {"words": list[str]}
    number, words = schema._settings_of(New, "new")
    assert (number.name, number.kind, number.live) == ("new.some_number", "integer", False)
    assert (words.name, words.kind, words.restarts) == ("new.inner.words", "string_list", ["service", "bot", "terminal"])


def test_what_is_written_down_twice_is_the_same() -> None:
    from core import tts
    from core.features import web_search
    from discord_bot import config as bot
    from discord_bot.features.doc_rag import MAX_UPLOAD_MB
    from discord_bot.watch import MIN_INTERVAL_S
    from providers import gemini
    from ui import settings, theme

    assert schema.THINKING_LEVELS == settings.THINKING_LEVELS and schema.PROVIDERS == settings.PROVIDERS
    assert schema.THEME_NAMES == theme.THEME_NAMES and schema.ICON_SETS == theme.ICON_SETS
    assert schema.LISTEN_MODES == bot.LISTEN_MODES and schema.WHISPER_MODELS == bot.WHISPER_MODELS
    assert DETAILS["watch.interval_s"].min == MIN_INTERVAL_S and DETAILS["doc_rag.max_file_mb"].max == MAX_UPLOAD_MB
    assert KEYS == {
        "gemini": (gemini.ENV_API_KEY, gemini.KEYRING_SERVICE, gemini.KEYRING_USERNAME),
        "fish": (tts.ENV_FISH_KEY, tts.KEYRING_SERVICE, tts.KEYRING_USERNAME),
        "discord": (bot.TOKEN_ENV, bot.KEYRING_SERVICE, bot.KEYRING_USER),
        "langsearch": (web_search.ENV_LANGSEARCH_KEY, web_search.KEYRING_SERVICE, web_search.KEYRING_USERNAME),
    }


def test_the_service_does_not_import_the_bot_or_the_terminal() -> None:
    code = (
        "import sys, core.features.settings_api\n"
        "print([m for m in sys.modules if m.split('.')[0] in ('ui', 'textual', 'discord_bot', 'discord')])"
    )
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert done.stdout.strip() == "[]", done.stderr


# ------------------------------------------------------------------------ GET


async def test_the_values_come_from_the_file_each_time(path: Path, store: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    store.data["neuro-chat", "api_key"] = SECRET
    monkeypatch.setenv("FISH_API_KEY", SECRET)
    config = AppConfig()  # not what is in the file
    async with serving(config, path) as client:
        status, answer = await client.get()
        assert status == 200 and answer["writable"] is True
        found = by_name(answer)
        assert found["model.default"]["value"] == "first" and found["memory.summaries.guest_summary_every_turns"]["value"] == 30
        assert found["quota.daily_limit"]["value"] == 500  # not in the file
        assert found["discord.mirror_terminal"]["value"] is False and found["discord.enabled"]["value"] is True
        assert found["discord.guild_id"]["value"] == "123456789012345678" and found["discord.guild_id"]["type"] == "string"
        assert found["discord.owner_user_id"]["value"] == "323456789012345678"
        assert found["discord.channels"]["value"] == {"223456789012345678": "Companion", "423456789012345678": "Friends"}
        assert found["model.thinking_level"]["options"] == list(schema.THINKING_LEVELS) and found["model.thinking_level"]["type"] == "enum"
        assert found["consolidation.hour_local"]["min"] == 0 and found["consolidation.hour_local"]["max"] == 23
        assert found["personality.system_prompt"]["type"] == "text" and "options" not in found["model.default"]
        assert "discord.channels" in answer["restart_required"] and "companion.max_reply_chars" in answer["hot_reloadable"]
        assert answer["keys"] == {
            "gemini": {"stored": True, "source": "keyring"}, "fish": {"stored": True, "source": "environment"},
            "discord": {"stored": False, "source": None}, "langsearch": {"stored": False, "source": None},
        }
        assert SECRET not in json.dumps(answer)

        path.write_text(CONFIG.replace('"first"', '"edited"').replace("[companion]", '[companion]\nenabled = false'), encoding="utf-8")
        assert by_name((await client.get())[1])["model.default"]["value"] == "edited"


@pytest.mark.parametrize("text", [
    "[model\n", "[model]\ndefault = 'a'\ndefault = 'b'\n", b"\xff\xfe\x00",
])
async def test_a_broken_file_is_an_error_and_stays_as_it_is(path: Path, text: str | bytes) -> None:
    path.write_bytes(text if isinstance(text, bytes) else text.encode())
    before, config = path.read_bytes(), AppConfig()
    async with serving(config, path) as client:
        for status, answer in (await client.get(), await client.post("settings", {"companion": {"max_reply_chars": 50}})):
            assert status == 503 and answer["error"] == "config_unreadable" and "config.toml" in answer["message"]
    assert path.read_bytes() == before and config == AppConfig()


@pytest.mark.parametrize("text", [
    "[model]\nmax_prompt_tokens = 'many'\n", "memory = 5\n", "[discord]\nguild_id = 'x'\n", "[discord]\nchannels = 3\n",
    "[quota]\ndaily_limit = inf\n",
])
async def test_a_senseless_value_is_shown_as_its_default_and_stays(path: Path, text: str) -> None:
    """The service starts with such a file (tests/test_config_values.py), so the page must work with it too."""
    path.write_text(text, encoding="utf-8")
    defaults = schema.values(AppConfig(), {})
    async with serving(load_config(path), path) as client:
        status, answer = await client.get()
        assert status == 200 and {name: found["value"] for name, found in by_name(answer).items()} == defaults
        assert (await client.post("settings", {"companion": {"max_reply_chars": 50}}))[0] == 200
    assert path.read_text(encoding="utf-8").startswith(text) and load_config(path).companion.max_reply_chars == 50


# ----------------------------------------------------------------- validation


REFUSED: list[tuple[Any, str]] = [
    ([], "sections"),
    ({"nothing": {}}, "nothing"),
    ({"model": 5}, "model"),
    ({"model": {"nothing": 1}}, "nothing"),
    ({"memory": {"summaries": {"enabled": False}}}, "summaries"),
    ({"memory": {"summaries.enabled": False}}, "summaries.enabled"),
    # types
    ({"companion": {"max_reply_chars": True}}, "companion.max_reply_chars"),
    ({"companion": {"max_reply_chars": "5"}}, "companion.max_reply_chars"),
    ({"companion": {"max_reply_chars": 50.0}}, "companion.max_reply_chars"),
    ({"companion": {"max_reply_chars": None}}, "companion.max_reply_chars"),
    ({"tts": {"timeout_s": "20"}}, "tts.timeout_s"),
    ({"tts": {"timeout_s": False}}, "tts.timeout_s"),
    ({"memory": {"enabled": 1}}, "memory.enabled"),
    ({"memory": {"enabled": "true"}}, "memory.enabled"),
    ({"tts": {"voice_id": 5}}, "tts.voice_id"),
    ({"discord": {"screen_trigger_phrases": "look"}}, "discord.screen_trigger_phrases"),
    ({"discord": {"screen_trigger_phrases": ["look", 5]}}, "discord.screen_trigger_phrases"),
    ({"discord": {"screen_trigger_phrases": ["look"] * 51}}, "discord.screen_trigger_phrases"),
    # what JSON cannot say, but Python's parser takes
    ('{"tts": {"timeout_s": NaN}}', "tts.timeout_s"),
    ('{"tts": {"timeout_s": Infinity}}', "tts.timeout_s"),
    ('{"tts": {"timeout_s": 1e999}}', "tts.timeout_s"),
    ('{"tts": {"timeout_s": 1' + "0" * 400 + "}}", "tts.timeout_s"),
    # text
    ({"tts": {"voice_id": "a\nb"}}, "tts.voice_id"),
    ({"tts": {"voice_id": "a\x00b"}}, "tts.voice_id"),
    ({"tts": {"voice_id": "x" * 201}}, "tts.voice_id"),
    ({"tts": {"voice_id": "\ud800"}}, "tts.voice_id"),
    ({"personality": {"system_prompt": "a\x07"}}, "personality.system_prompt"),
    # ranges and options
    ({"companion": {"max_reply_chars": 0}}, "companion.max_reply_chars"),
    ({"tools": {"max_rounds": 11}}, "tools.max_rounds"),
    ({"model": {"thinking_level": "A LOT"}}, "model.thinking_level"),
    ({"discord": {"voice_listen": "everyone"}}, "discord.voice_listen"),
    ({"model": {"default": "  "}}, "model.default"),
    ({"discord": {"active_chat_id": ""}}, "discord.active_chat_id"),
    ({"brief": {"time_local": "25:00"}}, "brief.time_local"),
    ({"brief": {"time_local": "nine"}}, "brief.time_local"),
    # two fields that must fit together, also if one of them stays as it is (the file has the defaults)
    ({"idle": {"proactive_min_s": 500}}, "idle.proactive_min_s"),
    ({"idle": {"proactive_max_s": 100}}, "idle.proactive_max_s"),
    ({"idle": {"sleepy_after_s": 700.5}}, "idle.sleepy_after_s"),
    ({"quota": {"switch_model_at": 501}}, "quota.switch_model_at"),
    ({"quota": {"daily_limit": 100}}, "quota.daily_limit"),
    # read-only, also with the value that it has
    ({"discord": {"owner_user_id": "323456789012345678"}}, "discord.owner_user_id"),
    ({"service": {"host": "0.0.0.0"}}, "service.host"),
]


async def test_a_wrong_change_is_refused_as_a_whole(path: Path) -> None:
    config = load_config(path)
    before = path.read_bytes()
    async with serving(config, path) as client:
        for patch, names in REFUSED:
            if isinstance(patch, dict) and "companion" not in patch:
                patch = {"companion": {"max_reply_chars": 111}, **patch}  # this one would be fine
            status, answer = await client.post("settings", patch)
            assert (status, answer["error"]) == (400, "invalid_settings"), patch
            assert names in answer["message"], (patch, answer["message"])
        assert path.read_bytes() == before and config == load_config(path)
        assert [p.name for p in path.parent.iterdir()] == ["config.toml"]


def test_what_is_risky_is_read_only() -> None:
    read_only = {name for name, details in DETAILS.items() if details.read_only}
    assert {f"discord.{key}" for key in ("guild_id", "chat_channel_id", "owner_user_id", "channels")} < read_only
    assert {"paths.memory_dir", "paths.logs_dir", "paths.requests_log", "service.host", "service.port", "backup.path"} < read_only
    for name in read_only:
        setting = SETTINGS[name]
        with pytest.raises(InvalidSettings, match=f"{name} can only be changed in config.toml"):
            validate({setting.section: {setting.key: "x"}}, {})


@pytest.mark.parametrize(("argument", "bad", "patch"), [
    ("thinking_level", "much", {"model": {"thinking_level": "much"}}),
    ("provider", "openai", {"app": {"provider": "openai"}}),
    ("model_name", " ", {"model": {"default": " "}}),
    ("max_prompt_tokens", "0", {"model": {"max_prompt_tokens": 0}}),
    ("max_prompt_tokens", "x", {"model": {"max_prompt_tokens": "x"}}),
    ("recent_buffer_size", "0", {"memory": {"recent_buffer_size": 0}}),
    ("summarize_every_n_turns", "-1", {"memory": {"summarize_every_n_turns": -1}}),
    ("retrieval_top_k", "0", {"memory": {"retrieval_top_k": 0}}),
    ("theme", "pink", {"ui": {"theme": "pink"}}),
    ("icon_set", "emoji", {"ui": {"icon_set": "emoji"}}),
])
def test_the_rules_are_those_of_f1(argument: str, bad: str, patch: dict[str, Any]) -> None:
    from ui.settings import validate_settings

    form: dict[str, Any] = dict(
        base_config=AppConfig(), system_prompt="", model_name="m", model_fallback="", thinking_level="LOW", max_prompt_tokens="1",
        provider="fake", memory_enabled=True, recent_buffer_size="1", summarize_every_n_turns="0", retrieval_top_k="1",
    )
    validate_settings(**form)
    with pytest.raises(ValueError) as theirs:
        validate_settings(**{**form, argument: bad})
    with pytest.raises(InvalidSettings) as ours:
        validate(patch, schema.values(AppConfig(), {}))
    assert str(ours.value).endswith(str(theirs.value))


def test_a_mistake_that_is_in_the_file_already_does_not_block_other_changes() -> None:
    config = AppConfig(idle=IdleSection(proactive_min_s=900, proactive_max_s=100))
    current = schema.values(config, {})
    assert validate({"idle": {"quiet_after_s": 5}}, current) == {"idle.quiet_after_s": 5.0}
    assert validate({"idle": {"proactive_min_s": 50}}, current) == {"idle.proactive_min_s": 50.0}


# ----------------------------------------------------------------------- save


async def test_only_what_changed_is_written(path: Path) -> None:
    config = load_config(path)
    expected = tomllib.loads(CONFIG)
    async with serving(config, path) as client:
        # Somebody edits the file while the page is open.
        path.write_text(CONFIG.replace('keep = [1, 2.5, "three"]', 'keep = "edited"').replace('"second"', '"other"'), encoding="utf-8")
        expected["custom"]["keep"], expected["model"]["fallback"] = "edited", "other"
        status, answer = await client.post("settings", {
            "companion": {"max_reply_chars": 200},
            "memory.summaries": {"guest_summary_every_turns": 12},
            "discord": {"mirror_terminal": True, "voice_listen": "OFF", "screen_trigger_phrases": [" look here ", " "]},
            "idle": {"scheduler_interval_s": 10, "quiet_after_s": 45},  # the second one is the default
            "model": {"default": "first", "thinking_level": "high"},
            "personality": {"system_prompt": "One.\r\nTwo.\n"},
        })
    assert status == 200 and answer == {
        "ok": True,
        "hot_reloaded": ["companion.max_reply_chars", "memory.summaries.guest_summary_every_turns", "model.thinking_level"],
        "restart_required": [
            "discord.mirror_terminal", "discord.voice_listen", "discord.screen_trigger_phrases", "idle.scheduler_interval_s",
            "model.thinking_level", "personality.system_prompt"],
        "restart_targets": {
            "bot": ["discord.mirror_terminal", "discord.voice_listen", "discord.screen_trigger_phrases"],
            "service": ["idle.scheduler_interval_s"],
            "terminal": ["model.thinking_level", "personality.system_prompt"],
        },
    }
    expected["companion"]["max_reply_chars"] = 200
    expected["memory"]["summaries"]["guest_summary_every_turns"] = 12
    expected["discord"] |= {"mirror_terminal": True, "voice_listen": "off", "screen_trigger_phrases": ["look here"]}
    expected["idle"] = {"scheduler_interval_s": 10.0}
    expected["model"]["thinking_level"] = "HIGH"
    expected["personality"] = {"system_prompt": "One.\nTwo.\n"}
    assert tomllib.loads(path.read_text(encoding="utf-8")) == expected
    # What needs a restart is not half in use until then. Neither is what somebody else changed in the file.
    assert config.idle.scheduler_interval_s == 30 and config.discord.voice_listen == "owner" and config.model.fallback == "second"
    assert config.companion.max_reply_chars == 200 and config.memory.summaries.guest_summary_every_turns == 12


async def test_saving_what_is_there_already_changes_nothing(path: Path) -> None:
    path.write_text("# mine\n" + CONFIG, encoding="utf-8")
    before, config = path.read_bytes(), load_config(path)
    async with serving(config, path) as client:
        patch: dict[str, dict[str, Any]] = {}
        for name, found in by_name((await client.get())[1]).items():
            if not found["read_only"]:
                patch.setdefault(name.rpartition(".")[0], {})[found["key"]] = found["value"]
        nothing = {"ok": True, "restart_required": [], "hot_reloaded": [], "restart_targets": {}}
        assert await client.post("settings", patch) == (200, nothing)
        assert await client.post("settings", {}) == (200, nothing)
    assert path.read_bytes() == before  # with its comments


async def test_a_setting_that_was_edited_in_the_file_is_used_after_it_is_saved(path: Path) -> None:
    config = load_config(path)
    path.write_text(CONFIG.replace("max_reply_chars = 300", "max_reply_chars = 100"), encoding="utf-8")
    before = path.read_bytes()
    async with serving(config, path) as client:
        _status, answer = await client.post("settings", {"companion": {"max_reply_chars": 100}})
        assert answer["hot_reloaded"] == ["companion.max_reply_chars"] and config.companion.max_reply_chars == 100
        assert path.read_bytes() == before
        # The other way round: the service still has the old value, the file does not.
        config.companion.max_reply_chars = 90
        _status, answer = await client.post("settings", {"companion": {"max_reply_chars": 90}})
        assert answer["hot_reloaded"] == ["companion.max_reply_chars"] and load_config(path).companion.max_reply_chars == 90


async def test_a_save_changes_its_line_and_nothing_else(path: Path) -> None:
    path.write_text(CONFIG.replace("max_reply_chars = 300", "max_reply_chars = 300 # short"), encoding="utf-8")
    before = path.read_text(encoding="utf-8")
    async with serving(load_config(path), path) as client:
        status, _answer = await client.post("settings", {"companion": {"max_reply_chars": 50}, "tools": {"max_rounds": 2}})
    assert status == 200
    assert path.read_text(encoding="utf-8") == before.replace("= 300 # short", "= 50 # short") + "\n[tools]\nmax_rounds = 2\n"


async def test_a_file_that_cannot_be_written(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(_source: Any, _target: Any) -> None:
        raise PermissionError(13, "Permission denied")

    config, before = load_config(path), path.read_bytes()
    monkeypatch.setattr("core.config.os.replace", refuse)
    async with serving(config, path) as client:
        status, answer = await client.post("settings", {"companion": {"max_reply_chars": 50}})
    assert status == 503 and answer["error"] == "config_unwritable" and "Permission denied" in answer["message"]
    assert config.companion.max_reply_chars == 300 and path.read_bytes() == before
    assert [p.name for p in path.parent.iterdir()] == ["config.toml"]


async def test_without_a_config_file_nothing_can_be_saved() -> None:
    config = AppConfig()
    config.companion.max_reply_chars = 77
    async with serving(config, None) as client:
        status, answer = await client.get()
        assert status == 200 and answer["writable"] is False
        assert by_name(answer)["companion.max_reply_chars"]["value"] == 77
        status, answer = await client.post("settings", {"companion": {"max_reply_chars": 50}})
        assert (status, answer["error"]) == (409, "not_writable") and config.companion.max_reply_chars == 77


@pytest.mark.parametrize("content", ["", "# only a comment\n", None])
async def test_a_change_is_never_saved_to_an_empty_file(content: str | None, path: Path) -> None:
    """F1 or an editor may be writing it right now: the Discord ids would be gone."""
    config = load_config(path)
    path.unlink()
    if content is not None:
        path.write_text(content, encoding="utf-8")
    async with serving(config, path) as client:
        status, answer = await client.post("settings", {"quota": {"reserve_for_user": 50}})
        assert (status, answer["error"]) == (503, "config_unreadable")
        assert (await client.get())[0] == 503
    assert (path.read_text(encoding="utf-8") if path.exists() else None) == content
    assert config.quota.reserve_for_user == 100


def test_f1_never_leaves_an_empty_file(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_: Any) -> None:
        assert path.read_text(encoding="utf-8") == CONFIG  # what the service would read now
        raise OSError("disk full")

    config = load_config(path)
    monkeypatch.setattr("core.config.os.fsync", fail)
    with pytest.raises(OSError):
        save_config(config, path)
    assert [file.name for file in path.parent.iterdir()] == [path.name] and path.read_text(encoding="utf-8") == CONFIG


@pytest.mark.parametrize("extra", ["[watch]\ninterval_s = inf\n", "[idle]\nproactive_min_s = nan\n"])
async def test_a_number_that_json_does_not_have_is_never_sent(extra: str, path: Path) -> None:
    path.write_text(CONFIG + extra, encoding="utf-8")
    async with serving(AppConfig(), path) as client:
        status, answer = await client.get()
        found = by_name(answer)
        assert status == 200 and (found["watch.interval_s"]["value"], found["idle.proactive_min_s"]["value"]) == (600, 180)
        assert (await client.post("settings", {"idle": {"proactive_max_s": 900}}))[0] == 200
    assert extra.splitlines()[1] in path.read_text(encoding="utf-8")


async def test_the_main_chat_must_be_one_of_the_channels(path: Path) -> None:
    async with serving(load_config(path), path) as client:
        status, answer = await client.post("settings", {"discord": {"active_chat_id": "Main"}})
        assert status == 400 and "discord.active_chat_id" in answer["message"] and "Companion" in answer["message"]
        path.write_text(CONFIG.replace('223456789012345678 = "Companion"\n423456789012345678 = "Friends"\n', ""), encoding="utf-8")  # then the bot follows the main chat
        assert (await client.post("settings", {"discord": {"active_chat_id": "Main"}}))[0] == 200


async def test_the_real_service_can_save(path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``_serve`` tells the features which file it has loaded. It is stopped there, before it listens or makes a backup."""
    class Stop(Exception):
        pass

    def features(context: FeatureContext) -> Any:
        context.memory.close()
        raise Stop(context.config_path)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(companion_service, "load_features", features)
    with pytest.raises(Stop) as stopped:
        await companion_service._serve(companion_service._parse_args(["--config", path.name]))
    assert stopped.value.args == (path.resolve(),)


@pytest.mark.parametrize(("restart", "names"), [
    # Read once, when the service starts. Each was looked up in the code that uses it.
    ("service", ["brain_ui.enabled", "brief.time_local", "companion.orphan_timeout_s", "idle.scheduler_interval_s",
                 "service.persistent", "service.shutdown_on_last_client"]),
    # The service and the bot use these.
    ("none bot", ["discord.active_chat_id", "discord.owner_name", "discord.owner_user_id", "doc_rag.max_file_mb",
                  "reminders.dm_option", "reminders.max_per_user", "search.owner_only"]),
    # The service and the terminal.
    ("none terminal", ["memory.enabled", "memory.recent_buffer_size", "memory.retrieval_top_k", "model.default", "model.fallback",
                       "model.max_prompt_tokens", "model.thinking_level", "quota.daily_limit", "quota.switch_model_at"]),
])
def test_who_must_restart(restart: str, names: list[str]) -> None:
    found = [name for name, setting in SETTINGS.items() if " ".join(setting.details.restart) == restart]
    assert sorted(set(found) - {"service.port"}) == names


@pytest.mark.parametrize("where", ["settings", "keys"])
async def test_the_token_must_be_in_the_header_and_the_body_json(path: Path, store: Store, where: str) -> None:
    before = path.read_bytes()
    async with serving(load_config(path), path) as client:
        body = json.dumps({"companion": {"max_reply_chars": 50}, "name": "fish", "value": SECRET})
        url, as_json = f"{client.base}/{where}", {"Content-Type": "application/json"}
        token = client.auth["Authorization"].removeprefix("Bearer ")
        for kwargs, status, code in (
            ({"headers": as_json}, 401, "unauthorized"),
            ({"headers": as_json, "params": {"token": token}}, 400, "token_in_address"),
            ({"headers": {**client.auth, **as_json}, "params": {"token": token}}, 400, "token_in_address"),
            ({"headers": {**client.auth, "Content-Type": "text/plain"}}, 400, "json_required"),
        ):
            async with client.session.post(url, data=body, **kwargs) as r:
                assert (r.status, (await r.json())["error"]) == (status, code)
        for bad in ("", "{", "[" * 100_000):
            status, answer = await client.post(where, bad)
            assert (status, answer["error"]) == (400, "bad_body")
    assert path.read_bytes() == before and not store.data


# ---------------------------------------------------------------- used at once


def _embed(text: str) -> list[float]:
    return [1.0, 0.0, 0.0, 0.0] if "coffee" in text else [0.0, 1.0, 0.0, 0.0]


async def test_the_service_uses_a_new_value_at_once(path: Path, tmp_path: Path) -> None:
    """The objects of the service are made first, on one config. Then it changes under them."""

    class Model:
        systems: list[str] = []

        async def generate_json(self, system: str, _contents: Any, _schema: Any, **_kw: Any) -> dict[str, Any]:
            self.systems.append(system)
            return {"reply": "word " * 100, "mood_delta": {}, "new_memory": None}

    config, model = load_config(path), Model()
    config.paths.memory_dir = str(tmp_path / "memory")
    brain = CompanionBrain(config, model, ChatHistory(tmp_path / "history"), mood_path=tmp_path / "mood.json", schema={})
    idle = IdleController(config, state_path=tmp_path / "idle.json", rng=random.Random(1), start=0.0)
    quota = QuotaGuard(config, log_path=tmp_path / "requests.jsonl")
    assert len((await brain.companion_turn("hi")).reply) > 250 and "Ada" not in model.systems[-1]
    async with serving(config, path) as client:
        _status, answer = await client.post("settings", {
            "companion": {"max_reply_chars": 40}, "discord": {"owner_name": "Ada", "active_chat_id": "Friends"},
            "idle": {"asleep_after_s": 50, "sleepy_after_s": 20}, "quota": {"reserve_for_user": 5000, "switch_model_at": 10},
        })
    assert answer["restart_targets"] == {"bot": ["discord.owner_name", "discord.active_chat_id"], "terminal": ["quota.switch_model_at"]}
    assert len((await brain.companion_turn("hi")).reply) <= 40 and "Ada" in model.systems[-1]
    assert brain.history.find_titled("Friends") is not None
    idle.tick(60.0, 0.0)
    assert idle.state.value == "asleep"
    assert not quota.can_proactive() and model_now(config, {"first": 10}) == "second"


async def test_the_voice_changes_at_once(path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from core.tts import ENV_FISH_KEY, FishTTS
    from tests.test_tts import _Resp, _Session

    monkeypatch.setenv(ENV_FISH_KEY, "k")
    config = load_config(path)
    session = _Session([_Resp(200, b"mp3"), _Resp(200, b"mp3")])
    tts = FishTTS(config, session=session, log_path=tmp_path / "tts.jsonl")
    await tts.synthesize("hi")
    async with serving(config, path) as client:
        assert (await client.post("settings", {"tts": {"voice_id": "new"}}))[1]["restart_targets"] == {}
    await tts.synthesize("hi")
    assert ["reference_id" in call["json"] for call in session.calls] == [False, True]


@pytest.mark.parametrize("name", [name for name, setting in SETTINGS.items() if setting.live and not setting.details.read_only])
async def test_everything_hot_changes_in_place(name: str, path: Path) -> None:
    """The objects of the service hold on to a section, or even read it from one that they were given."""
    setting, config = SETTINGS[name], load_config(path)
    part = schema._part(config, setting.section)
    old = schema.value_of(setting, config, {})
    details = setting.details
    new = {
        "boolean": lambda: not old, "enum": lambda: next(o for o in details.options if o != old), "string": lambda: "something else",
        "integer": lambda: int(old) + 1 if old != details.max else int(old) - 1, "number": lambda: float(old) + 1,
    }[setting.kind]()
    if name in ("doc_rag.max_file_mb", "idle.proactive_min_s"):
        new = old - 1
    if name == "discord.active_chat_id":
        new = "Friends"
    async with serving(config, path) as client:
        status, answer = await client.post("settings", {setting.section: {setting.key: new}})
    assert status == 200 and answer["hot_reloaded"] == [name], answer
    assert schema._part(config, setting.section) is part and getattr(part, setting.key) == new
    assert config == load_config(path)  # as after a restart


# --------------------------------------------------------------------- memory


@pytest.fixture
def make_memory(tmp_path: Path) -> Any:
    made: list[MemoryStore] = []

    def make(config: AppConfig) -> MemoryStore:
        made.append(MemoryStore(config, embedder=_embed, embedding_dim=4, base_dir=tmp_path / "data"))
        return made[-1]

    yield make
    for memory in made:
        memory.close()


async def test_the_memory_gets_the_values_that_it_copied(path: Path, make_memory: Callable[[AppConfig], MemoryStore]) -> None:
    config = load_config(path)
    memory = make_memory(config)
    for n in range(4):
        memory.add_fact(f"coffee {n}")
    assert len(memory.retrieve("coffee")) == 4
    async with serving(config, path, memory) as client:
        await client.post("settings", {"memory": {"retrieval_top_k": 2, "recent_buffer_size": 3}, "model": {"max_prompt_tokens": 99}})
        assert len(memory.retrieve("coffee")) == 2
        assert (memory.recent_buffer_size, memory.max_prompt_tokens) == (3, 99)
        await client.post("settings", {"memory": {"enabled": False}})
        assert not memory.enabled and memory.add_fact("no") == -1
        await client.post("settings", {"memory": {"enabled": True}})
        assert memory.enabled and memory.add_fact("yes") > 0


async def test_a_memory_that_was_off_is_opened(
    path: Path, make_memory: Callable[[AppConfig], MemoryStore], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path.write_text(CONFIG.replace("[memory]", "[memory]\nenabled = false"), encoding="utf-8")
    config = load_config(path)
    memory = make_memory(config)
    assert memory.connection is None

    def fail() -> None:
        raise OSError("no")

    async with serving(config, path, memory) as client:
        with monkeypatch.context() as patched:
            patched.setattr(memory, "_init_db", fail)
            _status, answer = await client.post("settings", {"memory": {"enabled": True, "retrieval_top_k": 9}})
        # Saved, but it takes a restart. The rest is in use.
        assert answer["hot_reloaded"] == ["memory.retrieval_top_k"] and answer["restart_targets"]["service"] == ["memory.enabled"]
        assert load_config(path).memory.enabled and not config.memory.enabled and not memory.enabled
        assert memory.retrieval_top_k == 9 and "OSError" in capsys.readouterr().err
        _status, answer = await client.post("settings", {"memory": {"enabled": True}})  # it is in the file already
        assert answer["hot_reloaded"] == ["memory.enabled"] and memory.enabled and memory.add_fact("yes") > 0


# ----------------------------------------------------------------------- keys


async def test_a_key_is_stored_and_never_shown(path: Path, store: Store, capfd: pytest.CaptureFixture[str]) -> None:
    async with serving(load_config(path), path) as client:
        for name, (_variable, service, username) in KEYS.items():
            status, answer = await client.post("keys", {"name": name, "value": f"  {SECRET}\n"})
            assert (status, answer) == (200, {"ok": True, "stored": True, "source": "keyring"})
            assert store.data.pop((service, username)) == SECRET and not store.data
    assert SECRET not in "".join(capfd.readouterr()) and SECRET not in path.read_text(encoding="utf-8")


async def test_the_environment_wins(path: Path, store: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DISCORD_TOKEN", "other")
    async with serving(load_config(path), path) as client:
        _status, answer = await client.post("keys", {"name": "discord", "value": SECRET})
        assert answer == {"ok": True, "stored": True, "source": "environment"} and store.data["discord", "token"] == SECRET


async def test_a_wrong_key_is_refused_without_repeating_it(path: Path, store: Store, capfd: pytest.CaptureFixture[str]) -> None:
    async with serving(load_config(path), path) as client:
        for body, code in (
            ({"name": "openai", "value": SECRET}, "unknown_key"), ({"name": ["fish"], "value": SECRET}, "unknown_key"),
            ({"value": SECRET}, "unknown_key"), ([SECRET], "unknown_key"),
            *(({"name": "fish", "value": value}, "invalid_key") for value in (
                None, 5, "", "  \n", [SECRET], f"{SECRET} x", f"{SECRET}\nx", f"{SECRET}\x00", f"{SECRET}\x7f", f"{SECRET}é",
                f"{SECRET}\u200b", SECRET * 100)),
        ):
            status, answer = await client.post("keys", body)
            assert (status, answer["error"]) == (400, code), code
            assert SECRET not in json.dumps(answer)
    assert not store.data and SECRET not in "".join(capfd.readouterr())


@pytest.mark.parametrize("silent", [False, True])
async def test_a_credential_store_that_fails(
    path: Path, store: Store, capfd: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch,
    silent: bool,
) -> None:
    if silent:
        monkeypatch.setattr(keyring, "set_password", lambda *_args: None)
    store.error = RuntimeError(f"cannot store {SECRET}")
    async with serving(load_config(path), path) as client:
        status, answer = await client.post("keys", {"name": "gemini", "value": SECRET})
    assert (status, answer["error"]) == (503, "key_not_stored")
    assert SECRET not in json.dumps(answer) + "".join(capfd.readouterr()) + caplog.text


async def test_the_credential_store_does_not_block_the_service(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    threads: list[threading.Thread] = []

    def slow(*_args: str) -> None:
        threads.append(threading.current_thread())

    monkeypatch.setattr(keyring, "get_password", slow)
    monkeypatch.setattr(keyring, "set_password", slow)
    async with serving(load_config(path), path) as client:
        await client.get()
        await client.post("keys", {"name": "gemini", "value": SECRET})
    assert len(threads) >= 6 and threading.main_thread() not in threads
