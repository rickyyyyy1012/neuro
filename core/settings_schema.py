"""What can be set in config.toml: the fields, their rules, and how a change is saved. No HTTP (``core/features/settings_api.py``).

The fields and their types come from the dataclasses of ``core.config``, so a new one shows up by itself. ``DETAILS`` has what a
dataclass cannot say: the texts for the user, the allowed values, and who has to be started again before a change counts.

``restart`` was found by looking at who reads a field, and when:

- ``none``      the running service reads it from the shared ``AppConfig`` each time, so it can be changed in place
- ``service``   the service reads it once, when it starts
- ``bot``       the Discord bot reads it. It is a process of its own that loads config.toml once.
- ``terminal``  the terminal chat reads it. It has loaded config.toml too, and changes its copy only with F1.

``none`` next to another one means both: the service uses the new value now, the other process still has the old one.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from copy import deepcopy
from dataclasses import dataclass, field, fields, is_dataclass
from functools import reduce
import math
from pathlib import Path
import re
import tomllib
from typing import Any, get_type_hints

from core.config import AppConfig, _parse, _read_toml, write_toml
from core.features.daily_brief import parse_time

# ``ui/`` has these too. It needs Textual, which the service does not have; the tests compare them.
THINKING_LEVELS = ("MINIMAL", "LOW", "MEDIUM", "HIGH", "XHIGH")
PROVIDERS = ("fake", "gemini")
THEME_NAMES = ("midnight", "mono", "amber")
ICON_SETS = ("nerd", "ascii")
# And these are in ``discord_bot/config.py``.
LISTEN_MODES = ("owner", "off")
WHISPER_MODELS = ("base.en", "tiny.en")

LIVE = ("none",)
SERVICE = ("service",)
BOT = ("bot",)
TERMINAL = ("terminal",)
LIVE_BOT = ("none", "bot")
LIVE_TERMINAL = ("none", "terminal")
EVERYTHING = ("service", "bot", "terminal")

STRING_MAX_CHARS = 200
TEXT_MAX_CHARS = 20_000
LIST_MAX_ITEMS = 50
NUMBER_MAX = 1_000_000_000  # where a field has no limit of its own
DAY_S = 86_400

Value = str | int | float | bool | list[str] | dict[str, str]


class InvalidSettings(ValueError):
    """A change that is refused. The message names the field and is for the user."""


class ConfigFileError(Exception):
    """config.toml cannot be read or written. The message is for the user."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


@dataclass(frozen=True, slots=True, kw_only=True)
class Details:
    label: str = ""
    help: str = ""
    restart: tuple[str, ...] = EVERYTHING  # for a field that nobody has looked at
    kind: str = ""  # instead of the one that follows from the type
    options: tuple[str, ...] = ()
    min: float | None = None
    max: float | None = None
    required: bool = False  # it must not be empty
    read_only: bool = False


@dataclass(frozen=True, slots=True)
class Setting:
    section: str  # as in config.toml, "memory.summaries" for a nested table
    key: str
    kind: str  # SettingField["type"] in desktop/src/lib/types.ts
    details: Details = field(compare=False)
    hint: Any = field(default=str, compare=False)  # its type in the dataclass
    bot_default: Any = field(default=None, compare=False)  # of a field that ``AppConfig`` does not have

    @property
    def name(self) -> str:
        return f"{self.section}.{self.key}"

    @property
    def live(self) -> bool:
        """Whether the running service can use a new value."""
        return "none" in self.details.restart

    @property
    def restarts(self) -> list[str]:
        """Who has to be started again."""
        return [target for target in self.details.restart if target != "none"]


# Only ``discord_bot.config.DiscordConfig`` has these, and the service must not import the bot.
BOT_FIELDS: dict[str, Any] = {"enabled": True, "guild_id": 0, "chat_channel_id": 0, "mirror_terminal": True}

TITLES = {
    "app": "Terminal app", "model": "Model", "personality": "Terminal prompt", "fake_provider": "Test provider",
    "memory": "Memory", "memory.summaries": "Summaries", "ui": "Terminal look", "paths": "Folders", "companion": "Replies",
    "roleplay": "Roleplay", "service": "Service", "discord": "Discord", "watch": "Screen watch", "tts": "Voice",
    "quota": "Daily limit", "idle": "Speaking up", "backup": "Backups", "reminders": "Reminders", "diary": "Diary",
    "search": "Web search", "doc_rag": "Documents", "brain_ui": "Brain page", "consolidation": "Nightly tidying", "reflection": "Nightly reflection",
    "voice_notes": "Voice notes", "rich_presence": "Discord profile", "tts_say": "/say", "brief": "Daily brief", "tools": "Tools",
}

