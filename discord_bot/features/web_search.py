"""``/search <query>``: an answer from the web with its numbered sources. The service does the searching."""

from __future__ import annotations

from collections.abc import Callable
import re
from typing import Any
from urllib.parse import urlsplit

import discord
from discord import app_commands

from core.config import AppConfig

MESSAGE_LIMIT = 2000  # Discord's cap for one message
MAX_SOURCES = 5
TITLE_MAX_CHARS = 80
TIMEOUT_S = 90.0  # LangSearch (at most 20 s) and then a model call, which the provider may retry

OWNER_ONLY = "Only my owner can use /search."
NO_OWNER = "/search is off until `owner_user_id` is set under [discord] in config.toml."
NOT_LOADED = "The companion service doesn't have /search. Restart it and try again."
NO_SOURCES = "*No sources for this one, so it may be out of date.*"
SOURCES_TOO_LONG = "*The source links are too long to fit here.*"
SOURCES_HEADER = "**Sources**"
ERROR_TEXT = {
    "invalid_query": "A search needs 1 to 400 characters, on one line.",
    "no_results": "No results for that. Try other words.",
    "langsearch_key_missing": "Search not configured — set LANGSEARCH_API_KEY or store the keyring entry.",
    "langsearch_key_invalid": "LangSearch key invalid. Check LANGSEARCH_API_KEY or the keyring entry.",
    "langsearch_rate_limited": "LangSearch's limit is used up. Try again later.",
    "langsearch_timeout": "The search took too long. Try again in a moment.",
    "langsearch_unavailable": "LangSearch isn't working right now. Try again in a moment.",
    "GeminiRateLimitError": "Rate limited by Gemini. Try again in a bit.",
    "MissingAPIKeyError": "No Gemini key is set up yet.",
    "GeminiError": "Gemini couldn't answer that search. Try again in a moment.",
}

_TITLE_BREAKERS = re.compile(r"[\[\]()<>`*_~|\\]")


def safe_url(raw: Any) -> str | None:
    """The url if it is http(s) and cannot end the ``(<url>)`` it is put in, else None."""
    if not isinstance(raw, str) or not raw.isprintable() or re.search(r"[\s<>\\]", raw):
        return None
    try:
        parts = urlsplit(raw)
        return raw if parts.scheme in ("http", "https") and parts.hostname else None
    except ValueError:
        return None


def safe_title(raw: Any, url: str) -> str:
    """A short title in one line without markdown; the site's name if there is none.

    Discord does not make a link of a title that is a url itself.
    """
    title = raw if isinstance(raw, str) and "://" not in raw else ""
    title = "".join(char if char.isprintable() else " " for char in _TITLE_BREAKERS.sub(" ", title))
    title = " ".join(title.split()) or str(urlsplit(url).hostname)
    return title if len(title) <= TITLE_MAX_CHARS else title[: TITLE_MAX_CHARS - 1].rstrip() + "…"


def source_links(sources: Any) -> list[str]:
    """The first ``MAX_SOURCES`` sources as links, with the numbers that the answer cites; an unusable one is left out.

    ``<>`` keeps Discord from adding previews.
    """
    links: list[str] = []
    for number, source in enumerate(sources[:MAX_SOURCES] if isinstance(sources, list) else [], 1):
        url = safe_url(source.get("url")) if isinstance(source, dict) else None
        if url is not None:
            links.append(f"[{number}] [{safe_title(source.get('title'), url)}](<{url}>)")
    return links


def format_answer(answer: str, sources: Any, limit: int = MESSAGE_LIMIT) -> str:
    """One message: the answer and as many whole links as fit below it. A link is never cut."""
    links = source_links(sources)
    footer = ""
    for link in links:
        longer = f"{footer or SOURCES_HEADER}\n{link}"
        if len(answer) + 2 + len(longer) <= limit:
            footer = longer
    footer = footer or (SOURCES_TOO_LONG if links else NO_SOURCES)
    room = limit - len(footer) - 2
    if len(answer) > room:
        answer = answer[: room - 1].rstrip() + "…"
    return f"{answer}\n\n{footer}"


def setup(bot: Any, get_config: Callable[[], AppConfig]) -> None:
    async def run(user_id: int, query: str, respond: Any) -> None:
        owner_id = bot.config.owner_user_id
        if get_config().search.owner_only and (not owner_id or user_id != owner_id):
            await respond(OWNER_ONLY if owner_id else NO_OWNER)
            return
        result = await bot.service.post_json("/search", {"query": query}, timeout_s=TIMEOUT_S)
        if result is None:
            await respond(NOT_LOADED)
            return
        code = result.get("error")
        if code:
            await respond(ERROR_TEXT.get(code, f"That search didn't work ({code})."))
            return
        await respond(format_answer(result["answer"], result.get("sources")))

    @bot.tree.command(name="search", description="Look something up on the web")
    @app_commands.describe(query="What to look up")
    async def search(interaction: discord.Interaction, query: str) -> None:
        await bot._answer(interaction, lambda respond: run(interaction.user.id, query, respond))  # noqa: SLF001
