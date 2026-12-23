"""The plug-in hooks of the service and the bot, and the plain-text model call. Offline."""

from __future__ import annotations

import asyncio
from datetime import datetime
import sys
import types
from typing import Any

import aiohttp
from aiohttp import web
import pytest

from core.companion_service import CompanionService
from core.config import AppConfig, IdleSection, ModelSection, load_config, save_config
from core.fakes import FakeBrain, FakeTTS
from core.features._registry import FeatureContext, Route, feature_routes, load_features, tick_features
from providers.gemini import GeminiError, GeminiProvider, Source


def _module(monkeypatch: pytest.MonkeyPatch, name: str, setup: Any) -> None:
    module = types.ModuleType(name)
    module.setup = setup  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, name, module)


class Feature:
    def __init__(self) -> None:
        self.ticks: list[datetime] = []
        self.ticked = asyncio.Event()
        self.closed = 0

    def close(self) -> None:
        self.closed += 1

    async def tick(self, now: datetime) -> None:
        self.ticks.append(now)
        self.ticked.set()

    async def hello(self, _request: web.Request) -> web.Response:
        return web.json_response({"hello": True})

    def routes(self) -> list[Any]:
        return [("GET", "/hello", self.hello), Route("GET", "/open", self.hello, public=True)]


def test_a_broken_feature_is_left_out(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    good = Feature()
    _module(monkeypatch, "core.features.good", lambda ctx: good)
    _module(monkeypatch, "core.features.bad", lambda ctx: 1 / 0)
    ctx = FeatureContext(AppConfig(), model=None, history=None)
    assert load_features(ctx, ["bad", "good", "missing"]) == [good]
    err = capsys.readouterr().err
    assert "feature bad not loaded" in err and "feature missing not loaded" in err


async def test_one_failing_tick_does_not_stop_the_others() -> None:
    class Failing:
        async def tick(self, now: datetime) -> None:
            raise RuntimeError("no")

    good, now = Feature(), datetime.now().astimezone()
    await tick_features([Failing(), object(), good], now)
    assert good.ticks == [now]


async def test_the_service_serves_routes_and_ticks() -> None:
    feature = Feature()
    config = AppConfig(idle=IdleSection(scheduler_interval_s=1.0))
    server = CompanionService(config, FakeBrain(), FakeTTS(), features=[feature])
    base = f"http://127.0.0.1:{await server.start(port=0)}"
    try:
        async with aiohttp.ClientSession() as s:
            async with s.get(f"{base}/hello") as r:
                assert r.status == 401
            async with s.get(f"{base}/hello", params={"token": server.token}) as r:
                assert r.status == 200 and await r.json() == {"hello": True}
            async with s.get(f"{base}/open") as r:
                assert r.status == 200
        await asyncio.wait_for(feature.ticked.wait(), 5)
        assert feature.ticks[0].tzinfo is not None
    finally:
        await server.stop()
    assert feature.closed == 1


def test_a_plain_tuple_is_a_guarded_route() -> None:
    routes = feature_routes([Feature(), object()])
    assert [(r.path, r.public) for r in routes] == [("/hello", False), ("/open", True)]


async def test_bot_features_and_loops(monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("discord")
    from discord_bot.bot import NeuroBot
    from discord_bot.features._registry import setup_features

    seen: list[Any] = []
    _module(monkeypatch, "discord_bot.features.good", lambda bot, get_config: seen.append((bot, get_config())))
    _module(monkeypatch, "discord_bot.features.bad", lambda bot, get_config: 1 / 0)
    config = AppConfig()
    setup_features("the bot", lambda: config, ["bad", "good"])
    assert seen == [("the bot", config)]

    async def broken() -> None:
        raise RuntimeError("no")

    await NeuroBot._run_loop(broken)  # noqa: SLF001 - logged, not raised


def test_new_sections_have_defaults_and_survive_a_save(tmp_path: Any) -> None:
    path = tmp_path / "config.toml"
    path.write_text(
        '[tts]\nvoice_id = "v"\n[tts.voices]\nAngry = " x "\n[memory.summaries]\nguest_summary_every_turns = 5\n'
        "[consolidation]\nhour_local = 4\n", encoding="utf-8")
    config = load_config(path)
    assert config.tts.voices == {"angry": "x"}
    assert config.memory.summaries.enabled and config.memory.summaries.guest_summary_every_turns == 5
    assert (config.consolidation.enabled, config.consolidation.hour_local, config.consolidation.min_new_facts) == (True, 4, 10)
    assert config.reminders.max_per_user == 50 and config.search.owner_only and config.doc_rag.max_file_mb == 5
    assert config.diary.enabled and config.brain_ui.enabled and config.roleplay.cast_enabled
    save_config(config, path)
    again = load_config(path)
    assert again.tts.voices == {"angry": "x"} and again.memory.summaries.guest_summary_every_turns == 5


class FakeModels:
    def __init__(self, *responses: Any) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def generate_content(self, **kw: Any) -> Any:
        self.calls.append(kw)
        return self.responses.pop(0)


def _provider(tmp_path: Any, *responses: Any) -> tuple[GeminiProvider, FakeModels]:
    models = FakeModels(*responses)
    config = AppConfig(model=ModelSection(default="m"))
    client = types.SimpleNamespace(models=models)
    return GeminiProvider(config, client=client, log_path=tmp_path / "requests.jsonl"), models


CONTENTS = [{"role": "user", "parts": [{"text": "q"}]}]


async def test_generate_text_with_search_returns_the_sources(tmp_path: Any) -> None:
    pytest.importorskip("google.genai")
    page = types.SimpleNamespace(web=types.SimpleNamespace(uri="https://a.example", title="A"))
    untitled = types.SimpleNamespace(web=types.SimpleNamespace(uri="https://b.example", title=None))
    metadata = types.SimpleNamespace(grounding_chunks=[page, page, untitled, types.SimpleNamespace(web=None)])
    response = types.SimpleNamespace(text=" yes ", candidates=[types.SimpleNamespace(grounding_metadata=metadata)])
    provider, models = _provider(tmp_path, response)
    answer = await provider.generate_text("sys", CONTENTS, source="search", search=True, max_output_tokens=99)
    assert answer == ("yes", [Source("A", "https://a.example"), Source("https://b.example", "https://b.example")])
    config = models.calls[0]["config"]
    assert config.tools[0].google_search is not None and config.max_output_tokens == 99
    assert '"source": "search"' in (tmp_path / "requests.jsonl").read_text()


async def test_generate_text_without_search_has_no_tools_and_an_empty_answer_fails(tmp_path: Any) -> None:
    pytest.importorskip("google.genai")
    empty = types.SimpleNamespace(text=None, candidates=None)
    provider, models = _provider(tmp_path, types.SimpleNamespace(text="hi", candidates=None), empty, empty)
    assert await provider.generate_text("", CONTENTS, source="diary") == ("hi", [])
    assert models.calls[0]["config"].tools is None
    with pytest.raises(GeminiError, match="empty response"):
        await provider.generate_text("", CONTENTS, source="diary")
    assert len(models.calls) == 3  # one retry


async def test_every_registered_feature_loads(tmp_path: Any, capsys: pytest.CaptureFixture[str],
                                              caplog: pytest.LogCaptureFixture) -> None:
    pytest.importorskip("discord")
    from core.features._registry import FEATURES
    from core.history import ChatHistory
    from discord_bot.bot import NeuroBot
    from discord_bot.config import DiscordConfig
    from discord_bot.features._registry import FEATURE_MODULES, setup_features

    config = AppConfig()
    config.paths.memory_dir = str(tmp_path / "memory")
    ctx = FeatureContext(config, model=None, history=ChatHistory(tmp_path / "history"), memory_dir=tmp_path / "memory",
                         logs_dir=tmp_path / "logs")
    loaded = load_features(ctx)
    assert len(loaded) == len(FEATURES), capsys.readouterr().err
    CompanionService(config, FakeBrain(), FakeTTS(), features=loaded).make_app()  # no two routes clash

    bot = NeuroBot(DiscordConfig(guild_id=1, chat_channel_id=42), object())  # type: ignore[arg-type]
    setup_features(bot, lambda: config)
    assert not [r for r in caplog.records if "not loaded" in r.getMessage()] and FEATURE_MODULES
    assert {"remind", "reminders", "unremind", "diary", "search", "doc"} <= {c.name for c in bot.tree.get_commands()}