_BY_HAND = "Change it in config.toml, and restart everything."
_ID = "A wrong id cuts Neuro off from Discord, or lets somebody else act as you, so it can only be changed in config.toml."

DETAILS: dict[str, Details] = {
    # app.py builds the terminal with these. The service always uses Gemini.
    "app.name": Details(label="Name", help="The name at the top of the terminal chat.", restart=TERMINAL),
    "app.provider": Details(
        label="Provider", options=PROVIDERS, restart=TERMINAL,
        help="Which model the terminal chat uses when it runs without the service. \"fake\" only echoes, for tests."),
    # GeminiProvider and core/quota.py read these for each request; the terminal has a provider and a counter of its own.
    "model.default": Details(
        label="Model", required=True, restart=LIVE_TERMINAL, help="The Gemini model that answers, for example gemini-3.5-flash-lite."),
    "model.fallback": Details(
        label="Fallback model", restart=LIVE_TERMINAL,
        help="Answers when the first one fails or is close to its daily limit. Empty = none."),
    "model.thinking_level": Details(
        label="Thinking level", options=THINKING_LEVELS, restart=LIVE_TERMINAL,
        help="How long the model thinks first: more is better, and slower. Thinking uses up the reply budget. Raise \"Reply budget\" too, "
             "or replies need two tries, or fail."),
    "model.max_prompt_tokens": Details(
        label="Longest prompt", min=1, max=1_000_000, restart=LIVE_TERMINAL,
        help="In tokens. If a prompt gets longer, the oldest messages of the chat are left out of it."),
    "personality.system_prompt": Details(
        label="System prompt", kind="text", restart=TERMINAL,
        help="Only for the terminal chat without the service. How Neuro talks is set with /personality on Discord."),
    "fake_provider.chunk_delay_seconds": Details(
        label="Delay per word", min=0, max=5, restart=TERMINAL, help="In seconds, for the \"fake\" provider."),
    # MemoryStore has copied most of these: ``SettingsAPI._reload_memory``.
    "memory.enabled": Details(
        label="Remember things", restart=LIVE_TERMINAL,
        help="Off: Neuro stores nothing new and does not look anything up. What she knows is kept."),
    "memory.recent_buffer_size": Details(
        label="Recent messages", min=1, max=1000, restart=LIVE_TERMINAL,
        help="Only for the terminal chat without the service: how many of the last messages go into a prompt. "
             "Everywhere else Neuro always sees the last 30."),
    "memory.summarize_every_n_turns": Details(
        label="Summarize every", min=0, max=10_000, restart=TERMINAL,
        help="In messages, for the terminal chat without the service; sooner if \"Recent messages\" is not more than this. 0 = never."),
    "memory.retrieval_top_k": Details(
        label="Memories per message", min=1, max=50, restart=LIVE_TERMINAL,
        help="How many matching memories go into a prompt."),
    "memory.embedding_model": Details(
        label="Embedding model", required=True, read_only=True, restart=("service", "terminal"),
        help="Everything in the memory was indexed with this model. With another one Neuro would not find it any more, so it can "
             "only be changed in config.toml."),
    "memory.model_cache_dir": Details(
        label="Embedding model folder", read_only=True, restart=("service", "terminal"),
        help=f"Where the embedding model is kept. Empty = the temp folder. {_BY_HAND}"),
    "memory.summaries.enabled": Details(
        label="Summaries", restart=LIVE, help="Keep a short summary of what was said with each person."),
    "memory.summaries.guest_summary_every_turns": Details(
        label="Renew after", min=0, max=10_000, restart=LIVE, help="In messages with that person. 0 = never."),
    "ui.icon_set": Details(
        label="Icons", options=ICON_SETS, restart=TERMINAL, help="\"nerd\" is ordinary Unicode and needs no special font, \"ascii\" works everywhere."),
    "ui.theme": Details(label="Theme", options=THEME_NAMES, restart=TERMINAL, help="The colours of the terminal chat."),
    "paths.memory_dir": Details(
        label="Memory folder", read_only=True, help=f"With another folder Neuro would start without her memory. {_BY_HAND}"),
    "paths.logs_dir": Details(label="Log folder", read_only=True, restart=("service", "terminal"), help=_BY_HAND),
    "paths.requests_log": Details(
        label="Request log", read_only=True, restart=("service", "terminal"),
        help=f"Today's requests are counted from this file. {_BY_HAND}"),
    "companion.enabled": Details(
        label="Companion", read_only=True, restart=LIVE, help="Left from an older version. Nothing uses it any more."),
    "companion.max_reply_chars": Details(
        label="Longest reply", min=20, max=4000, restart=LIVE,
        help="In characters. A longer reply is cut off. 1800 leaves room for a recipe or a list of steps. What she says aloud stays under 800."),
    "companion.max_output_tokens": Details(
        label="Reply budget", min=100, max=65_536, restart=LIVE,
        help="In tokens, thinking included. A reply that does not fit is asked for once more with twice as many, and then fails."),
    # The watchdog is started, or not, when the service starts, and takes the pace of its checks from this.
    "companion.orphan_timeout_s": Details(
        label="Stop after", min=0, max=DAY_S, restart=SERVICE,
        help="In seconds without a client. Only if the service may stop by itself, see \"Service\". 0 = never."),
    "roleplay.reply_max_chars": Details(
        label="Longest reply", min=20, max=4000, restart=LIVE, help="In characters, in a roleplay."),
    "roleplay.cast_enabled": Details(
        label="Voices for characters", restart=LIVE, help="\"Cast: Name | voice id\" in a scenario gives a character its own voice."),
    "service.host": Details(
        label="Address", required=True, read_only=True, help=f"Always this PC, so that nobody else can reach Neuro. {_BY_HAND}"),
    "service.port": Details(
        label="Port", min=0, max=65_535, read_only=True, restart=SERVICE, help=f"The tray and this app look for Neuro here. {_BY_HAND}"),
    "service.persistent": Details(
        label="Keep running", restart=SERVICE, help="Off: the service stops a while after the last client has left."),
    "service.shutdown_on_last_client": Details(
        label="Stop with the last client", restart=SERVICE,
        help="On: the service stops a while after Discord, the terminal and this app have left, even with \"Keep running\"."),
    # The bot reads all of its settings when it starts. The service uses three of them as well.
    "discord.enabled": Details(label="Discord bot", restart=BOT, help="Off: the bot ends right after it was started."),
    "discord.guild_id": Details(label="Server id", kind="string", read_only=True, restart=BOT, help=f"0 = not set. {_ID}"),
    "discord.chat_channel_id": Details(
        label="Main channel id", kind="string", read_only=True, restart=BOT, help=f"0 = not set. {_ID}"),
    "discord.mirror_terminal": Details(
        label="Show terminal messages", restart=BOT, help="Post what is said in the terminal, or in this app, on Discord too."),
    "discord.voice_enabled": Details(label="Voice calls", restart=BOT, help="Off: Neuro does not join voice channels."),
    "discord.auto_voice": Details(
        label="Follow me into calls", restart=BOT, help="Neuro joins, changes and leaves voice channels with you."),
    "discord.active_chat_id": Details(
        label="Main chat", required=True, restart=LIVE_BOT,
        help="The chat for messages that name none, such as what Neuro says by herself. If channels are set, one of their chats."),
    "discord.owner_name": Details(
        label="Your name", required=True, restart=LIVE_BOT, help="What Neuro calls you when you write from this PC."),
    "discord.owner_user_id": Details(
        label="Your Discord user id", kind="string", read_only=True, restart=LIVE_BOT, help=f"0 = not set. {_ID}"),
    "discord.channels": Details(
        label="Channels", read_only=True, restart=BOT, help=f"Channel id and the chat that belongs to it. {_ID}"),
    "discord.screen_trigger_phrases": Details(
        label="Screenshot phrases", restart=BOT,
        help="Neuro looks at your screen when you say one of these, or ask her in other words. No phrase = never."),
    "discord.voice_listen": Details(
        label="Listen in calls", options=LISTEN_MODES, restart=BOT, help="\"owner\": she hears you and nobody else."),
    "discord.voice_wake_word": Details(
        label="Wake word", restart=BOT, help="If set, she only answers speech that contains it."),
    "discord.barge_in": Details(
        label="Let me interrupt", restart=BOT, help="She stops when you talk. Use headphones, or she hears herself."),
    "discord.voice_chat_id": Details(label="Chat for calls", restart=BOT, help="A title or id. Empty = the main chat."),
    "discord.log_voice_transcripts": Details(
        label="Write down calls", restart=BOT, help="Post what was said in a call in the text channel."),
    "discord.whisper_model": Details(
        label="Speech recognition", options=WHISPER_MODELS, restart=BOT, help="tiny.en needs less memory and mishears more."),
    "discord.record_commands": Details(
        label="Remember commands", restart=BOT, help="Slash commands and their answers become part of the chat."),
    "discord.record_commands_in_roleplay": Details(
        label="Remember commands in a roleplay", restart=BOT, help="The same for commands that are used in a roleplay."),
    "watch.interval_s": Details(
        label="Look every", min=10, max=DAY_S, restart=BOT, help="In seconds, while /watch is on."),
    "watch.max_per_hour": Details(label="At most per hour", min=0, max=360, restart=BOT, help="Each look is one Gemini request."),
    "tts.model": Details(
        label="Voice model", required=True, restart=LIVE, help="Of Fish Audio. Only s3-pro-free costs nothing."),
    "tts.voice_id": Details(label="Voice id", restart=LIVE, help="From fish.audio. Empty = Fish Audio's own voice."),
    "tts.format": Details(
        label="Audio format", read_only=True, restart=LIVE, help="Calls and /say are made for mp3. It can only be changed in config.toml."),
    "tts.timeout_s": Details(label="Give up after", min=1, max=300, restart=LIVE, help="In seconds without any sound from Fish Audio, for one spoken reply."),
    "quota.daily_limit": Details(
        label="Requests per day", min=1, max=1_000_000, restart=LIVE_TERMINAL,
        help="Of each model. The free tier has 500. Google counts too, so a higher number here does not give you more."),
    "quota.reserve_for_user": Details(
        label="Keep for me", min=0, max=1_000_000, restart=LIVE,
        help="When only this many requests are left today, Neuro stops doing things by herself."),
    "quota.switch_model_at": Details(
        label="Switch models at", min=0, max=1_000_000, restart=LIVE_TERMINAL,
        help="After this many requests in a day the fallback model answers. 0 = never."),
    # IdleController holds the section itself, so that a change in place reaches it.
    "idle.sleepy_after_s": Details(
        label="Sleepy after", min=0, max=7 * DAY_S, restart=LIVE, help="In seconds since your last message."),
    "idle.asleep_after_s": Details(
        label="Asleep after", min=0, max=7 * DAY_S, restart=LIVE,
        help="In seconds since your last message. From then on she says nothing by herself until you write."),
    "idle.proactive_min_s": Details(
        label="Shortest pause", min=0, max=7 * DAY_S, restart=LIVE,
        help="In seconds, between two things she says by herself. The pause that has begun already is not changed."),
    "idle.proactive_max_s": Details(
        label="Longest pause", min=0, max=7 * DAY_S, restart=LIVE,
        help="In seconds, between two things she says by herself. The pause that has begun already is not changed."),
    "idle.proactive_max_per_hour": Details(
        label="At most per hour", min=0, max=60, restart=LIVE,
        help="How often she speaks up by herself. 0 = never, and then the pauses here do nothing. "
             "Never twice without an answer from you."),
    "idle.screen_checkin": Details(
        label="Ask what I am doing", restart=LIVE, help="She may ask what you are working on. She does not look at the screen for it."),
    "idle.scheduler_interval_s": Details(
        label="Check every", min=1, max=3600, restart=SERVICE,
        help="In seconds. How often the service looks for something to do: speaking up, backups, the daily brief."),
    "idle.quiet_after_s": Details(
        label="Quiet after a chat", min=0, max=7 * DAY_S, restart=LIVE, help="In seconds. She does not speak up this soon after a reply."),
    "backup.enabled": Details(label="Make backups", restart=LIVE, help="Copy the memory and the chats regularly."),
    "backup.every_hours": Details(
        label="Hours between backups", min=0.25, max=168, restart=LIVE,
        help="All of today's are kept. Of an earlier day only the last one is."),
    "backup.keep": Details(label="Days to keep", min=1, max=3650, restart=LIVE, help="The backups of older days are deleted."),
    "backup.path": Details(
        label="Backup folder", required=True, read_only=True, restart=LIVE,
        help="Backups hold everything Neuro knows, and only this folder is kept out of git. It can only be changed in config.toml."),
    "backup.include_config": Details(
        label="Include the settings", restart=LIVE, help="Also copy config.toml, which holds your Discord ids."),
    "reminders.max_per_user": Details(
        label="At most per person", min=0, max=1000, restart=LIVE_BOT, help="How many reminders can wait at the same time."),
    "reminders.dm_option": Details(
        label="Private reminders", restart=LIVE_BOT, help="A reminder can come as a direct message."),
    "diary.enabled": Details(label="Diary", restart=LIVE, help="/diary today writes an entry about the day."),
    "search.owner_only": Details(label="Only for me", restart=LIVE_BOT, help="Nobody else on Discord can make Neuro search the web."),
    "doc_rag.max_file_mb": Details(
        label="Largest file", min=0.1, max=11, restart=LIVE_BOT, help="In MB, for /doc add."),
    # Its routes are made when the service starts.
    "brain_ui.enabled": Details(label="Brain page", restart=SERVICE, help="Off: the picture of Neuro's memory is not available. The Python tray has to be started again too."),
    "brain_ui.actions_enabled": Details(
        label="Allow changes", restart=LIVE, help="Pin, boost and forget memories, here and on the Brain page. Off: they can only be looked at."),
    "brain_ui.bloom_default": Details(label="Glow", restart=LIVE, help="Whether the glow is on when the page opens."),
    "consolidation.enabled": Details(
        label="Tidy the memory", restart=LIVE, help="Once a night Neuro merges and sorts what she knows. One or two Gemini requests."),
    "consolidation.hour_local": Details(label="Hour", min=0, max=23, restart=LIVE, help="Not before this hour, 0 to 23."),
    "consolidation.min_new_facts": Details(
        label="Or after", min=1, max=1000, restart=LIVE, help="This many new facts, without waiting for the night."),
    "consolidation.sort_new_facts": Details(
        label="Sort right away", restart=LIVE,
        help="A new memory gets its topics and links within about a minute. One Gemini request each time; memories that come together share one."),
    "reflection.enabled": Details(
        label="Think about the day", restart=LIVE,
        help="Once a night Neuro looks for patterns in what you said, and for what worked and what did not. One Gemini request."),
    "reflection.hour_local": Details(label="Hour", min=0, max=23, restart=LIVE, help="Not before this hour, 0 to 23."),
    "reflection.min_exchanges": Details(
        label="At least", min=1, max=1000, restart=LIVE, help="With fewer messages than this, she waits for another day."),
    "voice_notes.enabled": Details(
        label="Voice notes", restart=BOT, help="Neuro answers audio files in her channels. They are transcribed on this PC."),
    "voice_notes.max_mb": Details(label="Largest file", min=0.1, max=500, restart=BOT, help="In MB."),
    "rich_presence.enabled": Details(
        label="Show on my profile", restart=BOT,
        help="While Neuro runs, your own Discord profile says \"Training Neuro\", with how many memories and links she has."),
    "tts_say.max_chars": Details(label="Longest text", min=1, max=6000, restart=LIVE, help="In characters, for /say."),
    "brief.enabled": Details(
        label="Daily brief", restart=LIVE, help="A message each day: yesterday, today's reminders, and something Neuro remembers."),
    # DailyBrief has parsed it when the service started.
    "brief.time_local": Details(
        label="Time", required=True, restart=SERVICE, help="Like 09:00. The brief comes at this time, or as soon as Neuro runs."),
    "brief.chat_id": Details(label="Chat", restart=LIVE, help="A title or id. Empty = the main chat."),
    "tools.enabled": Details(
        label="Tools", restart=LIVE, help="Neuro may save memories, set reminders, search the web and roll dice while she answers."),
    "tools.max_rounds": Details(
        label="Rounds per message", min=1, max=10, restart=LIVE, help="Each round is one more Gemini request."),
}


