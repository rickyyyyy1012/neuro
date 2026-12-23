"""``/doc add | ask | list | remove``: questions about text files. The work is done by the service (``/doc/*``)."""

from __future__ import annotations

import base64
from collections.abc import Callable
import logging
from typing import Any

import aiohttp
import discord
from discord import app_commands

from core.config import AppConfig

log = logging.getLogger("discord_bot.features.doc_rag")

FILE_TYPES = (".txt", ".md")
QUESTION_MAX_CHARS = 500
MESSAGE_LIMIT = 2000
MAX_UPLOAD_MB = 11.0  # base64 makes it a third larger, and the service takes 16 MB per request
ADD_TIMEOUT_S = 600.0  # embedding thousands of chunks takes minutes
ASK_TIMEOUT_S = 90.0

OWNER_ONLY = "Only my owner can add or remove documents."
NO_OWNER = "Documents can't be changed until `owner_user_id` is set under [discord] in config.toml."
OLD_SERVICE = "The running companion service doesn't know documents yet. Restart it."
DOWNLOAD_FAILED = "I couldn't download that file from Discord. Try again."
ERROR_TEXT = {
    "unsupported_type": "I can only read .txt and .md files.",
    "not_text": "That file isn't plain UTF-8 text.",
    "empty": "That file is empty.",
    "no_documents": "There are no documents yet. My owner can add one with `/doc add`.",
    "invalid_question": f"Ask me something of 1 to {QUESTION_MAX_CHARS} characters.",
    "not_found": "I don't have a document with that name. `/doc list` shows them.",
    "stopping": "The companion service is stopping. Try again in a moment.",
}


def _shorten(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def answer_text(answer: str, documents: list[str]) -> str:
    """The answer with the files it came from, in one message."""
    footer = _shorten("\n\nFrom: " + ", ".join(f"`{name}`" for name in documents), 700) if documents else ""
    return _shorten(answer, MESSAGE_LIMIT - len(footer)) + footer


def list_text(documents: list[dict[str, Any]]) -> str:
    if not documents:
        return ERROR_TEXT["no_documents"]
    lines, used = ["Documents:"], 0
    for i, doc in enumerate(documents):
        line = f"- `{doc['name']}`: {doc['chunks']} parts, added {str(doc['added_at'])[:10]}"
        used += len(line) + 1
        if used > MESSAGE_LIMIT - 100:
            lines.append(f"…and {len(documents) - i} more")
            break
        lines.append(line)
    return "\n".join(lines)


class DocCommands:
    def __init__(self, bot: Any, get_config: Callable[[], AppConfig]) -> None:
        self.bot = bot
        self.get_config = get_config

    def _max_mb(self) -> float:
        return min(self.get_config().doc_rag.max_file_mb, MAX_UPLOAD_MB)

    def _problem(self, result: Any) -> str | None:
        """What to say if the service did not do it."""
        if result is None:
            return OLD_SERVICE
        code = result.get("error") if isinstance(result, dict) else None
        if code is None:
            return None
        if code == "too_large":
            return f"That file is too large. The limit is {self._max_mb():g} MB."
        return ERROR_TEXT.get(code, f"That didn't work ({code}). Try again in a moment.")

    def _refusal(self, user: Any) -> str | None:
        owner = self.bot.config.owner_user_id
        if not owner:
            return NO_OWNER
        return None if user.id == owner else OWNER_ONLY

    async def add(self, user: Any, file: Any, respond: Any) -> None:
        if refusal := self._refusal(user):
            return await respond(refusal)
        if not file.filename.lower().endswith(FILE_TYPES):
            return await respond(ERROR_TEXT["unsupported_type"])
        if file.size > self._max_mb() * 1024 * 1024:
            return await respond(self._problem({"error": "too_large"}))
        try:
            data = await file.read()
        except (discord.DiscordException, aiohttp.ClientError, OSError) as exc:
            log.error("could not download a document (%s)", type(exc).__name__)
            return await respond(DOWNLOAD_FAILED)
        body = {"name": file.filename, "content_b64": base64.b64encode(data).decode("ascii")}
        result = await self.bot.service.post_json("/doc/add", body, timeout_s=ADD_TIMEOUT_S)
        if problem := self._problem(result):
            return await respond(problem)
        verb = "Replaced" if result["replaced"] else "Added"
        await respond(f"{verb} `{result['name']}` ({result['chunks']} parts). Ask about it with `/doc ask`.")

    async def ask(self, question: str, respond: Any) -> None:
        result = await self.bot.service.post_json("/doc/ask", {"question": question}, timeout_s=ASK_TIMEOUT_S)
        await respond(self._problem(result) or answer_text(result["answer"], result["documents"]))

    async def list(self, respond: Any) -> None:
        result = await self.bot.service.get_json("/doc/list")
        await respond(self._problem(result) or list_text(result))

    async def remove(self, user: Any, name: str, respond: Any) -> None:
        if refusal := self._refusal(user):
            return await respond(refusal)
        result = await self.bot.service.post_json("/doc/remove", {"name": name})
        await respond(self._problem(result) or f"Removed `{result['name']}`.")


def setup(bot: Any, get_config: Callable[[], AppConfig]) -> None:
    commands = DocCommands(bot, get_config)
    doc = app_commands.Group(name="doc", description="Questions about text files")

    @doc.command(name="add", description="Give me a .txt or .md file to answer questions about (owner only)")
    @app_commands.describe(file="A .txt or .md file; one with the same name is replaced")
    async def doc_add(interaction: discord.Interaction, file: discord.Attachment) -> None:
        await bot._answer(interaction, lambda respond: commands.add(interaction.user, file, respond))

    @doc.command(name="ask", description="Ask something about the documents")
    @app_commands.describe(question="What you want to know")
    async def doc_ask(
        interaction: discord.Interaction, question: app_commands.Range[str, 1, QUESTION_MAX_CHARS]
    ) -> None:
        await bot._answer(interaction, lambda respond: commands.ask(question, respond))

    @doc.command(name="list", description="List the documents")
    async def doc_list(interaction: discord.Interaction) -> None:
        await bot._answer(interaction, commands.list)

    @doc.command(name="remove", description="Forget a document (owner only)")
    @app_commands.describe(name="Its name in /doc list")
    async def doc_remove(interaction: discord.Interaction, name: str) -> None:
        await bot._answer(interaction, lambda respond: commands.remove(interaction.user, name, respond))

    bot.tree.add_command(doc)
