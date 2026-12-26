"""Discord bot for the companion. Run: ``discord_bot\\.venv\\Scripts\\python -m discord_bot.bot``.

The bot has no brain of its own. It forwards messages from the ``[discord] channels`` to the companion
service, each channel into its own chat, and posts what the service broadcasts. ``bridge.Bridge`` holds that
logic; ``client.NeuroBot`` wires it to discord.py. This module only starts them. It runs as ``__main__``, so
nothing may import it (that would load it a second time): import from the module where a name lives.

A roleplay (``/rp start``) is a thread with a chat of its own; ``discord_bot.rp`` remembers which. That the chat is
a roleplay is written in the chat itself, so the bot only has to send the right chat id. Messages in any
other thread are ignored.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
import sys

import discord

from core.config import DEFAULT_CONFIG_PATH, load_config
from core.process_control import BOT_LOCK_NAME, claim_single_instance, pid_file, stop_on_ctrl_break
from discord_bot.client import NeuroBot
from discord_bot.config import BotConfigError, load_discord_config, resolve_token
from discord_bot.features._registry import setup_features
from discord_bot.handled import HANDLED_NAME, Handled
from discord_bot.rp import REGISTRY_PATH, ThreadRegistry
from discord_bot.service_client import ServiceClient

log = logging.getLogger("discord_bot")

INSTANCE_NAME = "neuro-chat-discord-bot"  # two bots would answer everything twice
# Libraries that log a line per packet or request at INFO. Their warnings and errors still get through.
NOISY_LOGGERS = ("discord.ext.voice_recv", "httpx", "httpx2")


class ShortReconnects(logging.Filter):
    """discord.py logs a page of traceback for every attempt while the network is away. The kind of error says it all."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.exc_info and str(record.msg).startswith("Attempting a reconnect"):
            kind = record.exc_info[0]
            record.msg, record.args = f"{record.getMessage()} ({kind.__name__ if kind else 'unknown'})", None
            record.exc_info = None
            record.levelno, record.levelname = logging.WARNING, "WARNING"
        return True


def set_up_logging() -> None:
    discord.utils.setup_logging()
    logging.getLogger("discord.client").addFilter(ShortReconnects())
    for name in NOISY_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)


async def run(config_path: str = str(DEFAULT_CONFIG_PATH)) -> int:
    """Run until closed; returns the process exit code."""
    config = load_discord_config(config_path)
    if not config.enabled:
        log.info("disabled ([discord] enabled = false)")
        return 0
    try:
        config.validate()
        token = resolve_token()
    except BotConfigError as exc:
        log.error("%s", exc)
        return 1
    if not config.owner_user_id:
        log.warning("owner_user_id is not set under [discord]: everyone is a guest, and screenshots are off")
    app_config = load_config(config_path)
    bot = NeuroBot(config, ServiceClient(app_config), ThreadRegistry(REGISTRY_PATH),
                  Handled(Path(app_config.paths.memory_dir) / HANDLED_NAME))
    setup_features(bot, lambda: app_config)
    try:
        async with bot:
            await bot.start(token)
    except discord.LoginFailure:
        log.error("Discord rejected the bot token: reset it in the Developer Portal and store the new one")
        return 1
    except discord.PrivilegedIntentsRequired:
        log.error("turn on Message Content Intent for this bot in the Developer Portal")
        return 1
    return bot.exit_code


def main() -> int:
    set_up_logging()
    stop_on_ctrl_break()
    claim = claim_single_instance(INSTANCE_NAME)  # held until the process ends
    if claim is None:
        log.info("the bot is already running, nothing to do")
        return 0
    try:
        with pid_file(Path(load_config().paths.memory_dir) / BOT_LOCK_NAME):  # how the tray sees that we run
            return asyncio.run(run())
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