# ------------------------------------------------------------------ the fields

_KINDS = {str: "string", int: "integer", float: "number", bool: "boolean", list[str]: "string_list", dict[str, str]: "string_map"}


def _settings_of(cls: type, section: str) -> list[Setting]:
    """The fields of a section's dataclass, then those of the sections in it."""
    found: list[Setting] = []
    nested: list[Setting] = []
    hints = get_type_hints(cls)
    for item in fields(cls):
        name = f"{section}.{item.name}"
        if is_dataclass(hints[item.name]):
            nested += _settings_of(hints[item.name], name)
        else:
            found.append(_setting(section, item.name, hints[item.name]))
    return found + nested


def _setting(section: str, key: str, hint: Any, bot_default: Any = None) -> Setting:
    details = DETAILS.get(f"{section}.{key}", Details())
    return Setting(section, key, details.kind or ("enum" if details.options else _KINDS[hint]), details, hint, bot_default)


def _all_settings() -> list[Setting]:
    hints = get_type_hints(AppConfig)
    found: list[Setting] = []
    for section in fields(AppConfig):
        if section.name == "discord":
            found += [_setting("discord", key, type(default), default) for key, default in BOT_FIELDS.items()]
        found += _settings_of(hints[section.name], section.name)
    return found


SETTINGS: dict[str, Setting] = {setting.name: setting for setting in _all_settings()}
SECTIONS: tuple[str, ...] = tuple(dict.fromkeys(setting.section for setting in SETTINGS.values()))


