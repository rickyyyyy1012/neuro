"""The bot's own slash commands. What they do is in ``Bridge``; those of the features are in ``discord_bot/features``."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands

if TYPE_CHECKING:
    from discord_bot.client import NeuroBot


def _text_reply(build: Any) -> Any:
    async def run(respond: Any) -> None:
        await respond(await build())

    return run


def add_commands(bot: NeuroBot) -> None:
    """Register them on ``bot.tree``. Each one answers through ``bot._answer``."""
    bridge = bot.bridge

    @bot.tree.command(name="import", description="Replay a chat from history into a new thread (owner only)")
    @app_commands.describe(chat_id="Chat id from /chats, or a chat title")
    async def import_(interaction: discord.Interaction, chat_id: str) -> None:
        await bot._answer(
            interaction,
            lambda respond: bridge.import_chat(interaction.user, chat_id, interaction.channel, respond),
        )

    @bot.tree.command(name="screenshot", description="Show me your screen (owner only)")
    @app_commands.describe(text="What to say about it")
    async def screenshot(interaction: discord.Interaction, text: str | None = None) -> None:
        await bot._answer(
            interaction,
            lambda respond: bridge.screenshot(interaction.user, interaction.channel, text, respond),
        )

    watch = app_commands.Group(name="watch", description="Let me look at your screen now and then")

    @watch.command(name="on", description="Start looking at your screen now and then (owner only)")
    async def watch_on(interaction: discord.Interaction) -> None:
        await bot._answer(
            interaction, lambda respond: bridge.watch_on(interaction.user, interaction.channel, respond)
        )

    @watch.command(name="off", description="Stop looking at your screen (owner only)")
    async def watch_off(interaction: discord.Interaction) -> None:
        await bot._answer(interaction, lambda respond: bridge.watch_off(interaction.user, respond))

    @watch.command(name="status", description="Whether I'm watching your screen")
    async def watch_status(interaction: discord.Interaction) -> None:
        await bot._answer(interaction, _text_reply(bridge.watch_status_text))

    bot.tree.add_command(watch)

    rp = app_commands.Group(name="rp", description="Roleplay, each one in a thread of its own")

    # ``anywhere``: these are used in roleplay threads, which are not mapped channels, and show nothing but
    # that thread's own roleplay. Not so ``list``.
    @rp.command(name="start", description="Start a roleplay in a new thread (owner only)")
    @app_commands.describe(scenario="Who, where and when", title="Name of the thread; I make one up if you leave it out")
    async def rp_start(interaction: discord.Interaction, scenario: str, title: str | None = None) -> None:
        await bot._answer(
            interaction,
            lambda respond: bridge.rp_start(interaction.user, interaction.channel, scenario, title, respond),
            anywhere=True,
        )

    @rp.command(name="status", description="Which roleplay this thread is")
    async def rp_status(interaction: discord.Interaction) -> None:
        await bot._answer(
            interaction, lambda respond: bridge.rp_status(interaction.channel, respond), anywhere=True
        )

    @rp.command(name="list", description="List the running roleplays (owner only)")
    async def rp_list(interaction: discord.Interaction) -> None:
        await bot._answer(interaction, lambda respond: bridge.rp_list(interaction.user, respond))

    @rp.command(name="rename", description="Rename this roleplay (owner only)")
    @app_commands.describe(new_title="The new name of the thread and the chat")
    async def rp_rename(interaction: discord.Interaction, new_title: str) -> None:
        await bot._answer(
            interaction,
            lambda respond: bridge.rp_rename(interaction.user, interaction.channel, new_title, respond),
            anywhere=True,
        )

    @rp.command(name="end", description="End this roleplay and archive the thread (owner only)")
    async def rp_end(interaction: discord.Interaction) -> None:
        await bot._answer(
            interaction, lambda respond: bridge.rp_end(interaction.user, interaction.channel, respond),
            anywhere=True,
        )

    bot.tree.add_command(rp)

    @bot.tree.command(name="chats", description="List recent chats (owner only)")
    async def chats(interaction: discord.Interaction) -> None:
        await bot._answer(interaction, lambda respond: bridge.chats(interaction.user, respond))

    @bot.tree.command(name="status", description="Requests today, model and mood")
    async def status(interaction: discord.Interaction) -> None:
        await bot._answer(interaction, _text_reply(bridge.status_text))

    @bot.tree.command(name="join", description="Join a voice channel and speak replies there")
    @app_commands.describe(channel="The voice channel to join")
    async def join(interaction: discord.Interaction, channel: discord.VoiceChannel) -> None:
        await bot._answer(interaction, _text_reply(lambda: bridge.join_voice(channel)))

    @bot.tree.command(name="leave", description="Leave the voice channel")
    async def leave(interaction: discord.Interaction) -> None:
        await bot._answer(interaction, _text_reply(bridge.leave_voice))

    @bot.tree.command(name="vmute", description="Mute or unmute my voice in the call")
    async def vmute(interaction: discord.Interaction) -> None:
        await bot._answer(interaction, _text_reply(bridge.toggle_voice_mute))

    @bot.tree.command(name="vcstatus", description="Which voice channel I'm in")
    async def vcstatus(interaction: discord.Interaction) -> None:
        await bot._answer(interaction, _text_reply(bridge.voice_status_text))

    autovoice = app_commands.Group(name="autovoice", description="Whether I follow my owner in and out of voice")

    @autovoice.command(name="on", description="Join, change and leave voice channels with you (owner only)")
    async def autovoice_on(interaction: discord.Interaction) -> None:
        await bot._answer(
            interaction, lambda respond: bridge.set_auto_voice(interaction.user, True, respond)
        )

    @autovoice.command(name="off", description="Stop following you in and out of voice (owner only)")
    async def autovoice_off(interaction: discord.Interaction) -> None:
        await bot._answer(
            interaction, lambda respond: bridge.set_auto_voice(interaction.user, False, respond)
        )

    bot.tree.add_command(autovoice)
