"""Plug-in features of the Discord bot.

A feature is a module in ``discord_bot/features/`` whose name is in ``FEATURE_MODULES``. It has one entry point::

    def setup(bot: NeuroBot, get_config: Callable[[], AppConfig]) -> None

It registers its commands and loops, and may use only this of the bot:

- ``bot.tree``                      the command tree: ``@bot.tree.command(...)``, ``bot.tree.add_command(group)``
- ``bot._answer(interaction, run, anywhere=False)``  answers a command. ``run(respond)`` gets an async ``respond(text)``.
                                    Checks that the channel is mapped, unless ``anywhere``, defers, and answers when
                                    the service is down (``ServiceUnavailable``).
                                    ``respond(text, file=discord.File(...))`` sends a file with it.
- ``bot.add_listener(fn, "on_message")``  ``await fn(message)`` sees every message before the bridge; True = dealt with
- ``bot.add_reader(fn)``            ``await fn(message)`` gives ``(what is said in its files, the files that are left)``, for one
                                    of several messages that the bot missed; ``("", message.attachments)`` for nothing
- ``bot.bridge.listens_to(message)``  whether a message is a person's, in a mapped channel or roleplay thread
- ``bot.bridge.on_message(message, said=..., attachments=[...])``  the usual chat turn, with more text or other attachments
- ``interaction.extras[UNRECORDED_KEY] = True``  keeps a command out of the chat history (``discord_bot/command_log.py``)
- ``bot.config.owner_user_id``      0 = nobody is the owner
- ``bot.service.get_json(path)`` / ``post_json(path, body, timeout_s=None)``  the companion service: None for a 404,
                                    ``ServiceUnavailable`` for anything else that is not a 200
- ``bot.service.post_for_audio(path, body)``  ``(audio, "")`` or ``(b"", message for the user)``
- ``bot.config.chat_channel_id``    the main channel
- ``bot.add_loop(run)``             ``run`` is an async function without arguments; it is started once the bot is
                                    connected and cancelled when it closes
- ``bot.get_channel(id)`` / ``await bot.fetch_channel(id)``

The bot never pings anyone by default (``AllowedMentions.none()``); a message that should must pass its own
``allowed_mentions``. The bot has a Python environment of its own (``discord_bot/requirements.txt``): do not import
the embedding model, sqlite-vec or google-genai here. What needs them belongs in ``core/features/``.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from importlib import import_module
import logging
from typing import Any

from core.config import AppConfig

log = logging.getLogger("discord_bot.features")

FEATURE_MODULES: list[str] = ["reminders", "diary", "web_search", "doc_rag", "tts_attach", "voice_notes", "misc_cmds",
                              "personality", "rich_presence"]


def setup_features(bot: Any, get_config: Callable[[], AppConfig], names: Sequence[str] | None = None) -> None:
    """Set up every feature. One that fails is logged and left out: the bot must start without it."""
    for name in FEATURE_MODULES if names is None else names:
        try:
            import_module(f"discord_bot.features.{name}").setup(bot, get_config)
        except Exception as exc:  # noqa: BLE001
            log.error("feature %s not loaded (%s)", name, type(exc).__name__)