# --------------------------------------------------------------------- values


def unread(raw: Mapping[str, Any], inside: str = "") -> list[str]:
    """The names in ``config.toml`` that nothing reads: a typing mistake, or a setting that has another name now. Never the values."""
    found = []
    for key, value in raw.items():
        name = f"{inside}{key}"
        if name in SETTINGS:
            continue
        if isinstance(value, Mapping) and any(known.startswith(f"{name}.") for known in SETTINGS):
            found += unread(value, f"{name}.")
        else:
            found.append(name)
    return found


# A value in the file that works is left alone, also where the pages would refuse it. With these any low number works: the reader has a
# lowest one of its own, or 0 and less mean "off".
_ANY_LOW = frozenset({
    "backup.every_hours", "backup.keep", "companion.orphan_timeout_s", "consolidation.hour_local", "doc_rag.max_file_mb",
    "idle.proactive_max_per_hour", "idle.scheduler_interval_s", "memory.retrieval_top_k", "memory.summaries.guest_summary_every_turns",
    "memory.summarize_every_n_turns", "quota.reserve_for_user", "quota.switch_model_at", "reflection.hour_local",
    "reflection.min_exchanges", "reminders.max_per_user", "tts.timeout_s", "tts_say.max_chars", "voice_notes.max_mb",
    "watch.interval_s", "watch.max_per_hour",
})
_LOWEST = {"tools.max_rounds": 0}  # instead of ``min``: no round is no tools
_NOT_HIGHER = frozenset({"service.port", "companion.max_output_tokens"})  # more than ``max`` fails; elsewhere it is only unusual
# The bot refuses these itself (``DiscordConfig.validate``), and does not start: with the default it could listen to somebody who had
# meant to switch that off.
_LEFT_TO_THE_BOT = frozenset({"discord.voice_listen", "discord.whisper_model"})
_IN_WORDS = {"true": True, "yes": True, "on": True, "1": True, "false": False, "no": False, "off": False, "0": False}


