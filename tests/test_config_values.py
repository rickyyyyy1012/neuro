"""What somebody writes into config.toml by hand: a value that makes no sense must neither stop Neuro nor mean something else."""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys
from typing import Any

import pytest

from core import companion_service
from core.config import AppConfig, load_config, save_config
from core.settings_schema import SETTINGS, read_file, unread, usable, validate, values, write_file
from discord_bot.config import load_discord_config

ROOT = Path(__file__).resolve().parent.parent
BOM = b"\xef\xbb\xbf"
SECRET = "123456789012345678"


def _file(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    return path


def _get(config: Any, name: str) -> Any:
    for part in name.split("."):
        config = getattr(config, part)
    return config


@pytest.mark.parametrize(("text", "name", "allowed"), [
    ('[brain_ui]\nactions_enabled = "maybe"', "brain_ui.actions_enabled", "true or false"),
    ('[brief]\nenabled = ""', "brief.enabled", "true or false"),
    ("[search]\nowner_only = []", "search.owner_only", "true or false"),
    ("[tools]\nmax_rounds = -1", "tools.max_rounds", "from 1 to 10"),
    ("[tools]\nmax_rounds = 'many'", "tools.max_rounds", "a whole number"),
    ("[memory]\nrecent_buffer_size = 0", "memory.recent_buffer_size", "from 1 to 1000"),
    ("[memory.summaries]\nguest_summary_every_turns = [1]", "memory.summaries.guest_summary_every_turns", "a whole number"),
    ("[service]\nport = 70000", "service.port", "from 0 to 65535"),
    ('[service]\nhost = ""', "service.host", "not empty"),
    ("[idle]\nsleepy_after_s = nan", "idle.sleepy_after_s", "a number"),
    ("[idle]\nquiet_after_s = -5", "idle.quiet_after_s", "a number from 0"),
    ("[quota]\ndaily_limit = inf", "quota.daily_limit", "a whole number"),
    ('[model]\nthinking_level = "MAXIMUM"', "model.thinking_level", "one of MINIMAL, LOW"),
    ('[app]\nprovider = "openai"', "app.provider", "one of fake, gemini"),
    ('[brief]\ntime_local = "9 am"', "brief.time_local", "09:00"),
    ("[tts]\nvoice_id = ['a']", "tts.voice_id", "text"),
    ("[personality]\nsystem_prompt = []", "personality.system_prompt", "text"),
    ("[discord]\nscreen_trigger_phrases = 5", "discord.screen_trigger_phrases", "a list"),
    ("[discord]\nchannels = 5", "discord.channels", "pairs"),
    (f"[discord]\nowner_user_id = '{SECRET}x'", "discord.owner_user_id", "a whole number"),
])
def test_a_senseless_value_is_replaced_by_the_default_and_named(tmp_path: Path, text: str, name: str, allowed: str) -> None:
    path = _file(tmp_path, text + "\n")
    default = getattr(_get(AppConfig(), name.rpartition(".")[0]), name.rpartition(".")[2])
    assert _get(load_config(path), name) == default
    _, [line] = usable(_raw(path))
    assert line.startswith(f"{name} must be ") and allowed in line and "default" in line and "\n" not in line
    assert SECRET not in line


def _raw(path: Path) -> dict[str, Any]:
    from core.config import _read_toml

    return _read_toml(path)


@pytest.mark.parametrize("text", ["tools = 3\n", "[[tools]]\nmax_rounds = 2\n"])
def test_a_section_that_is_none(tmp_path: Path, text: str) -> None:
    path = _file(tmp_path, text)
    assert load_config(path) == AppConfig()
    raw, [line] = usable(_raw(path))
    assert line.startswith("tools must be a section") and "[tools]" in line and unread(raw) == []


@pytest.mark.parametrize(("text", "name", "value"), [
    ("[backup]\nevery_hours = 1", "backup.every_hours", 1.0),  # a whole number where any may be
    ("[backup]\nevery_hours = 0", "backup.every_hours", 0.0),  # the reader has a lowest value of its own
    ("[backup]\nkeep = 0", "backup.keep", 0),
    ("[watch]\ninterval_s = 1", "watch.interval_s", 1.0),
    ("[consolidation]\nhour_local = 25", "consolidation.hour_local", 25),  # as 23
    ("[reflection]\nhour_local = -1", "reflection.hour_local", -1),
    ("[memory]\nsummarize_every_n_turns = -1", "memory.summarize_every_n_turns", -1),  # off, as 0
    ("[memory]\nretrieval_top_k = 0", "memory.retrieval_top_k", 0),
    ("[quota]\nswitch_model_at = 0", "quota.switch_model_at", 0),
    ("[companion]\norphan_timeout_s = 0", "companion.orphan_timeout_s", 0.0),
    ("[tools]\nmax_rounds = 0", "tools.max_rounds", 0),
    ("[tools]\nmax_rounds = 12", "tools.max_rounds", 12),  # more than the pages offer, but it works
    ("[tools]\nmax_rounds = '2'", "tools.max_rounds", 2),
    ("[tools]\nmax_rounds = 2.0", "tools.max_rounds", 2),
    ('[brief]\nenabled = "true"', "brief.enabled", True),
    ('[brain_ui]\nactions_enabled = "false"', "brain_ui.actions_enabled", False),  # not the opposite, nor the default
    ('[search]\nowner_only = " No "', "search.owner_only", False),
    ('[backup]\nenabled = "off"', "backup.enabled", False),
    ("[brief]\nenabled = 1", "brief.enabled", True),
    ("[search]\nowner_only = 0", "search.owner_only", False),
    ('[model]\nthinking_level = " High "', "model.thinking_level", " High "),
    ('[app]\nprovider = "Gemini"', "app.provider", "Gemini"),
    ("[tts]\nvoice_id = 12", "tts.voice_id", "12"),
    ('[discord]\nscreen_trigger_phrases = "peek"', "discord.screen_trigger_phrases", ["peek"]),
    (f'[discord]\nowner_user_id = "{SECRET}"', "discord.owner_user_id", int(SECRET)),
])
def test_what_works_is_left_as_it_is(tmp_path: Path, text: str, name: str, value: Any) -> None:
    path = _file(tmp_path, text + "\n")
    found = _get(load_config(path), name)
    assert found == value and type(found) is type(value)
    assert usable(_raw(path))[1] == []


def test_the_defaults_and_the_limits_of_the_pages_make_sense() -> None:
    assert usable(AppConfig().to_dict())[1] == []
    for name, setting in SETTINGS.items():
        for value in (setting.details.min, setting.details.max, *setting.details.options):
            if value is not None:
                raw: dict[str, Any] = {}
                table = raw
                for part in setting.section.split("."):
                    table = table.setdefault(part, {})
                table[setting.key] = value
                assert usable(raw)[1] == [], name


def test_usable_does_not_change_what_it_was_given() -> None:
    raw = {"tools": {"max_rounds": -1, "enabled": True}, "memory": 5}
    assert usable(raw)[0] == {"tools": {"enabled": True}}
    assert raw == {"tools": {"max_rounds": -1, "enabled": True}, "memory": 5}


def test_the_bot_loads_such_a_file_too(tmp_path: Path) -> None:
    path = _file(tmp_path, f'[discord]\nguild_id = 1\nchat_channel_id = "{SECRET}x"\nenabled = "false"\nmirror_terminal = false\n')
    config = load_discord_config(path)
    assert (config.guild_id, config.chat_channel_id, config.enabled, config.mirror_terminal) == (1, 0, False, False)


def test_the_page_and_f1_still_save_into_such_a_file(tmp_path: Path) -> None:
    path = _file(tmp_path, '# mine\ntools = 3\n[memory]\nretrieval_top_k = "x"  # hm\n[discord]\nguild_id = "x"\nenabled = "false"\n')
    raw, config = read_file(path)
    before = values(config, raw)
    assert (before["memory.retrieval_top_k"], before["discord.guild_id"], before["discord.enabled"]) == (8, "0", False)
    changes = validate({"quota": {"daily_limit": 600}, "tools": {"max_rounds": 2}, "discord": {"enabled": True}}, before)
    saved = write_file(path, raw, changes)
    assert (saved.quota.daily_limit, saved.tools.max_rounds) == (600, 2) and load_config(path) == saved
    text = path.read_text(encoding="utf-8")
    assert 'retrieval_top_k = "x"  # hm' in text and "# mine" in text and "enabled = true" in text

    edited = load_config(path)
    edited.memory.retrieval_top_k = 5
    save_config(edited, path, base=load_config(path))
    assert load_config(path).memory.retrieval_top_k == 5 and 'guild_id = "x"' in path.read_text(encoding="utf-8")


# -------------------------------------------------------------- byte order mark


def test_a_byte_order_mark_is_no_mistake(tmp_path: Path) -> None:
    from ui.chat import persist_ui_theme

    path = tmp_path / "config.toml"
    text = b"# mine\r\n[app]\r\nname = 'x'  # why\r\n[discord]\r\nguild_id = 7\r\n"

    def fresh() -> Path:
        path.write_bytes(BOM + text)
        return path

    assert load_config(fresh()).app.name == "x" and load_discord_config(path).guild_id == 7
    raw, config = read_file(path)
    write_file(path, raw, {"quota.daily_limit": 400})
    assert load_config(path).quota.daily_limit == 400 and b"# mine\r\n[app]\r\nname = 'x'  # why\r\n" in path.read_bytes()

    config = load_config(fresh())
    config.quota.daily_limit = 300
    save_config(config, path, base=load_config(path))
    assert load_config(path).quota.daily_limit == 300 and b"name = 'x'  # why" in path.read_bytes()

    persist_ui_theme(fresh(), "mono")
    assert load_config(path).ui.theme == "mono" and b"name = 'x'  # why" in path.read_bytes()


# ---------------------------------------------------------------- at the start


BROKEN = f'[app]\nname = "x"\n[discord]\nchannels = {{ {SECRET} = "a", {SECRET} = "b" }}\n'


def _run(module: str, cwd: Path, *more: str) -> subprocess.CompletedProcess[str]:
    code = f"import sys; sys.path.insert(0, {str(ROOT)!r})\n" + module
    return subprocess.run([sys.executable, "-c", code, *more], cwd=cwd, capture_output=True, text=True, timeout=60)


@pytest.mark.parametrize("text", [BROKEN.encode(), b"[app\n", b"[app]\nname = '\xe9'\n"])
@pytest.mark.parametrize("start", [
    "import app; app.main()",
    "import launcher; launcher.ROOT = __import__('pathlib').Path.cwd(); launcher.run = None; launcher.main()",
    "import asyncio; from core import companion_service as s; sys.exit(asyncio.run(s._serve(s._parse_args([]))))",
])
def test_a_file_that_is_not_toml_is_one_sentence(tmp_path: Path, start: str, text: bytes) -> None:
    (tmp_path / "config.toml").write_bytes(text)
    done = _run(start, tmp_path)
    assert done.returncode == 1 and "Traceback" not in done.stderr
    [line] = done.stderr.strip().splitlines()
    assert "config.toml has a mistake in it" in line and SECRET not in line
    assert ("line 1" in line) == (text == b"[app\n")


async def test_the_service_names_what_it_does_not_use(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class Stop(Exception): ...

    def brain(config: AppConfig, *_args: Any, **_kwargs: Any) -> None:
        assert config.tools.max_rounds == 3
        raise Stop

    monkeypatch.setattr("core.brain.CompanionBrain", brain)
    for name in ("core.memory.MemoryStore", "providers.gemini.GeminiProvider", "core.history.ChatHistory"):
        monkeypatch.setattr(name, lambda *_args: None)
    monkeypatch.setattr(companion_service, "REPO_ROOT", tmp_path)
    path = _file(tmp_path, f"[tools]\nmax_rounds = -1\nmax_ronds = 1\n[discord]\nowner_user_id = '{SECRET}x'\n")
    with pytest.raises(Stop):
        await companion_service._serve(companion_service._parse_args(["--config", str(path)]))
    said = capsys.readouterr().err
    assert "companion service: nothing reads these settings: tools.max_ronds" in said
    assert "tools.max_rounds must be a whole number from 1 to 10" in said and "discord.owner_user_id must be" in said
    assert SECRET not in said


def test_the_terminal_names_what_it_does_not_use(tmp_path: Path) -> None:
    _file(tmp_path, "[fake_provider]\nchunk_delay_seconds = -1\n")
    done = _run("import app\nclass Chat:\n    def __init__(self, **_options): ...\n    def run(self): print('open')\n"
                "app.ChatApp = Chat\napp.MemoryStore = lambda config: open('config.toml')\n"
                "app.REPO_ROOT = __import__('pathlib').Path.cwd()\napp.main()", tmp_path)
    assert done.stdout.strip() == "open" and "fake_provider.chunk_delay_seconds must be a number from 0 to 5" in done.stderr
