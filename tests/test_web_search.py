"""/search: the service's route with a mocked LangSearch and model, and the bot's command. Offline."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import json
from pathlib import Path
import types
from typing import Any

import aiohttp
import pytest

discord = pytest.importorskip("discord")

from core.companion_service import CompanionService  # noqa: E402
from core.config import AppConfig, SearchSection  # noqa: E402
from core.fakes import FakeBrain, FakeTTS  # noqa: E402
from core.features import web_search as service_side  # noqa: E402
from core.features._registry import FeatureContext  # noqa: E402
from discord_bot.client import NeuroBot  # noqa: E402
from discord_bot.messages import SERVICE_DOWN  # noqa: E402
from discord_bot.config import DiscordConfig  # noqa: E402
from discord_bot.features import web_search as bot_side  # noqa: E402
from discord_bot.features.web_search import format_answer, safe_title, safe_url, source_links  # noqa: E402
from discord_bot.service_client import ServiceUnavailable  # noqa: E402
from core.telemetry import requests_today  # noqa: E402
from providers.gemini import GeminiRateLimitError, TextAnswer  # noqa: E402

CHANNEL_ID, OWNER_ID, GUEST_ID = 42, 7, 8
LONG_URL = "https://long.example/"


# -------------------------------------------------- service

KEY = "test-langsearch-key"
VALUE = [
    {"name": "Weather", "url": "https://a.example/x", "text": "It  rained\nall day.", "datePublished": "2026-12-22"},
    {"name": "News", "url": "https://b.example/y", "snippet": "Snow later."},
]


def _body(value: Any = VALUE) -> dict[str, Any]:
    return {"code": 200, "data": {"webPages": {"value": value}}, "usage": {"input_tokens": 12, "output_tokens": 0}}


class FakeModel:
    def __init__(self, result: Any = "It rained [1].") -> None:
        self.result = result
        self.calls: list[tuple[str, Any, dict[str, Any]]] = []

    async def generate_text(self, system: str, contents: Any, **kw: Any) -> TextAnswer:
        self.calls.append((system, contents, kw))
        if isinstance(self.result, Exception):
            raise self.result
        return TextAnswer(self.result)


class FakeLangSearch:
    """Stands in for the aiohttp session: answers with a status and a body, or raises."""

    def __init__(self, body: Any = None, status: int = 200, error: Exception | None = None) -> None:
        self.body, self.status, self.error = _body() if body is None else body, status, error
        self.posts: list[tuple[str, dict[str, Any]]] = []

    @asynccontextmanager
    async def post(self, url: str, **kw: Any) -> AsyncIterator[Any]:
        self.posts.append((url, kw))
        if self.error is not None:
            raise self.error
        yield self

    async def json(self, content_type: Any = "") -> Any:
        if isinstance(self.body, Exception):
            raise self.body
        return self.body


@pytest.fixture(autouse=True)
def _key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LANGSEARCH_API_KEY", KEY)
    monkeypatch.setattr(service_side, "stored_secret", lambda *_a: "")  # never the real keyring


@pytest.fixture
def ctx(tmp_path: Path) -> FeatureContext:
    config = AppConfig()
    config.paths.requests_log = str(tmp_path / "requests.jsonl")
    return FeatureContext(config, model=FakeModel(), history=None)


def _log(ctx: FeatureContext) -> list[dict[str, Any]]:
    path = Path(ctx.config.paths.requests_log)
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


@asynccontextmanager
async def _service(ctx: FeatureContext, langsearch: FakeLangSearch) -> AsyncIterator[Any]:
    """A real service on a free port; yields ``post(json=..., data=..., token=...) -> (status, body)``."""
    server = CompanionService(AppConfig(), FakeBrain(), FakeTTS(), features=[service_side.WebSearch(ctx, langsearch)])
    base = f"http://127.0.0.1:{await server.start(port=0, background=False)}"
    try:
        async with aiohttp.ClientSession() as session:
            async def post(token: str | None = server.token, **kw: Any) -> tuple[int, Any]:
                headers = {"Authorization": f"Bearer {token}"} if token else {}
                async with session.post(f"{base}/search", headers=headers, **kw) as r:
                    return r.status, await r.json() if r.status == 200 else None

            yield post
    finally:
        await server.stop()


async def test_one_search_and_one_model_call(ctx: FeatureContext) -> None:
    langsearch = FakeLangSearch()
    async with _service(ctx, langsearch) as post:
        assert await post(json={"query": "  weather? "}) == (200, {"answer": "It rained [1].", "sources": [
            {"title": "Weather", "url": "https://a.example/x"}, {"title": "News", "url": "https://b.example/y"}]})
    [(url, kw)] = langsearch.posts
    assert url == "https://api.langsearch.com/v1/web-search"
    assert kw["headers"] == {"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"}
    assert kw["json"] == {"query": "weather?", "count": 5, "contents": {"text": True}, "freshness": "noLimit"}
    assert kw["timeout"].total == 20 and kw["allow_redirects"] is False

    [(system, contents, options)] = ctx.model.calls
    assert "ONLY the provided search results" in system and options == {"source": "search", "max_output_tokens": 4096}
    assert contents == [{"role": "user", "parts": [{"text": (
        "Question: weather?\n\nSources:\n[1] Weather — https://a.example/x\nIt rained all day.\n\n"
        "[2] News — https://b.example/y\nSnow later.")}]}]

    [entry] = _log(ctx)  # the model's own call is logged by the provider
    assert (entry["provider"], entry["ok"], entry["source"], entry["est_input_tokens"]) == ("langsearch", True, "search", 12)
    assert requests_today(ctx.config.paths.requests_log) == 0


async def test_no_results_need_no_model(ctx: FeatureContext) -> None:
    for value in ([], None, [{"name": "bad", "url": "javascript:alert(1)"}]):
        async with _service(ctx, FakeLangSearch(_body(value))) as post:
            assert await post(json={"query": "q"}) == (200, {"error": "no_results"})
    assert ctx.model.calls == [] and all(entry["ok"] for entry in _log(ctx))


@pytest.mark.parametrize(("langsearch", "code"), [
    (FakeLangSearch(status=401), "langsearch_key_invalid"),
    (FakeLangSearch(status=429), "langsearch_rate_limited"),
    (FakeLangSearch(status=500), "langsearch_unavailable"),
    (FakeLangSearch(status=302), "langsearch_unavailable"),
    (FakeLangSearch(error=asyncio.TimeoutError()), "langsearch_timeout"),
    (FakeLangSearch(error=aiohttp.ClientConnectionError(KEY)), "langsearch_unavailable"),
    (FakeLangSearch(ValueError(KEY)), "langsearch_unavailable"),
    (FakeLangSearch({"code": 500, "msg": KEY}), "langsearch_unavailable"),
    (FakeLangSearch(["odd"]), "langsearch_unavailable"),
])
async def test_langsearch_errors_never_show_the_key(
    ctx: FeatureContext, capfd: pytest.CaptureFixture[str], langsearch: FakeLangSearch, code: str
) -> None:
    async with _service(ctx, langsearch) as post:
        assert await post(json={"query": "q"}) == (200, {"error": code})
    [entry] = _log(ctx)
    assert (entry["ok"], entry["error"]) == (False, code) and ctx.model.calls == []
    assert KEY not in json.dumps(entry) and KEY not in "".join(capfd.readouterr())


async def test_the_key(ctx: FeatureContext, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[tuple[str, str]] = []
    monkeypatch.setattr(service_side, "stored_secret", lambda *a: asked.append(a) or "stored")
    assert service_side.resolve_langsearch_key() == KEY and asked == []  # the environment comes first
    monkeypatch.setenv("LANGSEARCH_API_KEY", " ")
    assert service_side.resolve_langsearch_key() == "stored" and asked == [("langsearch", "api_key")]
    monkeypatch.setattr(service_side, "stored_secret", lambda *_a: "")
    langsearch = FakeLangSearch()
    async with _service(ctx, langsearch) as post:
        assert await post(json={"query": "q"}) == (200, {"error": "langsearch_key_missing"})
    assert langsearch.posts == [] and _log(ctx) == []


def test_pages_are_cut_to_size() -> None:
    many = [{"name": None, "url": f"https://a.example/{i}", "text": "x" * 5000} for i in range(9)]
    pages = service_side.parse_pages(_body(many))
    assert len(pages) == 5 and {(p.title, len(p.text)) for p in pages} == {("a.example", 1500)}


async def test_a_model_failure_is_named(ctx: FeatureContext) -> None:
    ctx.model = FakeModel(GeminiRateLimitError("429"))
    async with _service(ctx, FakeLangSearch()) as post:
        assert await post(json={"query": "q"}) == (200, {"error": "GeminiRateLimitError"})


async def test_invalid_queries_and_a_missing_token_reach_nobody(ctx: FeatureContext) -> None:
    langsearch = FakeLangSearch()
    async with _service(ctx, langsearch) as post:
        for body in ({}, {"query": " \n"}, {"query": 5}, {"query": "a\nb"}, {"query": "x" * 401}, ["q"]):
            assert await post(json=body) == (200, {"error": "invalid_query"})
        assert await post(data=b"not json") == (200, {"error": "invalid_query"})
        assert (await post(token=None, json={"query": "q"}))[0] == 401
        assert langsearch.posts == [] and ctx.model.calls == []
        assert "answer" in (await post(json={"query": "x" * 400}))[1]


def test_links_the_model_wrote_are_not_clickable() -> None:
    text = "See [the docs](https://made.up/a) or https://made.up/b [1]."
    assert service_side.unlink(text) == "See the docs or made.up/b [1]."


# -------------------------------------------------- formatting


def test_the_message_has_at_most_five_links() -> None:
    sources = [{"title": f"T{i}", "url": f"https://a.example/{i}"} for i in range(7)]
    lines = format_answer("Yes.", sources).splitlines()
    assert lines[:4] == ["Yes.", "", bot_side.SOURCES_HEADER, "[1] [T0](<https://a.example/0>)"]
    assert len(lines) == 3 + 5


def test_very_long_urls_are_dropped_whole() -> None:
    sources = [{"title": f"site{i}.example", "url": LONG_URL + str(i) * 600} for i in range(5)]
    links = source_links(sources)
    text = format_answer("a" * 300, sources)
    assert len(text) <= 2000 and text.startswith("a" * 300 + "\n\n")
    assert text.splitlines()[3:] == links[:2]  # the rest did not fit; these are complete

    full = format_answer("a" * 1900, sources)
    assert full == "a" * 1900 + "\n\n" + bot_side.SOURCES_TOO_LONG

    cut = format_answer("a" * 3000, sources)
    assert len(cut) == 2000 and cut.endswith("…\n\n" + bot_side.SOURCES_TOO_LONG) and "](" not in cut


def test_a_message_can_be_exactly_the_limit() -> None:
    sources = [{"title": "T", "url": "https://a.example"}]
    size = len(format_answer("", sources))
    assert format_answer("a" * (2000 - size), sources).endswith("(<https://a.example>)")
    longer = format_answer("a" * (2001 - size), sources)
    assert len(longer) <= 2000 and "](" not in longer


def test_a_source_keeps_the_number_that_the_answer_cites() -> None:
    sources = [{"title": "A", "url": "https://a.example"}, {"title": "bad", "url": "ftp://x"}, {"title": "C", "url": "https://c.example"}]
    assert source_links(sources) == ["[1] [A](<https://a.example>)", "[3] [C](<https://c.example>)"]


def test_without_usable_sources_it_says_so() -> None:
    for sources in ([], None, "x", [None, {"title": "no url"}, {"title": "bad", "url": "javascript:alert(1)"}]):
        assert format_answer("Yes.", sources) == f"Yes.\n\n{bot_side.NO_SOURCES}"


@pytest.mark.parametrize("url", [
    None, 5, "", "ftp://a.example", "javascript:alert(1)", "https://", "https://[bad", "https://a.example/>)x",
    "https://a.example/a b", "https://a.example/\n", "//a.example",
])
def test_unsafe_urls(url: Any) -> None:
    assert safe_url(url) is None


def test_unsafe_titles() -> None:
    url = "https://a.example/page_(x)"
    assert safe_url(url) == url
    assert safe_title("a](https:evil)\n[b]\u202e **c**", url) == "a https:evil b c"
    assert safe_title("x" * 200, url) == "x" * 79 + "…"
    for no_title in (None, "", "[]\n", LONG_URL + "abc"):
        assert safe_title(no_title, url) == "a.example"


# -------------------------------------------------- command


class FakeService:
    def __init__(self, result: Any) -> None:
        self.result = result
        self.posts: list[tuple[str, Any, Any]] = []

    async def post_json(self, path: str, body: Any, timeout_s: float | None = None) -> Any:
        self.posts.append((path, body, timeout_s))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class FakeInteraction:
    def __init__(self, user_id: int, channel_id: int) -> None:
        self.channel_id = channel_id
        self.user = types.SimpleNamespace(id=user_id)
        self.sent: list[str] = []
        self.response = types.SimpleNamespace(send_message=self._send, defer=self._defer)
        self.followup = types.SimpleNamespace(send=self._send)
        self.extras: dict[str, Any] = {}

    async def _send(self, text: str, *, ephemeral: bool = False, suppress_embeds: bool = False) -> None:
        self.sent.append(text)

    async def _defer(self, *, thinking: bool = False) -> None:
        pass


async def _search(result: Any, *, user_id: int = OWNER_ID, owner_id: int = OWNER_ID, owner_only: bool = True,
                  channel_id: int = CHANNEL_ID) -> tuple[str, FakeService]:
    """Run ``/search hi``; returns the one answer and the service."""
    service = FakeService(result)
    config = DiscordConfig(guild_id=1, chat_channel_id=CHANNEL_ID, owner_user_id=owner_id)
    bot = NeuroBot(config, service)  # type: ignore[arg-type]
    bot_side.setup(bot, lambda: AppConfig(search=SearchSection(owner_only=owner_only)))
    interaction = FakeInteraction(user_id, channel_id)
    await bot.tree.get_command("search").callback(interaction, "hi")  # type: ignore[union-attr, call-arg, arg-type]
    [answer] = interaction.sent
    return answer, service


ANSWER = {"answer": "Yes.", "sources": [{"title": "A", "url": "https://a.example"}]}


async def test_the_owner_gets_the_answer_with_its_sources() -> None:
    answer, service = await _search(ANSWER)
    assert answer == "Yes.\n\n**Sources**\n[1] [A](<https://a.example>)"
    assert service.posts == [("/search", {"query": "hi"}, 90.0)]


async def test_owner_only() -> None:
    for kw, text in (({"user_id": GUEST_ID}, bot_side.OWNER_ONLY), ({"owner_id": 0}, bot_side.NO_OWNER)):
        answer, service = await _search(ANSWER, **kw)
        assert answer == text and service.posts == []
        answer, service = await _search(ANSWER, owner_only=False, **kw)
        assert answer.startswith("Yes.") and len(service.posts) == 1


async def test_mapped_channels_only() -> None:
    answer, service = await _search(ANSWER, channel_id=43)
    assert answer == "Use this in the companion channel." and service.posts == []


@pytest.mark.parametrize(("result", "text"), [
    ({"error": "invalid_query"}, "1 to 400 characters"),
    ({"error": "GeminiRateLimitError"}, "Rate limited by Gemini"),
    ({"error": "no_results"}, "No results"),
    ({"error": "langsearch_key_missing"}, "Search not configured — set LANGSEARCH_API_KEY or store the keyring entry"),
    ({"error": "langsearch_key_invalid"}, "LangSearch key invalid"),
    ({"error": "langsearch_rate_limited"}, "limit is used up"),
    ({"error": "langsearch_timeout"}, "took too long"),
    ({"error": "langsearch_unavailable"}, "isn't working right now"),
    ({"error": "MissingAPIKeyError"}, "No Gemini key"),
    ({"error": "GeminiError"}, "Try again in a moment"),
    ({"error": "OddError"}, "(OddError)"),
    (None, bot_side.NOT_LOADED),
    (ServiceUnavailable("HTTP 500"), SERVICE_DOWN),
])
async def test_errors_are_explained(result: Any, text: str) -> None:
    assert text in (await _search(result))[0]