def _works(setting: Setting, value: Any) -> bool:
    """Whether the loader makes of this value from config.toml what was meant. ``_checked`` is stricter."""
    name, details, hint = setting.name, setting.details, setting.hint
    if hint is bool:
        return isinstance(value, (bool, int, float))
    if hint in (int, float):
        try:
            number = hint(value)  # a number in quotes too
        except (TypeError, ValueError, OverflowError):
            return False
        low = -math.inf if details.min is None or name in _ANY_LOW else _LOWEST.get(name, details.min)
        high = details.max if name in _NOT_HIGHER else math.inf
        return low <= number <= high and abs(number) != math.inf  # nan is not between any two
    if hint == list[str]:
        return isinstance(value, (list, str))
    if hint == dict[str, str]:
        return isinstance(value, dict)
    if isinstance(value, (dict, list)):
        return False
    if name == "brief.time_local":
        return parse_time(str(value)) is not None
    if details.options:
        return name in _LEFT_TO_THE_BOT or _option(setting, value) is not None
    return bool(str(value).strip()) or not details.required or name == "model.default"  # the default of that one is empty too


def _allowed(setting: Setting) -> str:
    details, hint = setting.details, setting.hint
    if hint is bool:
        return "true or false, without quotes"
    if hint in (int, float):
        between = "" if details.min is None or details.max is None else f" from {_number(details.min)} to {_number(details.max)}"
        return f"a {'whole ' if hint is int else ''}number{between}"
    if hint == list[str]:
        return "a list of texts"
    if hint == dict[str, str]:
        return "pairs of texts"
    if setting.name == "brief.time_local":
        return "a time like 09:00"
    if details.options:
        return f"one of {', '.join(details.options)}"
    return "a text that is not empty" if details.required else "a text"


def usable(raw: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """``config.toml`` without the values that make no sense, so that the defaults are used, and a line for the user about each.
    A switch in quotes is what it says.

    Never with the value: it can be a Discord id, or a key in the wrong place.
    """
    found, problems = deepcopy(dict(raw)), []
    for section in SECTIONS:
        *outer, name = section.split(".")
        around = reduce(lambda table, part: table.get(part, {}), outer, found)
        if not isinstance(around.get(name, {}), dict):
            del around[name]
            problems.append(f"{section} must be a section that starts with [{section}]. The defaults are used.")
    for setting in SETTINGS.values():
        table = reduce(lambda table, part: table.get(part, {}), setting.section.split("."), found)
        if setting.key not in table:
            continue
        value = table[setting.key]
        if setting.hint is bool and isinstance(value, str) and value.strip().lower() in _IN_WORDS:
            table[setting.key] = _IN_WORDS[value.strip().lower()]  # any text is true for Python, "false" as well
        elif not _works(setting, value):
            del table[setting.key]
            problems.append(f"{setting.name} must be {_allowed(setting)}. The default is used.")
    return found, problems


def problems_in(path: Path | str) -> list[str]:
    """The lines of ``usable`` about a file."""
    return usable(_read_toml(path))[1]


def _part(config: AppConfig, section: str) -> Any:
    return reduce(getattr, section.split("."), config)


def value_of(setting: Setting, config: AppConfig, raw: Mapping[str, Any]) -> Value:
    """What the app shows and sends. ``raw`` is config.toml, for the fields that only the bot has."""
    if setting.key in BOT_FIELDS and setting.section == "discord":
        # As in ``discord_bot.config.load_discord_config``.
        value = type(setting.bot_default)(raw.get("discord", {}).get(setting.key, setting.bot_default))
    else:
        value = getattr(_part(config, setting.section), setting.key)
    if setting.kind == "enum":
        return _option(setting, value) or value
    if setting.kind in ("string", "text"):
        return str(value)  # also a Discord id, which does not fit into a JavaScript number
    return list(value) if isinstance(value, list) else dict(value) if isinstance(value, dict) else value


def values(config: AppConfig, raw: Mapping[str, Any]) -> dict[str, Value]:
    raw, _ = usable(raw)
    return {name: value_of(setting, config, raw) for name, setting in SETTINGS.items()}


def describe(current: Mapping[str, Value]) -> list[dict[str, Any]]:
    """``Settings["sections"]`` in desktop/src/lib/types.ts."""
    sections = {
        name: {"name": name, "title": TITLES.get(name) or name.replace(".", " ").replace("_", " ").capitalize(), "fields": []}
        for name in SECTIONS
    }
    for name, setting in SETTINGS.items():
        details = setting.details
        shown: dict[str, Any] = {
            "key": setting.key, "label": details.label or setting.key.replace("_", " ").capitalize(), "type": setting.kind,
            "value": current[name], "help": details.help, "restart": list(details.restart), "read_only": details.read_only,
        }
        if details.options:
            shown["options"] = list(details.options)
        if details.min is not None:
            shown["min"] = details.min
        if details.max is not None:
            shown["max"] = details.max
        sections[setting.section]["fields"].append(shown)
    return list(sections.values())


# ----------------------------------------------------------------- validation

# Control characters, and halves of characters that cannot be written to a file.
_UNPRINTABLE = re.compile(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff]")
_NOT_ABOVE = (
    ("idle.sleepy_after_s", "idle.asleep_after_s"),
    ("idle.proactive_min_s", "idle.proactive_max_s"),
    # Later than the limit is too late: a request over the limit is refused, and not tried again (core/quota.py).
    ("quota.switch_model_at", "quota.daily_limit"),
)


def _option(setting: Setting, value: Any) -> str | None:
    wanted = str(value).strip().casefold()
    return next((option for option in setting.details.options if option.casefold() == wanted), None)


def _number(value: float) -> str:
    return str(int(value)) if value == int(value) else str(value)


def _checked_text(name: str, value: Any, *, long: bool = False) -> str:
    if not isinstance(value, str):
        raise InvalidSettings(f"{name} must be text")
    value = value.replace("\r\n", "\n") if long else value.strip()
    if _UNPRINTABLE.search(value.replace("\n", "").replace("\t", "") if long else value):
        raise InvalidSettings(f"{name} has a character in it that cannot be used")
    limit = TEXT_MAX_CHARS if long else STRING_MAX_CHARS
    if len(value) > limit:
        raise InvalidSettings(f"{name} must have at most {limit} characters")
    return value


def _checked_number(setting: Setting, value: Any) -> int | float:
    name, details = setting.name, setting.details
    if setting.kind == "integer" and type(value) is not int:  # not a bool either
        raise InvalidSettings(f"{name} must be a whole number")
    if type(value) not in (int, float) or (type(value) is float and not math.isfinite(value)):
        raise InvalidSettings(f"{name} must be a number")
    low = -NUMBER_MAX if details.min is None else details.min
    high = NUMBER_MAX if details.max is None else details.max
    if value < low:
        raise InvalidSettings(f"{name} must be at least {_number(low)}")
    if value > high:
        raise InvalidSettings(f"{name} must be at most {_number(high)}")
    return value if setting.kind == "integer" else float(value)


def _checked(setting: Setting, value: Any) -> Value:
    """The value as it goes into the file. Raises InvalidSettings."""
    name, kind = setting.name, setting.kind
    if kind == "boolean":
        if type(value) is not bool:
            raise InvalidSettings(f"{name} must be true or false")
        return value
    if kind in ("integer", "number"):
        return _checked_number(setting, value)
    if kind == "string_list":
        if not isinstance(value, list) or len(value) > LIST_MAX_ITEMS:
            raise InvalidSettings(f"{name} must be a list of at most {LIST_MAX_ITEMS} texts")
        return [text for item in value if (text := _checked_text(name, item))]  # the loader drops blank ones too
    if kind == "string_map":
        if not isinstance(value, dict) or len(value) > LIST_MAX_ITEMS:
            raise InvalidSettings(f"{name} must be at most {LIST_MAX_ITEMS} pairs of texts")
        return {_checked_text(name, key): _checked_text(name, item) for key, item in value.items()}
    if kind == "enum":
        option = _option(setting, value) if isinstance(value, str) else None
        if option is None:
            raise InvalidSettings(f"{name} must be one of {', '.join(setting.details.options)}")
        return option
    text = _checked_text(name, value, long=kind == "text")
    if setting.details.required and not text:
        raise InvalidSettings(f"{name} must not be empty")
    return text


def _quoted(name: Any) -> str:
    return repr(str(name)[:60])


def validate(patch: Any, current: Mapping[str, Value]) -> dict[str, Value]:
    """``{section: {field: value}}`` -> the checked values by name. Raises InvalidSettings if anything in it is wrong.

    ``current`` is what is in the file: a rule about two fields also counts if only one of them changes. What is wrong in the file
    already, but not part of the change, is no reason to refuse it.
    """
    if not isinstance(patch, dict):
        raise InvalidSettings("The settings must be sections with their fields.")
    found: dict[str, Value] = {}
    for section, entries in patch.items():
        if section not in SECTIONS:
            raise InvalidSettings(f"There is no section {_quoted(section)}.")
        if not isinstance(entries, dict):
            raise InvalidSettings(f"{section} must be a section with its fields")
        for key, value in entries.items():
            setting = SETTINGS.get(f"{section}.{key}")
            if setting is None or setting.section != section:
                raise InvalidSettings(f"{section} has no setting {_quoted(key)}.")
            if setting.details.read_only:
                raise InvalidSettings(f"{setting.name} can only be changed in config.toml")
            found[setting.name] = _checked(setting, value)

    merged = {**current, **found}
    for low, high in _NOT_ABOVE:
        if (low in found or high in found) and merged[low] > merged[high]:
            raise InvalidSettings(f"{low} ({_number(merged[low])}) must not be more than {high} ({_number(merged[high])})")
    chats = merged["discord.channels"]
    if chats and "discord.active_chat_id" in found and found["discord.active_chat_id"] not in chats.values():
        # What she says by herself would be posted in the main channel, but kept in a chat that this channel does not show her.
        raise InvalidSettings(f"discord.active_chat_id must be one of the chats in discord.channels: {', '.join(sorted(set(chats.values())))}")
    if "brief.time_local" in found and parse_time(str(found["brief.time_local"])) is None:
        raise InvalidSettings("brief.time_local must be a time like 09:00")
    return found


# ------------------------------------------------------------------- the file


def read_file(path: Path) -> tuple[dict[str, Any], AppConfig]:
    """config.toml as it is, and as the service would load it.

    Without a file, or with an empty one, the service would start with its defaults. Here that is an error: somebody may be writing
    the file right now, and saving a change to nothing would lose everything else in it, the Discord ids included.
    """
    try:
        raw = tomllib.loads(path.read_bytes().decode("utf-8-sig"))
        config = _parse(raw)
    except FileNotFoundError:
        raise ConfigFileError("config_unreadable", f"{path.name} is missing.") from None
    except OSError as exc:
        raise ConfigFileError("config_unreadable", f"{path.name} cannot be read ({exc.strerror or type(exc).__name__}).") from exc
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise ConfigFileError("config_unreadable", f"{path.name} has a mistake in it: {exc}") from exc
    if not raw:
        raise ConfigFileError("config_unreadable", f"{path.name} is empty.")
    return raw, config


def write_file(path: Path, raw: dict[str, Any], changes: Mapping[str, Value]) -> AppConfig:
    """Save ``raw`` with the changes, all or nothing, and return what the service would load now.

    Everything else in the file stays as it is, its comments too.
    """
    for name, value in changes.items():
        table = raw
        for part in SETTINGS[name].section.split("."):
            if not isinstance(table.get(part), dict):  # not there, or something that is no section
                table[part] = {}
            table = table[part]
        table[SETTINGS[name].key] = value
    config = _parse(raw)
    try:
        write_toml(path, raw)
    except OSError as exc:
        raise ConfigFileError(
            "config_unwritable", f"{path.name} could not be written ({exc.strerror or type(exc).__name__}). Nothing was changed."
        ) from exc
    return config


def apply_live(config: AppConfig, saved: AppConfig, names: Iterable[str]) -> list[str]:
    """Copy these fields into the running service's config, in place, and return those that were different."""
    changed = []
    for name in names:
        setting = SETTINGS[name]
        new = value_of(setting, saved, {})
        if value_of(setting, config, {}) != new:
            setattr(_part(config, setting.section), setting.key, getattr(_part(saved, setting.section), setting.key))
            changed.append(name)
    return changed
